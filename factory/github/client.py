"""The GitHub operations the factory needs. `GhCli` runs them through the gh CLI, which is on
every GitHub-hosted runner; tests use an in-memory fake with the same methods."""

import json
import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    body: str
    state: str  # open or closed
    labels: tuple[str, ...]


@dataclass(frozen=True)
class LabelEvent:
    id: int
    label: str
    actor: str


@dataclass(frozen=True)
class Comment:
    id: int
    body: str
    author: str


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


class GitHubError(RuntimeError):
    pass


class GitHub(Protocol):
    default_branch: str

    def issues(self, label: str, state: str = "open") -> list[Issue]: ...
    def label_events(self, number: int) -> list[LabelEvent]: ...
    def can_write(self, login: str) -> bool: ...
    def comments(self, number: int) -> list[Comment]: ...
    def add_comment(self, number: int, body: str) -> None: ...
    def edit_comment(self, comment_id: int, body: str) -> None: ...
    def add_labels(self, number: int, labels: list[str]) -> None: ...
    def remove_label(self, number: int, label: str) -> None: ...
    def ensure_labels(self, labels: Mapping[str, str]) -> None: ...
    def create_issue(self, title: str, body: str, labels: list[str]) -> int: ...
    def edit_issue(self, number: int, body: str) -> None: ...
    def branch_sha(self, branch: str) -> str | None: ...
    def set_branch(self, branch: str, sha: str) -> None: ...
    def file_exists(self, path: str, ref: str) -> bool: ...
    def pull_for(self, head: str) -> PullRequest | None: ...
    def create_pull(self, head: str, title: str, body: str) -> int: ...
    def edit_pull(self, number: int, body: str) -> None: ...
    def set_draft(self, number: int, draft: bool) -> None: ...
    def reviews(self, number: int) -> list[Review]: ...
    def merge(self, number: int, sha: str) -> None: ...
    def dispatch(self, workflow: str, inputs: Mapping[str, str]) -> None: ...
    def cancel(self, run_name: str) -> None: ...


ACTIVE_RUN_STATES = {"queued", "in_progress", "waiting", "requested", "pending"}


