"""One run of the Durable Orchestrator.

A run gathers what changed: submissions from the ingest path (whatever their source),
results of finished jobs from the runner, and reviews and merges from the code host. It
applies the rules in `dispatch`, carries out the commands, runs the merge queue, saves the
records, and publishes the feed. Each port (store, runner, code host, feed) has a cloud
implementation and an in-memory one for tests.
"""

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Any, Protocol

from pydantic import field_validator

from factory.contract import acceptance_test_files
from factory.dispatch import Step, counts_since, dispatch
from factory.feed import (
    Storage,
    TaskStatus,
    compact,
    entries,
    publish,
    read_control,
    snapshot,
)
from factory.github.client import GitHub, GitHubError
from factory.jobs import AGENT_KINDS, Job, JobResult, MergeCheck, lost
from factory.limits import Limits
from factory.model import (
    STOPPED,
    AnyCommand,
    CancelRun,
    ChangesRequested,
    Checks,
    ChecksFinished,
    Command,
    Contract,
    ContractApproved,
    EnqueueMerge,
    Event,
    GatesFinished,
    LaunchRun,
    MarkReady,
    Merged,
    MergeRejected,
    PRApproved,
    PRClosed,
    Publish,
    Record,
    Report,
    RunGates,
    State,
    Task,
)
from factory.policy import Policy
from factory.prompts import read_prompts, refresh, write_prompts
from factory.report import render_report
from factory.transition import Context

MAX_PASSES = 6  # one result can unlock a merge, which unlocks more; never loop forever
MAX_JOB_DEATHS = 3  # a check that keeps dying becomes a failure the task can act on
TERMINAL = {State.DONE, State.CANCELLED}
MAX_ID = 64
# What git allows in a branch name, narrowed: no "..", no "." at either end, no ".lock".
REF_SAFE = re.compile(rf"(?!\.)(?!.*\.\.)(?!.*\.$)(?!.*\.lock$)[A-Za-z0-9._-]{{1,{MAX_ID}}}")
REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")


class Submission(Record):
    """A request to run a task, from any source. Being allowed to submit is the approval."""

    id: str  # unique per submission, so a redelivered one is ignored
    repo: str  # owner/name
    contract: Contract
    task: str = ""  # an existing task to restart; empty names a new task after the submission
    source: str = ""  # where it came from, such as "cli" or a ticket's URL
    requested_by: str = ""

    @field_validator("id", "task")
    @classmethod
    def _ref_safe(cls, value: str) -> str:
        # Task IDs become branch names (factory/<task>) and name jobs, so keep them simple.
        if value and not REF_SAFE.fullmatch(value):
            raise ValueError(
                f"{value!r} must be up to {MAX_ID} ASCII letters, digits, '.', '_' and '-', "
                "with no '..', no '.' at either end and no '.lock' ending"
            )
        return value

    @field_validator("repo")
    @classmethod
    def _owner_name(cls, value: str) -> str:
        if not REPO.fullmatch(value):
            raise ValueError(f"{value!r} isn't a repository's owner/name")
        return value


class TaskRecord(Record):
    task: Task
    repo: str
    source: str = ""
    jobs: dict[str, Job] = {}  # launched, results not yet read
    evidence_asked: dict[str, datetime] = {}  # commit -> when its gates and checks were asked for
    merge_asked: dict[str, datetime] = {}  # "<commit>:<default-branch commit>" -> when asked
    merge_checks: tuple[MergeCheck, ...] = ()
    deaths: dict[str, int] = {}  # check -> how many of its jobs ended without a result
    pr: int = 0  # the pull request's number, once opened
    retry: tuple[AnyCommand, ...] = ()  # commands that failed; tried again next run if still due
    revision: int = 0  # bumped on every save; a save expects the revision it loaded


class Conflict(RuntimeError):
    """Another writer saved the task first. The next run re-reads it."""


class Store(Protocol):
    def current(self, since: datetime) -> dict[str, TaskRecord]:
        """Unfinished tasks, and finished ones with a run that ended at or after `since`."""
        ...

    def get(self, task: str) -> TaskRecord | None: ...
    def done(self, tasks: set[str]) -> set[str]: ...
    def save(self, record: TaskRecord, expected: int | None) -> None: ...  # Conflict if stale


class Runner(Protocol):
    def launch(self, job: Job, task: Task) -> str: ...  # a handle to find the job by, or ""
    def cancel(self, job: Job) -> None: ...
    def result(self, job: Job) -> JobResult | None: ...  # None while the job runs


