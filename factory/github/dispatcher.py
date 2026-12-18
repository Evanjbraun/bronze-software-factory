"""The GitHub backend's dispatcher: one run reads GitHub, applies the orchestrator's rules,
starts jobs, and saves what changed.

Issues are the task store: the `factory:ready` label is a maintainer's approval, and one
comment by the factory holds each task's record. Every run rebuilds its events from GitHub's
current state, so a missed webhook delays work but never loses it.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from factory.contract import acceptance_test_files, parse_issue
from factory.dispatch import dispatch
from factory.github.client import GitHub, GitHubError, Issue
from factory.github.store import Result, Saved, read_record, read_result, render_record
from factory.limits import Limits
from factory.model import (
    STOPPED,
    Cancel,
    CancelRun,
    ChangesRequested,
    Command,
    ContractApproved,
    EnqueueMerge,
    Event,
    LaunchRun,
    MarkReady,
    Merged,
    MergeRejected,
    PRApproved,
    PRClosed,
    Publish,
    Report,
    RunGates,
    State,
    Task,
)
from factory.policy import Policy
from factory.report import render_report
from factory.transition import Context

READY = "factory:ready"
ACTIVE = "factory:active"
DONE = "factory:done"
REPORT = "factory:report"
JOB = "factory-job.yml"
LABELS = {
    "factory": "5319e7",
    READY: "0e8a16",
    ACTIVE: "fbca04",
    DONE: "1d76db",
    REPORT: "c5def5",
    **{f"factory:{s}": "ededed" for s in State if s != State.DRAFT},
}
TERMINAL = {State.DONE, State.CANCELLED}
MAX_PASSES = (
    6  # a job result can unlock a merge, which can unlock another event; never loop forever
)


@dataclass
class Entry:
    issue: Issue
    saved: Saved | None
    record_id: int | None = None
    results: list[Result] = field(default_factory=list)


class Dispatcher:
    def __init__(
        self,
        gh: GitHub,
        policy: Policy,
        limits: Limits,
        bot: str,
        now: Callable[[], datetime],
    ):
        self.gh, self.policy, self.limits, self.bot, self.now = gh, policy, limits, bot, now

    def run(self) -> dict[str, Task]:
        self.gh.ensure_labels(LABELS)
        entries = self._load()
        main = self.gh.branch_sha(self.gh.default_branch) or ""
        merged = frozenset(str(i.number) for i in self.gh.issues(DONE, state="all"))
        tasks = {n: e.saved.task for n, e in entries.items() if e.saved}
        events = [event for n, e in entries.items() for event in self._events(n, e, main)]
        for _ in range(MAX_PASSES):
            ctx = Context(self.now(), self.limits, merged, frozenset(self.policy.unattended_risks))
            tasks, commands = dispatch(tasks, events, ctx)
            events = [e for c in commands for e in self._execute(c, tasks[c.task], entries[c.task])]
            events += [e for n, t in tasks.items() for e in self._merge_queue(t, entries[n], main)]
            if not events:
                break
        for n, task in tasks.items():
            self._recheck_evidence(task, entries[n])
            self._save(task, entries[n])
        self._report(tasks)
        return tasks

    def _load(self) -> dict[str, Entry]:
        issues = {i.number: i for i in self.gh.issues(ACTIVE, state="all")}
        issues |= {i.number: i for i in self.gh.issues(READY)}
        entries = {}
        for number, issue in issues.items():
            entry = Entry(issue, None)
            for comment in self.gh.comments(number):
                if comment.author != self.bot:
                    continue  # only the factory's own comments are trusted
                if saved := read_record(comment.body):
                    entry.saved, entry.record_id = saved, comment.id
                elif result := read_result(comment.body):
                    entry.results.append(result)
            entries[str(number)] = entry
        return entries

    def _events(self, n: str, entry: Entry, main: str) -> list[Event]:
        issue, task = entry.issue, entry.saved.task if entry.saved else None
        events: list[Event] = []
        if approval := self._approval(n, entry, main):
            events.append(approval)
        if issue.state == "closed" and task and task.state not in TERMINAL:
            events.append(Cancel(id=f"issue-closed:{n}", task=n, reason="the issue was closed"))
        events += [e for result in entry.results for e in result.events if e.task == n]
        if task and task.head_sha and (pr := self.gh.pull_for(f"factory/{n}")):
            if pr.merged:
                events.append(Merged(id=f"merged:{n}:{pr.number}", task=n, sha=pr.head_sha))
            elif pr.state == "closed":
                events.append(PRClosed(id=f"pr-closed:{n}:{pr.number}", task=n))
            for review in self.gh.reviews(pr.number):
                if not self.gh.can_write(review.author):
                    continue
                review_id = f"review:{review.id}"
                if review.state == "APPROVED":
                    events.append(PRApproved(id=review_id, task=n, sha=review.commit_id))
                elif review.state == "CHANGES_REQUESTED":
                    notes = (review.body,) if review.body else ()
                    events.append(
                        ChangesRequested(id=review_id, task=n, sha=review.commit_id, notes=notes)
                    )
        return events

    def _approval(self, n: str, entry: Entry, main: str) -> ContractApproved | None:
        issue, task = entry.issue, entry.saved.task if entry.saved else None
        if issue.state != "open" or READY not in issue.labels:
            return None
        labeled = [
            e
            for e in self.gh.label_events(issue.number)
            if e.label == READY and self.gh.can_write(e.actor)
        ]
        if not labeled:
            return None  # someone without write access added the label
        event_id = f"approve:{n}:{labeled[-1].id}"
        if task and event_id in task.seen:
            return None
        try:
            contract = parse_issue(issue.body)
        except ValueError as e:
            self.gh.add_comment(issue.number, f"The factory can't read this contract: {e}")
            self.gh.remove_label(issue.number, READY)
            return None
        frozen = tuple(
            p for p in acceptance_test_files(contract, self.policy) if self.gh.file_exists(p, main)
        )
        return ContractApproved(
            id=event_id, task=n, contract=contract, base_sha=main, frozen_tests=frozen
        )

    def _execute(self, command: Command, task: Task, entry: Entry) -> list[Event]:
        number = entry.issue.number
        match command:
            case LaunchRun():
                self._job(
                    command.role,
                    command.task,
                    command.run,
                    command.start_sha,
                    command.branch,
                    command.budget_usd,
                    command.timeout_min,
                )
            case CancelRun():
                self.gh.cancel(f"factory {command.run}")
            case Publish():
                self.gh.set_branch(f"factory/{command.task}", command.sha)
                pr = self.gh.pull_for(f"factory/{command.task}")
                if pr is None:
                    title = task.contract.objective if task.contract else entry.issue.title
                    body = f"Work for #{number}. The factory fills this in when it's ready."
                    self.gh.create_pull(f"factory/{command.task}", title[:120], body)
                elif not pr.draft:
                    self.gh.set_draft(pr.number, True)  # a repair goes back to draft
            case RunGates():
                self._ask_evidence(command.task, command.sha, entry)
            case MarkReady():
                if pr := self.gh.pull_for(f"factory/{command.task}"):
                    self.gh.edit_pull(pr.number, command.packet + f"\n\nCloses #{number}.\n")
                    self.gh.set_draft(pr.number, False)
            case EnqueueMerge():
                pass  # the merge queue below runs the merge check and the merge
            case Report():
                self.gh.add_comment(number, f"**{command.state}**: {command.reason}")
            case _:
                raise ValueError(f"unknown command {command!r}")
        return []

    def _merge_queue(self, task: Task, entry: Entry, main: str) -> list[Event]:
        """Personal-account repositories have no merge queue, so the factory runs one: check
        the approved commit merged into the current default branch, then merge it."""
        if task.state != State.MERGING:
            return []
        checks = [r.merge_check for r in entry.results if r.merge_check]
        check = next((c for c in checks if c.sha == task.head_sha and c.base == main), None)
        if check is None:
            saved = self._saved(entry)
            if main not in saved.merge_asked:
                self._job(
                    "merge-check",
                    task.id,
                    f"{task.id}-merge-{task.head_sha[:12]}-{main[:12]}",
                    task.head_sha,
                    main,
                    0,
                    self.limits.attempt_timeout_min,
                )
                entry.saved = saved.model_copy(
                    update={"merge_asked": {**saved.merge_asked, main: self.now()}}
                )
            return []
        event_id = f"merge-check:{task.id}:{task.head_sha}:{main}"
        if check.failing:
            reason = ", ".join(check.failing)
            return [MergeRejected(id=event_id, task=task.id, sha=task.head_sha, reason=reason)]
        pr = self.gh.pull_for(f"factory/{task.id}")
        if pr is None:
            reason = "the pull request is gone"
            return [MergeRejected(id=event_id, task=task.id, sha=task.head_sha, reason=reason)]
        try:
            self.gh.merge(pr.number, task.head_sha)  # GitHub refuses if the head moved
        except GitHubError as e:
            return [MergeRejected(id=event_id, task=task.id, sha=task.head_sha, reason=str(e))]
        return [Merged(id=f"merged:{task.id}:{pr.number}", task=task.id, sha=task.head_sha)]

    def _ask_evidence(self, task_id: str, sha: str, entry: Entry) -> None:
        self._job(
            "evidence",
            task_id,
            f"{task_id}-evidence-{sha[:12]}",
            sha,
            "",
            0,
            self.limits.attempt_timeout_min,
        )
        saved = self._saved(entry)
        asked = {**saved.evidence_asked, sha: self.now()}
        entry.saved = saved.model_copy(update={"evidence_asked": asked})

    def _recheck_evidence(self, task: Task, entry: Entry) -> None:
        """A job that dies posts nothing; ask again once it's overdue."""
        if task.state != State.CHECKING:
            return
        asked = self._saved(entry, task).evidence_asked.get(task.head_sha)
        overdue = timedelta(minutes=self.limits.attempt_timeout_min)
        if asked is None or self.now() - asked >= overdue:
            self._ask_evidence(task.id, task.head_sha, entry)

    def _job(
        self,
        kind: str,
        task: str,
        job_id: str,
        sha: str,
        branch: str,
        budget_usd: float,
        timeout_min: int,
    ) -> None:
        inputs = {
            "kind": kind,
            "task": task,
            "id": job_id,
            "sha": sha,
            "branch": branch,
            "budget_usd": f"{budget_usd:.2f}",
            "timeout_min": str(timeout_min),
        }
        self.gh.dispatch(JOB, inputs)

    def _save(self, task: Task, entry: Entry) -> None:
        saved = self._saved(entry, task).model_copy(update={"task": task})
        if saved != entry.saved or entry.record_id is None:
            body = render_record(saved)
            if entry.record_id is None:
                self.gh.add_comment(entry.issue.number, body)
            else:
                self.gh.edit_comment(entry.record_id, body)
        wanted = {f"factory:{task.state}"}  # for DONE this is the label dependents look for
        if task.state not in TERMINAL:
            wanted.add(ACTIVE)
        if task.state not in STOPPED | TERMINAL and READY in entry.issue.labels:
            wanted.add(READY)  # adding it again after a stop is the new approval
        managed = set(LABELS) - {"factory"}
        current = set(entry.issue.labels) & managed
        if add := sorted(wanted - current):
            self.gh.add_labels(entry.issue.number, add)
        for label in sorted(current - wanted):
            self.gh.remove_label(entry.issue.number, label)

    def _report(self, tasks: dict[str, Task]) -> None:
        body = render_report(tasks.values(), self.limits, self.now())
        found = self.gh.issues(REPORT)
        if found:
            if found[0].body != body:
                self.gh.edit_issue(found[0].number, body)
        else:
            self.gh.create_issue("Factory report", body, [REPORT])

    def _saved(self, entry: Entry, task: Task | None = None) -> Saved:
        if entry.saved:
            return entry.saved
        return Saved(task=task or Task(id=str(entry.issue.number)))
