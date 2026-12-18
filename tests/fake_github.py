"""An in-memory GitHub with the methods the factory uses. Calls made with the factory's token
act as its bot; tests act as people through the helpers at the bottom."""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from itertools import count

from factory.github.client import (
    Comment,
    GitHubError,
    Issue,
    LabelEvent,
    PullRequest,
    Review,
)

BOT = "bronze-factory[bot]"


@dataclass
class FakeGitHub:
    writers: set[str] = field(default_factory=lambda: {"evan"})
    default_branch: str = "main"
    issues_by_number: dict[int, Issue] = field(default_factory=dict)
    events: dict[int, list[LabelEvent]] = field(default_factory=dict)
    comment_list: dict[int, list[Comment]] = field(default_factory=dict)
    branches: dict[str, str] = field(default_factory=lambda: {"main": "m1"})
    files: set[tuple[str, str]] = field(default_factory=set)
    pulls: dict[str, PullRequest] = field(default_factory=dict)
    review_list: dict[int, list[Review]] = field(default_factory=dict)
    pull_bodies: dict[int, str] = field(default_factory=dict)
    dispatched: list[dict[str, str]] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)
    merges: list[tuple[int, str]] = field(default_factory=list)
    labels_made: set[str] = field(default_factory=set)
    ids: count = field(default_factory=lambda: count(1))

    # The factory's side, as in GitHub's protocol.

    def issues(self, label: str, state: str = "open") -> list[Issue]:
        return [
            i
            for i in self.issues_by_number.values()
            if label in i.labels and (state == "all" or i.state == state)
        ]

    def label_events(self, number: int) -> list[LabelEvent]:
        return list(self.events.get(number, []))

    def can_write(self, login: str) -> bool:
        return login in self.writers

    def comments(self, number: int) -> list[Comment]:
        return list(self.comment_list.get(number, []))

    def add_comment(self, number: int, body: str) -> None:
        self.comment_as(number, body, BOT)

    def edit_comment(self, comment_id: int, body: str) -> None:
        for comments in self.comment_list.values():
            for i, c in enumerate(comments):
                if c.id == comment_id:
                    comments[i] = replace(c, body=body)

    def add_labels(self, number: int, labels: list[str]) -> None:
        issue = self.issues_by_number[number]
        merged = tuple(dict.fromkeys((*issue.labels, *labels)))
        self.issues_by_number[number] = replace(issue, labels=merged)

    def remove_label(self, number: int, label: str) -> None:
        issue = self.issues_by_number[number]
        kept = tuple(lab for lab in issue.labels if lab != label)
        self.issues_by_number[number] = replace(issue, labels=kept)

    def ensure_labels(self, labels: Mapping[str, str]) -> None:
        self.labels_made |= set(labels)

    def create_issue(self, title: str, body: str, labels: list[str]) -> int:
        return self.open_issue(body, title=title, labels=tuple(labels))

    def edit_issue(self, number: int, body: str) -> None:
        self.issues_by_number[number] = replace(self.issues_by_number[number], body=body)

    def branch_sha(self, branch: str) -> str | None:
        return self.branches.get(branch)

    def set_branch(self, branch: str, sha: str) -> None:
        self.branches[branch] = sha
        if branch in self.pulls:
            self.pulls[branch] = replace(self.pulls[branch], head_sha=sha)

    def file_exists(self, path: str, ref: str) -> bool:
        return (path, ref) in self.files

    def pull_for(self, head: str) -> PullRequest | None:
        return self.pulls.get(head)

    def create_pull(self, head: str, title: str, body: str) -> int:
        number = next(self.ids)
        self.pulls[head] = PullRequest(number, "open", False, True, self.branches[head])
        self.pull_bodies[number] = body
        return number

    def edit_pull(self, number: int, body: str) -> None:
        self.pull_bodies[number] = body

    def set_draft(self, number: int, draft: bool) -> None:
        head = self._head(number)
        self.pulls[head] = replace(self.pulls[head], draft=draft)

    def reviews(self, number: int) -> list[Review]:
        return list(self.review_list.get(number, []))

    def merge(self, number: int, sha: str) -> None:
        head = self._head(number)
        if self.pulls[head].head_sha != sha:
            raise GitHubError("Head branch was modified. Review and try the merge again.")
        self.merges.append((number, sha))
        self.pulls[head] = replace(self.pulls[head], state="closed", merged=True)

    def dispatch(self, workflow: str, inputs: Mapping[str, str]) -> None:
        self.dispatched.append({"workflow": workflow, **inputs})

    def cancel(self, run_name: str) -> None:
        self.cancelled.append(run_name)

    def _head(self, number: int) -> str:
        return next(head for head, pr in self.pulls.items() if pr.number == number)

    # People's side.

    def open_issue(self, body: str, title: str = "Task", labels: tuple[str, ...] = ("factory",)):
        number = next(self.ids)
        self.issues_by_number[number] = Issue(number, title, body, "open", labels)
        return number

    def label(self, number: int, label: str, actor: str = "evan") -> None:
        self.add_labels(number, [label])
        self.events.setdefault(number, []).append(LabelEvent(next(self.ids), label, actor))

    def comment_as(self, number: int, body: str, author: str) -> None:
        self.comment_list.setdefault(number, []).append(Comment(next(self.ids), body, author))

    def review(self, number: int, state: str, sha: str, author: str = "evan", body: str = ""):
        review = Review(next(self.ids), state, sha, author, body)
        self.review_list.setdefault(number, []).append(review)

    def close(self, number: int) -> None:
        self.issues_by_number[number] = replace(self.issues_by_number[number], state="closed")