class GhCli:
    """GitHub through `gh api`, authenticated by GH_TOKEN, for one repository."""

    def __init__(self, repo: str, env: Mapping[str, str] = os.environ):
        self.repo, self.env = repo, dict(env)
        self.owner = repo.split("/")[0]
        self.default_branch: str = self._api("GET", f"repos/{repo}")["default_branch"]
        self._writers: dict[str, bool] = {}

    def issues(self, label: str, state: str = "open") -> list[Issue]:
        path = f"repos/{self.repo}/issues?labels={quote(label)}&state={state}&per_page=100"
        return [
            Issue(
                i["number"],
                i["title"],
                i.get("body") or "",
                i["state"],
                tuple(lab["name"] for lab in i["labels"]),
            )
            for i in self._pages(path)
            if "pull_request" not in i
        ]

    def label_events(self, number: int) -> list[LabelEvent]:
        events = self._pages(f"repos/{self.repo}/issues/{number}/events?per_page=100")
        return [
            LabelEvent(e["id"], e["label"]["name"], (e.get("actor") or {}).get("login", ""))
            for e in events
            if e["event"] == "labeled"
        ]

    def can_write(self, login: str) -> bool:
        if login not in self._writers:
            try:
                found = self._api("GET", f"repos/{self.repo}/collaborators/{login}/permission")
                self._writers[login] = found["permission"] in ("admin", "write")
            except GitHubError:
                self._writers[login] = False
        return self._writers[login]

    def comments(self, number: int) -> list[Comment]:
        found = self._pages(f"repos/{self.repo}/issues/{number}/comments?per_page=100")
        return [Comment(c["id"], c.get("body") or "", c["user"]["login"]) for c in found]

    def add_comment(self, number: int, body: str) -> None:
        self._api("POST", f"repos/{self.repo}/issues/{number}/comments", {"body": body})

    def edit_comment(self, comment_id: int, body: str) -> None:
        self._api("PATCH", f"repos/{self.repo}/issues/comments/{comment_id}", {"body": body})

    def add_labels(self, number: int, labels: list[str]) -> None:
        self._api("POST", f"repos/{self.repo}/issues/{number}/labels", {"labels": labels})

    def remove_label(self, number: int, label: str) -> None:
        try:
            self._api("DELETE", f"repos/{self.repo}/issues/{number}/labels/{quote(label)}")
        except GitHubError as e:
            if "404" not in str(e):
                raise

    def ensure_labels(self, labels: Mapping[str, str]) -> None:
        existing = {lab["name"] for lab in self._pages(f"repos/{self.repo}/labels?per_page=100")}
        for name, color in labels.items():
            if name not in existing:
                self._api("POST", f"repos/{self.repo}/labels", {"name": name, "color": color})

    def create_issue(self, title: str, body: str, labels: list[str]) -> int:
        found = self._api(
            "POST", f"repos/{self.repo}/issues", {"title": title, "body": body, "labels": labels}
        )
        return found["number"]

    def edit_issue(self, number: int, body: str) -> None:
        self._api("PATCH", f"repos/{self.repo}/issues/{number}", {"body": body})

    def branch_sha(self, branch: str) -> str | None:
        try:
            return self._api("GET", f"repos/{self.repo}/git/ref/heads/{branch}")["object"]["sha"]
        except GitHubError as e:
            if "404" in str(e):
                return None
            raise

    def set_branch(self, branch: str, sha: str) -> None:
        if self.branch_sha(branch) is None:
            body = {"ref": f"refs/heads/{branch}", "sha": sha}
            self._api("POST", f"repos/{self.repo}/git/refs", body)
        else:
            body = {"sha": sha, "force": True}
            self._api("PATCH", f"repos/{self.repo}/git/refs/heads/{branch}", body)

    def file_exists(self, path: str, ref: str) -> bool:
        try:
            self._api("GET", f"repos/{self.repo}/contents/{quote(path)}?ref={ref}")
        except GitHubError as e:
            if "404" in str(e):
                return False
            raise
        return True

    def pull_for(self, head: str) -> PullRequest | None:
        path = f"repos/{self.repo}/pulls?head={quote(f'{self.owner}:{head}')}&state=all"
        found = self._api("GET", path)
        if not found:
            return None
        p = found[0]
        return PullRequest(
            p["number"], p["state"], bool(p.get("merged_at")), p["draft"], p["head"]["sha"]
        )

    def create_pull(self, head: str, title: str, body: str) -> int:
        fields = {"head": head, "base": self.default_branch, "title": title, "body": body}
        return self._api("POST", f"repos/{self.repo}/pulls", {**fields, "draft": True})["number"]

    def edit_pull(self, number: int, body: str) -> None:
        self._api("PATCH", f"repos/{self.repo}/pulls/{number}", {"body": body})

    def set_draft(self, number: int, draft: bool) -> None:
        # Only GraphQL changes draft status; `gh pr ready` wraps it.
        self._run(["gh", "pr", "ready", str(number), "--repo", self.repo, *(["--undo"] * draft)])

    def reviews(self, number: int) -> list[Review]:
        found = self._pages(f"repos/{self.repo}/pulls/{number}/reviews?per_page=100")
        return [
            Review(
                r["id"],
                r["state"],
                r.get("commit_id") or "",
                r["user"]["login"],
                r.get("body") or "",
            )
            for r in found
        ]

    def merge(self, number: int, sha: str) -> None:
        body = {"sha": sha, "merge_method": "squash"}
        self._api("PUT", f"repos/{self.repo}/pulls/{number}/merge", body)

    def dispatch(self, workflow: str, inputs: Mapping[str, str]) -> None:
        body = {"ref": self.default_branch, "inputs": dict(inputs)}
        self._api("POST", f"repos/{self.repo}/actions/workflows/{workflow}/dispatches", body)

    def cancel(self, run_name: str) -> None:
        path = f"repos/{self.repo}/actions/runs?event=workflow_dispatch&per_page=100"
        for run in self._api("GET", path)["workflow_runs"]:
            if run["display_title"] == run_name and run["status"] in ACTIVE_RUN_STATES:
                self._api("POST", f"repos/{self.repo}/actions/runs/{run['id']}/cancel")

    def _pages(self, path: str) -> list[Any]:
        pages = self._api("GET", path, paginate=True)
        return [item for page in pages for item in page]

    def _api(self, method: str, path: str, body: Any = None, paginate: bool = False) -> Any:
        args = ["gh", "api", "-X", method, path, "-H", "Accept: application/vnd.github+json"]
        if paginate:
            args += ["--paginate", "--slurp"]
        if body is not None:
            args += ["--input", "-"]
        out = self._run(args, None if body is None else json.dumps(body))
        return json.loads(out) if out.strip() else None

    def _run(self, args: list[str], stdin: str | None = None) -> str:
        done = subprocess.run(
            args,
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self.env,
        )
        if done.returncode != 0:
            raise GitHubError(f"{' '.join(args[:5])}: {done.stderr.strip()}")
        return done.stdout
