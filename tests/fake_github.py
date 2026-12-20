"""An in-memory code host with the methods the factory uses, plus helpers to act as people."""

from dataclasses import dataclass, field, replace
from itertools import count

from factory.github.client import Commit, GitHubError, PullRequest, Review


@dataclass
class FakeGitHub:
    writers: set[str] = field(default_factory=lambda: {"maintainer"})
    default_branch: str = "main"
    branches: dict[str, str] = field(default_factory=lambda: {"main": "m1"})
    files: dict[tuple[str, str], str] = field(default_factory=dict)  # (path, ref) -> text
    history: dict[str, list[Commit]] = field(default_factory=dict)  # path -> commits, newest first
    pulls: dict[str, PullRequest] = field(default_factory=dict)  # head branch -> pull request
    bodies: dict[int, str] = field(default_factory=dict)
    review_list: dict[int, list[Review]] = field(default_factory=dict)
    comments: list[tuple[int, str]] = field(default_factory=list)
    merges: list[tuple[int, str]] = field(default_factory=list)
    ids: count = field(default_factory=lambda: count(1))

    def __post_init__(self) -> None:
        self.files[(".factory/workflow.yml", "m1")] = "checks: [pytest]\n"

    def can_write(self, login: str) -> bool:
        return login in self.writers

    def branch_sha(self, branch: str) -> str | None:
        return self.branches.get(branch)

    def set_branch(self, branch: str, sha: str) -> None:
        self.branches[branch] = sha
        if branch in self.pulls:
            self.pulls[branch] = replace(self.pulls[branch], head_sha=sha)

    def file_exists(self, path: str, ref: str) -> bool:
        return (path, ref) in self.files

    def read_file(self, path: str, ref: str) -> str | None:
        return self.files.get((path, ref))

    def commits(self, path: str, ref: str, limit: int) -> list[Commit]:
        return self.history.get(path, [])[:limit]

    def pull_for(self, head: str) -> PullRequest | None:
        return self.pulls.get(head)

    def create_pull(self, head: str, title: str, body: str) -> int:
        number = next(self.ids)
        self.pulls[head] = PullRequest(number, "open", False, True, self.branches[head])
        self.bodies[number] = body
        return number

    def edit_pull(self, number: int, body: str) -> None:
        self.bodies[number] = body

    def set_draft(self, number: int, draft: bool) -> None:
        head = self._head(number)
        self.pulls[head] = replace(self.pulls[head], draft=draft)

    def comment(self, number: int, body: str) -> None:
        self.comments.append((number, body))

    def reviews(self, number: int) -> list[Review]:
        return list(self.review_list.get(number, []))

    def merge(self, number: int, sha: str) -> None:
        head = self._head(number)
        if self.pulls[head].head_sha != sha:
            raise GitHubError("Head branch was modified. Review and try the merge again.", 409)
        self.merges.append((number, sha))
        self.pulls[head] = replace(self.pulls[head], state="closed", merged=True)

    def _head(self, number: int) -> str:
        return next(head for head, pr in self.pulls.items() if pr.number == number)

    # People.

    def review(self, number: int, state: str, sha: str, author: str = "maintainer", body: str = ""):
        review = Review(next(self.ids), state, sha, author, body)
        self.review_list.setdefault(number, []).append(review)

    def close_pull(self, number: int) -> None:
        head = self._head(number)
        self.pulls[head] = replace(self.pulls[head], state="closed")
