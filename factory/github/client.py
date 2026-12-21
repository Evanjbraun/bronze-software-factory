"""The factory's GitHub integration: reading repositories, publishing branches and pull
requests, reading reviews and merging. GitHub is the code host, never the compute.

`RestGitHub` uses GitHub's REST API with the standard library. `GitHubApp` signs in as the
factory's GitHub App and mints short-lived tokens limited to one repository and the
permissions a step needs. Tests use an in-memory fake with the same methods.
"""

import base64
import json
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import quote

import jwt

API = "https://api.github.com"


@dataclass(frozen=True)
class PullRequest:
    number: int
    state: str  # open or closed
    merged: bool
    draft: bool
    head_sha: str


@dataclass(frozen=True)
class Review:
    id: int
    state: str  # APPROVED, CHANGES_REQUESTED, COMMENTED or DISMISSED
    commit_id: str
    author: str
    body: str


@dataclass(frozen=True)
class Commit:
    sha: str
    at: datetime
    message: str  # the subject line


class GitHubError(RuntimeError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class GitHub(Protocol):
    default_branch: str

    def can_write(self, login: str) -> bool: ...
    def branch_sha(self, branch: str) -> str | None: ...
    def set_branch(self, branch: str, sha: str) -> None: ...
    def file_exists(self, path: str, ref: str) -> bool: ...
    def read_file(self, path: str, ref: str) -> str | None: ...
    def commits(self, path: str, ref: str, limit: int) -> list[Commit]: ...  # newest first
    def pull_for(self, head: str) -> PullRequest | None: ...
    def create_pull(self, head: str, title: str, body: str) -> int: ...
    def edit_pull(self, number: int, body: str) -> None: ...
    def set_draft(self, number: int, draft: bool) -> None: ...
    def comment(self, number: int, body: str) -> None: ...
    def reviews(self, number: int) -> list[Review]: ...
    def merge(self, number: int, sha: str) -> None: ...


class RestGitHub:
    """One repository through GitHub's REST API, with a token from GitHubApp or `gh auth token`."""

    def __init__(self, repo: str, token: str, api: str = API):
        self.repo, self.token, self.api = repo, token, api
        self.owner = repo.split("/")[0]
        self.default_branch: str = self._call("GET", f"repos/{repo}")["default_branch"]
        self._writers: dict[str, bool] = {}

    def can_write(self, login: str) -> bool:
        if login not in self._writers:
            try:
                found = self._call("GET", f"repos/{self.repo}/collaborators/{login}/permission")
                self._writers[login] = found["permission"] in ("admin", "write")
            except GitHubError as e:
                if e.status not in (403, 404):
                    raise
                self._writers[login] = False
        return self._writers[login]

    def branch_sha(self, branch: str) -> str | None:
        found = self._maybe("GET", f"repos/{self.repo}/git/ref/heads/{quote(branch)}")
        return found["object"]["sha"] if found else None

    def set_branch(self, branch: str, sha: str) -> None:
        if self.branch_sha(branch) is None:
            body = {"ref": f"refs/heads/{branch}", "sha": sha}
            self._call("POST", f"repos/{self.repo}/git/refs", body)
        else:
            body = {"sha": sha, "force": True}
            self._call("PATCH", f"repos/{self.repo}/git/refs/heads/{quote(branch)}", body)

    def file_exists(self, path: str, ref: str) -> bool:
        return self._maybe("GET", self._contents(path, ref)) is not None

    def read_file(self, path: str, ref: str) -> str | None:
        found = self._maybe("GET", self._contents(path, ref))
        if found is None:
            return None
        return base64.b64decode(found["content"]).decode("utf-8")

    def commits(self, path: str, ref: str, limit: int) -> list[Commit]:
        query = f"sha={quote(ref)}&path={quote(path)}&per_page={min(max(limit, 1), 100)}"
        found = self._call("GET", f"repos/{self.repo}/commits?{query}")
        return [
            Commit(
                c["sha"],
                datetime.fromisoformat(c["commit"]["committer"]["date"].replace("Z", "+00:00")),
                c["commit"]["message"].split("\n", 1)[0],
            )
            for c in found[:limit]
        ]

    def pull_for(self, head: str) -> PullRequest | None:
        path = f"repos/{self.repo}/pulls?head={quote(f'{self.owner}:{head}')}&state=all"
        found = self._call("GET", path)
        if not found:
            return None
        p = found[0]
        return PullRequest(
            p["number"], p["state"], bool(p.get("merged_at")), p["draft"], p["head"]["sha"]
        )

    def create_pull(self, head: str, title: str, body: str) -> int:
        fields = {"head": head, "base": self.default_branch, "title": title, "body": body}
        return self._call("POST", f"repos/{self.repo}/pulls", {**fields, "draft": True})["number"]

    def edit_pull(self, number: int, body: str) -> None:
        self._call("PATCH", f"repos/{self.repo}/pulls/{number}", {"body": body})

    def set_draft(self, number: int, draft: bool) -> None:
        # Only GraphQL changes a pull request's draft status.
        node = self._call("GET", f"repos/{self.repo}/pulls/{number}")["node_id"]
        mutation = "convertPullRequestToDraft" if draft else "markPullRequestReadyForReview"
        query = (
            f"mutation($id: ID!) {{ {mutation}(input: {{pullRequestId: $id}}) "
            "{ clientMutationId } }"
        )
        found = self._call("POST", "graphql", {"query": query, "variables": {"id": node}})
        if found.get("errors"):
            raise GitHubError(f"{mutation} on #{number}: {found['errors']}")

    def comment(self, number: int, body: str) -> None:
        self._call("POST", f"repos/{self.repo}/issues/{number}/comments", {"body": body})

    def reviews(self, number: int) -> list[Review]:
        found = self._pages(f"repos/{self.repo}/pulls/{number}/reviews?per_page=100")
        return [
            Review(
                r["id"],
                r["state"],
                r.get("commit_id") or "",
                (r.get("user") or {}).get("login", ""),
                r.get("body") or "",
            )
            for r in found
        ]

    def merge(self, number: int, sha: str) -> None:
        body = {"sha": sha, "merge_method": "squash"}
        self._call("PUT", f"repos/{self.repo}/pulls/{number}/merge", body)

    def _contents(self, path: str, ref: str) -> str:
        return f"repos/{self.repo}/contents/{quote(path)}?ref={quote(ref)}"

    def _maybe(self, method: str, path: str) -> Any:
        try:
            return self._call(method, path)
        except GitHubError as e:
            if e.status == 404:
                return None
            raise

    def _pages(self, path: str) -> list[Any]:
        items: list[Any] = []
        url: str | None = path
        while url:
            page, headers = request(self.api, self.token, "GET", url)
            items += page
            url = _next_link(headers.get("link", ""))
        return items

    def _call(self, method: str, path: str, body: Any = None) -> Any:
        return request(self.api, self.token, method, path, body)[0]


class GitHubApp:
    """Signs in as the factory's GitHub App, with its client ID and private key."""

    def __init__(self, client_id: str, private_key: str, api: str = API):
        self.client_id, self.private_key, self.api = client_id, private_key, api

    def token(self, repo: str, permissions: Mapping[str, str]) -> str:
        """An installation token for one repository, limited to `permissions`, valid an hour."""
        app = self._jwt()
        installation = request(self.api, app, "GET", f"repos/{repo}/installation")[0]["id"]
        body = {"repositories": [repo.split("/")[1]], "permissions": dict(permissions)}
        path = f"app/installations/{installation}/access_tokens"
        return request(self.api, app, "POST", path, body)[0]["token"]

    def _jwt(self) -> str:
        now = int(time.time())
        claims = {"iat": now - 60, "exp": now + 540, "iss": self.client_id}
        return jwt.encode(claims, self.private_key, algorithm="RS256")


def request(
    api: str, token: str, method: str, path: str, body: Any = None
) -> tuple[Any, Mapping[str, str]]:
    url = path if path.startswith("https://") else f"{api}/{path}"
    data = None if body is None else json.dumps(body).encode()
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "bronze-software-factory",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            raw = response.read()
            headers = {k.lower(): v for k, v in response.headers.items()}  # any case on the wire
            return (json.loads(raw) if raw else None), headers
    except urllib.error.HTTPError as e:
        detail = e.read()[:500].decode("utf-8", "replace")
        raise GitHubError(f"{method} {path}: HTTP {e.code} {detail}", e.code) from e


def _next_link(header: str) -> str | None:
    for part in header.split(","):
        if 'rel="next"' in part:
            return part[part.index("<") + 1 : part.index(">")]
    return None