class Orchestrator:
    def __init__(
        self,
        store: Store,
        runner: Runner,
        host: Callable[[str], GitHub],
        policy: Callable[[str], Policy],
        limits: Limits,
        now: Callable[[], datetime],
        feed: Storage,
        say: Callable[[str], None] = print,
        parked: Callable[[], int] = lambda: 0,
    ):
        self.store, self.runner, self.host, self.policy = store, runner, host, policy
        self.limits, self.now, self.feed, self.say = limits, now, feed, say
        self.parked = parked  # how many submissions the ingest path gave up on
        self.unaccepted: list[str] = []  # the last run's submissions to deliver again

    def run(self, submissions: list[Submission]) -> dict[str, TaskRecord]:
        """One run. A failure in one task's step is reported and retried next run, so it
        can't stop the others or lose what was already started; `unaccepted` lists the
        submissions to deliver again."""
        self.unaccepted = []
        control = read_control(self.feed)  # first: if it can't be read, nothing starts
        limits = replace(self.limits, max_workers=0) if control.stopped else self.limits
        records = self.store.current(counts_since(self.now()))  # finished work still costs
        loaded = {n: r.model_copy() for n, r in records.items()}
        risks: dict[str, frozenset[str]] = {}
        events: list[Event] = []
        submitted: dict[str, str] = {}  # submission ID: the task it added or restarted
        for submission in submissions:
            try:
                found = self._submitted(submission, records, loaded, risks)
            except Exception as e:
                self.say(f"submission {submission.id}: {e!r}; it will be delivered again")
                self.unaccepted.append(submission.id)
                continue
            events += found
            if found:
                submitted[submission.id] = submission.task or submission.id
        for n in list(records):
            events += self._retry(records, n)
            events += self._finished_jobs(records, n)
            events += self._safely(n, "reading the code host", self._code_host_events, records[n])
        depends = {
            d for r in records.values() if r.task.contract for d in r.task.contract.depends_on
        }
        merged = frozenset(self.store.done(depends))
        tasks = {n: r.task for n, r in records.items()}
        steps: list[Step] = []
        for _ in range(MAX_PASSES):
            ctx = Context(self.now(), limits, merged, task_risks=risks)
            tasks, commands = dispatch(tasks, events, ctx, steps)
            for n, task in tasks.items():
                records[n] = records[n].model_copy(update={"task": task})
            events = [e for c in commands for e in self._command(c, records)]
            for n in records:
                events += self._safely(n, "the merge queue", self._merge_queue, records, n)
            if not events:
                break
        for n in records:
            self._safely(n, "asking for checks", self._ask_missing_evidence, records, n)
            self._safely(n, "cancelling its jobs", self._cancel_leftovers, records, n)
        unsaved: set[str] = set()
        for n, record in records.items():
            before = loaded.get(n)
            if record != before:
                revision = before.revision if before else 0
                records[n] = record.model_copy(update={"revision": revision + 1})
                try:
                    self.store.save(records[n], before.revision if before else None)
                except Exception as e:  # a Conflict: the next run reads it again
                    self.say(f"task {n}: saving failed: {e!r}")
                    unsaved.add(n)
        # A submission whose task wasn't saved would be lost: deliver it again. A job it
        # started this run is then left unread, which costs less than losing the task.
        self.unaccepted += [s for s, n in submitted.items() if n in unsaved]
        try:
            parked = self.parked()
        except Exception as e:
            self.say(f"counting parked submissions failed: {e!r}")
            parked = 0
        now = self.now()
        status = snapshot(
            [
                TaskStatus(
                    task=r.task,
                    repo=r.repo,
                    source=r.source,
                    jobs=tuple(r.jobs.values()),
                    pr_url=f"https://github.com/{r.repo}/pull/{r.pr}" if r.pr else "",
                )
                for r in records.values()
            ],
            self.limits,
            control,
            now,
            parked,
        )
        log = entries(steps, {n: r.repo for n, r in records.items()}, now)
        tasks_now = [r.task for r in records.values()]
        report = render_report(tasks_now, self.limits, now, control, parked)
        publish(self.feed, status, log, report)
        compact(self.feed, f"{now:%Y-%m-%d}")
        prompts = read_prompts(self.feed)
        fresh = refresh(prompts, (r.repo for r in records.values()), self.host, now, self.say)
        if fresh is not prompts:
            write_prompts(self.feed, fresh)
        return records

    def _submitted(
        self,
        s: Submission,
        records: dict[str, TaskRecord],
        loaded: dict[str, TaskRecord],
        risks: dict[str, frozenset[str]],
    ) -> list[Event]:
        task_id = s.task or s.id
        record = records.get(task_id) or self.store.get(task_id)
        if record and record.repo != s.repo:
            self.say(f"submission {s.id}: task {task_id} belongs to {record.repo}, not {s.repo}")
            return []
        gh = self.host(s.repo)
        main = gh.branch_sha(gh.default_branch) or ""
        if not gh.file_exists(".factory/workflow.yml", main):
            self.say(f"submission {s.id}: {s.repo} has no .factory/; run `factory init` there")
            return []
        policy = self.policy(s.repo)
        frozen = tuple(
            p for p in acceptance_test_files(s.contract, policy) if gh.file_exists(p, main)
        )
        # Only now, with every read done, so a failed one leaves no half-added task.
        if record is None:
            record = TaskRecord(task=Task(id=task_id), repo=s.repo, source=s.source)
        elif task_id not in records:
            loaded[task_id] = record  # a finished task, submitted again
        records[task_id] = record
        risks[task_id] = frozenset(policy.unattended_risks)
        approved = ContractApproved(
            id=f"submission:{s.id}",
            task=task_id,
            contract=s.contract,
            base_sha=main,
            frozen_tests=frozen,
        )
        return [approved]

    def _finished_jobs(self, records: dict[str, TaskRecord], n: str) -> list[Event]:
        record, events = records[n], []
        for job in list(record.jobs.values()):
            try:  # a job whose result can't be read or acted on yet stays, for next run
                record, found = self._finished_job(record, job)
            except Exception as e:
                self.say(f"job {job.id}: reading its result failed: {e!r}")
                continue
            events += found
        records[n] = record
        return events

    def _finished_job(self, record: TaskRecord, job: Job) -> tuple[TaskRecord, list[Event]]:
        result = self.runner.result(job)
        if result is None:
            return record, []
        if result.bundle:  # launched first, so the builder's job stays until it is
            publish = Job(
                id=f"{job.id}-publish",
                kind="publish",
                task=job.task,
                repo=job.repo,
                sha=job.sha,
                branch=job.branch,
                run=job.run,
                launched_at=self.now(),
            )
            publish = publish.model_copy(update={"ref": self.runner.launch(publish, record.task)})
        jobs = {k: v for k, v in record.jobs.items() if k != job.id}
        record = record.model_copy(update={"jobs": jobs})
        if result.died:
            return self._died(record, job, result.died)
        if result.bundle:
            return record.model_copy(update={"jobs": {**record.jobs, publish.id: publish}}), []
        if result.merge_check:
            record = record.model_copy(
                update={"merge_checks": (*record.merge_checks, result.merge_check)}
            )
        return record, list(result.events)

    def _died(self, record: TaskRecord, job: Job, reason: str) -> tuple[TaskRecord, list[Event]]:
        self.say(f"job {job.id} ended without a result: {reason}")
        if job.kind in (*AGENT_KINDS, "publish"):
            return record, [lost(job, reason)]
        key = _check_key(job.kind, job.sha, job.base)
        count = record.deaths.get(key, 0) + 1
        record = record.model_copy(update={"deaths": {**record.deaths, key: count}})
        if job.kind == "evidence":
            asked = {k: v for k, v in record.evidence_asked.items() if k != job.sha}
            record = record.model_copy(update={"evidence_asked": asked})
            if count < MAX_JOB_DEATHS:
                return record, []
            failing = (f"the checks job failed {count} times: {reason}",)
            gates = GatesFinished(
                id=f"gates-lost:{job.sha}", task=job.task, sha=job.sha, results=()
            )
            checks = ChecksFinished(
                id=f"checks-lost:{job.sha}",
                task=job.task,
                sha=job.sha,
                checks=Checks(failing=failing),
            )
            return record, [gates, checks]
        asked = {k: v for k, v in record.merge_asked.items() if k != f"{job.sha}:{job.base}"}
        record = record.model_copy(update={"merge_asked": asked})
        if count < MAX_JOB_DEATHS:
            return record, []
        why = f"the merge check failed {count} times: {reason}"
        rejected = MergeRejected(
            id=f"merge-lost:{job.sha}:{job.base}", task=job.task, sha=job.sha, reason=why
        )
        return record, [rejected]

    def _code_host_events(self, record: TaskRecord) -> list[Event]:
        task, n = record.task, record.task.id
        if not task.head_sha or task.state in TERMINAL:
            return []
        gh = self.host(record.repo)
        pr = gh.pull_for(f"factory/{n}")
        if pr is None:
            return []
        events: list[Event] = []
        if pr.merged:
            events.append(Merged(id=f"merged:{n}:{pr.number}", task=n, sha=pr.head_sha))
        elif pr.state == "closed":
            events.append(PRClosed(id=f"pr-closed:{n}:{pr.number}", task=n))
        for review in gh.reviews(pr.number):
            if not gh.can_write(review.author):
                continue  # only people who could merge it themselves can approve it
            review_id = f"review:{review.id}"
            if review.state == "APPROVED":
                events.append(PRApproved(id=review_id, task=n, sha=review.commit_id))
            elif review.state == "CHANGES_REQUESTED":
                notes = (review.body,) if review.body else ()
                events.append(
                    ChangesRequested(id=review_id, task=n, sha=review.commit_id, notes=notes)
                )
        return events

    def _execute(self, command: Command, records: dict[str, TaskRecord]) -> list[Event]:
        record = records[command.task]
        task, gh = record.task, self.host(record.repo)
        match command:
            case LaunchRun():
                job = Job(
                    id=command.run,
                    kind=command.role.value,
                    task=task.id,
                    repo=record.repo,
                    sha=command.start_sha,
                    branch=command.branch,
                    run=command.run,
                    budget_usd=command.budget_usd,
                    timeout_min=command.timeout_min,
                    launched_at=self.now(),
                )
                self._launch(records, job)
            case CancelRun():
                for job in [j for j in record.jobs.values() if j.run == command.run]:
                    self.runner.cancel(job)
                jobs = {k: j for k, j in record.jobs.items() if j.run != command.run}
                records[task.id] = record.model_copy(update={"jobs": jobs})
            case Publish():
                gh.set_branch(f"factory/{task.id}", command.sha)
                pr = gh.pull_for(f"factory/{task.id}")
                if pr is None or pr.state == "closed":  # a task submitted again gets a new PR
                    title = task.contract.objective if task.contract else f"Task {task.id}"
                    body = f"Factory task {task.id}. The factory fills this in when it's ready."
                    number = gh.create_pull(f"factory/{task.id}", title[:120], body)
                    records[task.id] = record.model_copy(update={"pr": number})
                elif not pr.draft:
                    gh.set_draft(pr.number, True)  # a repair goes back to draft
            case RunGates():
                if command.sha not in record.evidence_asked:
                    self._ask_evidence(records, task.id, command.sha)
            case MarkReady():
                if pr := gh.pull_for(f"factory/{task.id}"):
                    source = f"\n\nRequested from {record.source}." if record.source else ""
                    gh.edit_pull(pr.number, command.packet + source + "\n")
                    gh.set_draft(pr.number, False)
            case EnqueueMerge():
                pass  # the merge queue below checks and merges
            case Report():
                self.say(f"task {task.id}: {command.state}: {command.reason}")
                if pr := gh.pull_for(f"factory/{task.id}"):
                    gh.comment(pr.number, f"**{command.state}**: {command.reason}")
            case _:
                raise ValueError(f"unknown command {command!r}")
        return []

    def _merge_queue(self, records: dict[str, TaskRecord], n: str) -> list[Event]:
        """Check the approved commit merged into the current default branch, then merge it.
        Repositories on personal GitHub accounts have no merge queue of their own."""
        record = records[n]
        task = record.task
        if task.state != State.MERGING:
            return []
        gh = self.host(record.repo)
        main = gh.branch_sha(gh.default_branch) or ""
        check = next(
            (c for c in record.merge_checks if c.sha == task.head_sha and c.base == main), None
        )
        if check is None:
            if f"{task.head_sha}:{main}" not in record.merge_asked:
                attempt = self._try(record, "merge-check", task.head_sha, main)
                job = Job(
                    id=f"{n}-merge-{task.head_sha[:12]}-{main[:12]}-{attempt}",
                    kind="merge-check",
                    task=n,
                    repo=record.repo,
                    sha=task.head_sha,
                    base=main,
                    timeout_min=self.limits.attempt_timeout_min,
                    launched_at=self.now(),
                )
                self._launch(records, job)
                asked = {**records[n].merge_asked, f"{task.head_sha}:{main}": self.now()}
                records[n] = records[n].model_copy(update={"merge_asked": asked})
            return []
        event_id = f"merge-check:{n}:{task.head_sha}:{main}"
        if check.failing:
            reason = ", ".join(check.failing)
            return [MergeRejected(id=event_id, task=n, sha=task.head_sha, reason=reason)]
        pr = gh.pull_for(f"factory/{n}")
        if pr is None:
            return [MergeRejected(id=event_id, task=n, sha=task.head_sha, reason="no pull request")]
        try:
            gh.merge(pr.number, task.head_sha)  # GitHub refuses if the head moved
        except GitHubError as e:
            return [MergeRejected(id=event_id, task=n, sha=task.head_sha, reason=str(e))]
        records[n] = record.model_copy(update={"merge_checks": ()})
        return [Merged(id=f"merged:{n}:{pr.number}", task=n, sha=task.head_sha)]

    def _ask_evidence(self, records: dict[str, TaskRecord], n: str, sha: str) -> None:
        record = records[n]
        job = Job(
            id=f"{n}-evidence-{sha[:12]}-{self._try(record, 'evidence', sha, '')}",
            kind="evidence",
            task=n,
            repo=record.repo,
            sha=sha,
            timeout_min=self.limits.attempt_timeout_min,
            launched_at=self.now(),
        )
        self._launch(records, job)
        asked = {**records[n].evidence_asked, sha: self.now()}
        records[n] = records[n].model_copy(update={"evidence_asked": asked})

    def _ask_missing_evidence(self, records: dict[str, TaskRecord], n: str) -> None:
        """Ask again for gates and checks whose job died."""
        task = records[n].task
        if task.state == State.CHECKING and task.head_sha not in records[n].evidence_asked:
            self._ask_evidence(records, n, task.head_sha)

    def _cancel_leftovers(self, records: dict[str, TaskRecord], n: str) -> None:
        """A task that stopped or finished needs none of its outstanding jobs."""
        record = records[n]
        if record.jobs and (record.task.state in STOPPED or record.task.state in TERMINAL):
            for job in record.jobs.values():
                self.runner.cancel(job)
            records[n] = record.model_copy(update={"jobs": {}})

    def _try(self, record: TaskRecord, kind: str, sha: str, base: str) -> int:
        """Numbers each job of a check, so a new one is never mistaken for one that died."""
        return record.deaths.get(_check_key(kind, sha, base), 0) + 1

    def _launch(self, records: dict[str, TaskRecord], job: Job) -> None:
        record = records[job.task]
        job = job.model_copy(update={"ref": self.runner.launch(job, record.task)})
        records[job.task] = record.model_copy(update={"jobs": {**record.jobs, job.id: job}})

    def _command(self, command: Command, records: dict[str, TaskRecord]) -> list[Event]:
        try:
            return self._execute(command, records)
        except Exception as e:
            self.say(
                f"task {command.task}: {type(command).__name__} failed; next run retries it: {e!r}"
            )
            record = records[command.task]
            retry = (*record.retry, command)
            records[command.task] = record.model_copy(update={"retry": retry})
            return []

    def _retry(self, records: dict[str, TaskRecord], n: str) -> list[Event]:
        """Carry out again the commands that failed last run, those that still matter."""
        record = records[n]
        if not record.retry:
            return []
        records[n] = record.model_copy(update={"retry": ()})
        due = [c for c in record.retry if _still_due(c, record.task)]
        return [e for c in due for e in self._command(c, records)]

    def _safely(
        self, n: str, what: str, step: Callable[..., list[Event] | None], *args: Any
    ) -> list[Event]:
        """One task's step. If it fails, the others go on; the next run tries it again."""
        try:
            return step(*args) or []
        except Exception as e:
            self.say(f"task {n}: {what} failed: {e!r}")
            return []


def _still_due(command: Command, task: Task) -> bool:
    """Whether a command that failed last run still applies to the task as it is now."""
    match command:
        case LaunchRun():
            return task.active_run is not None and task.active_run.id == command.run
        case Publish():
            return task.head_sha == command.sha and task.state not in TERMINAL
        case MarkReady():
            return task.state == State.AWAITING_APPROVAL and task.head_sha == command.sha
        case Report():
            return task.state == command.state
        case CancelRun():
            return True
        case _:  # gates, checks and merges are asked for again from the task's state
            return False


def _check_key(kind: str, sha: str, base: str) -> str:
    """One gates-and-checks or merge check, however many jobs it takes."""
    return f"{kind}:{sha}:{base}"
