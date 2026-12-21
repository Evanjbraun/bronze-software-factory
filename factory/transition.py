"""The Durable Orchestrator's rules: a task and an event in, the new task and commands out.

Pure and deterministic, so every backend runs the same rules and tests need no cloud.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from factory.contract import readiness_problems
from factory.limits import Limits
from factory.model import (
    STOPPED,
    Cancel,
    CancelRun,
    ChangesRequested,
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
    Outcome,
    PRApproved,
    PRClosed,
    Publish,
    Report,
    Role,
    Run,
    RunFinished,
    RunGates,
    Start,
    State,
    Task,
    Tick,
)
from factory.packet import render_packet

Result = tuple[Task, list[Command]]


@dataclass(frozen=True)
class Context:
    now: datetime
    limits: Limits
    merged: frozenset[str] = frozenset()  # tasks whose changes are on the default branch
    unattended_risks: frozenset[str] = field(default_factory=lambda: frozenset({"low", "standard"}))
    task_risks: Mapping[str, frozenset[str]] = field(default_factory=dict)  # per-repo policies

    def risks_for(self, task: str) -> frozenset[str]:
        return self.task_risks.get(task, self.unattended_risks)


def transition(task: Task, event: Event, ctx: Context) -> Result:
    if event.task != task.id:
        raise ValueError(f"event {event.id} is for task {event.task}, not task {task.id}")
    if event.id in task.seen:
        return task, []
    match event:
        case ContractApproved():
            new, commands = _approve(task, event, ctx)
        case Tick():
            new, commands = _tick(task, ctx)
        case Start():
            new, commands = _start(task, ctx)
        case RunFinished():
            new, commands = _run_finished(task, event, ctx)
        case GatesFinished() | ChecksFinished():
            new, commands = _evidence(task, event, ctx)
        case PRApproved():
            new, commands = _pr_approved(task, event)
        case ChangesRequested():
            new, commands = _changes_requested(task, event, ctx)
        case Merged():
            new, commands = _merged(task, ctx)
        case MergeRejected():
            new, commands = _merge_rejected(task, event, ctx)
        case PRClosed():
            new, commands = _cancel(task, ctx, "the pull request was closed without merging")
        case Cancel():
            new, commands = _cancel(task, ctx, event.reason)
        case _:
            raise ValueError(f"unknown event {event!r}")
    # Ticks repeat by design. A start that stopped the task adds no run, so after the task is
    # approved again the next start has the same ID; `_start` checks the state instead.
    if not isinstance(event, Tick | Start):
        new = _set(new, seen=(*new.seen, event.id))
    if new != task:
        new = _set(new, version=task.version + 1)
    return new, commands


def run_budget(task: Task, limits: Limits) -> float:
    if task.contract and task.contract.budget_usd is not None:
        return task.contract.budget_usd
    return limits.max_attempt_usd


def _approve(task: Task, e: ContractApproved, ctx: Context) -> Result:
    if task.state not in STOPPED | {State.DRAFT}:
        return task, []
    task = _set(
        task,
        contract=e.contract,
        base_sha=e.base_sha,
        frozen_tests=e.frozen_tests,
        approved_at=ctx.now,
        first_run=len(task.runs),
        next_role=Role.BUILDER,
        head_sha="",
        gates=None,
        checks=None,
        findings=(),
        repair_notes=(),
        last_failure=(),
        review_repairs=0,
        reason="",
    )
    problems = readiness_problems(e.contract, ctx.risks_for(task.id))
    if task.id in e.contract.depends_on:
        problems.append("the task depends on itself")
    budget = run_budget(task, ctx.limits)
    cap = min(ctx.limits.max_day_usd, ctx.limits.max_month_usd)
    if budget > cap:  # admission would pass it over forever
        problems.append(f"its ${budget:.2f} run budget is over the ${cap:.2f} spend cap")
    if problems:
        return _stop(task, State.NEEDS_DECISION, "; ".join(problems))
    return _ready_or_waiting(task, e.contract, ctx), []


def _ready_or_waiting(task: Task, contract: Contract, ctx: Context) -> Task:
    waiting = [d for d in contract.depends_on if d not in ctx.merged]
    if waiting:
        return _set(task, state=State.WAITING, reason=f"waiting for {', '.join(waiting)} to merge")
    return _set(task, state=State.READY, reason="")


def _tick(task: Task, ctx: Context) -> Result:
    if task.state == State.WAITING and task.contract:
        return _ready_or_waiting(task, task.contract, ctx), []
    run = task.active_run
    if run and ctx.now - run.started_at >= timedelta(minutes=ctx.limits.attempt_timeout_min):
        task, commands = _end_run(task, run, Outcome.TIMED_OUT, ctx)
        task, more = _after_infra(task, run.role, ctx, f"run {run.id} timed out")
        return task, commands + more
    return task, []


def _start(task: Task, ctx: Context) -> Result:
    if task.state != State.READY:
        return task, []
    role = task.next_role
    if task.runs_since_approval(role) >= ctx.limits.max_attempts:
        return _stop(task, State.FAILED, f"all {ctx.limits.max_attempts} {role} runs are used")
    run = Run(id=f"{task.id}-{role}-{len(task.runs) + 1}", role=role, started_at=ctx.now)
    state = State.RUNNING if role == Role.BUILDER else State.REVIEWING
    launch = LaunchRun(
        id=f"launch:{run.id}",
        task=task.id,
        run=run.id,
        role=role,
        start_sha=task.head_sha or task.base_sha,
        branch=f"factory-runs/{run.id}",
        notes=task.repair_notes if role == Role.BUILDER else (),
        budget_usd=run_budget(task, ctx.limits),
        timeout_min=ctx.limits.attempt_timeout_min,
    )
    return _set(task, state=state, runs=(*task.runs, run), reason=""), [launch]


def _run_finished(task: Task, e: RunFinished, ctx: Context) -> Result:
    run = next((r for r in task.runs if r.id == e.run), None)
    if run is None:
        return task, []
    if run.finished_at is not None:
        # A late result from a run the orchestrator ended: its real cost replaces the budget
        # charged when it was stopped. Keep that and its prompt, nothing else.
        if run.outcome in (Outcome.TIMED_OUT, Outcome.CANCELLED) and e.cost_usd:
            update = {"cost_usd": e.cost_usd, "summary": e.summary, "prompt_sha": e.prompt_sha}
            late = run.model_copy(update=update)
            return _replace_run(task, late), []
        return task, []
    done = run.model_copy(
        update={
            "finished_at": ctx.now,
            "outcome": e.outcome,
            "cost_usd": e.cost_usd,
            "summary": e.summary,
            "prompt_sha": e.prompt_sha,
        }
    )
    task = _replace_run(task, done)
    match e.outcome:
        case Outcome.UNCLEAR:
            return _stop(task, State.NEEDS_DECISION, e.summary or "the requirement is unclear")
        case Outcome.NO_ACCESS:
            return _stop(task, State.BLOCKED, e.summary or "access is missing")
        case Outcome.SUCCEEDED if run.role == Role.BUILDER:
            return _built(task, run, e, ctx)
        case Outcome.SUCCEEDED:
            return _reviewed(task, e, ctx)
        case Outcome.FAILED if run.role == Role.BUILDER:
            note = f"The previous attempt gave up: {e.summary or 'no reason given'}"
            return _retry_or_fail(task, ctx, (note,), ("gave up",))
        case _:  # infrastructure, provider, timeout, or a review that couldn't finish
            return _after_infra(task, run.role, ctx, e.summary or str(e.outcome))


def _built(task: Task, run: Run, e: RunFinished, ctx: Context) -> Result:
    if not e.head_sha or e.head_sha in (task.head_sha, task.base_sha):
        note = "The previous attempt reported success but pushed no new commit."
        return _retry_or_fail(task, ctx, (note,), ("no new commit",))
    task = _set(
        task, state=State.CHECKING, head_sha=e.head_sha, gates=None, checks=None, findings=()
    )
    return task, [
        Publish(id=f"publish:{run.id}", task=task.id, run=run.id, sha=e.head_sha),
        RunGates(id=f"gates:{run.id}", task=task.id, sha=e.head_sha),
    ]


def _reviewed(task: Task, e: RunFinished, ctx: Context) -> Result:
    task = _set(task, findings=e.findings)
    blocking = [f for f in e.findings if f.severity == "blocking"]
    if not blocking:
        task = _set(task, state=State.AWAITING_APPROVAL, reason="")
        ready = MarkReady(
            id=f"ready:{task.id}:{task.head_sha}",
            task=task.id,
            sha=task.head_sha,
            packet=render_packet(task),
        )
        return task, [ready]
    if task.review_repairs >= ctx.limits.max_review_repairs:
        reason = f"review found {len(blocking)} blocking issue(s) after the allowed repairs"
        return _stop(task, State.FAILED, reason)
    task = _set(task, review_repairs=task.review_repairs + 1)
    notes = tuple(f"Review, {f.location}: {f.issue}" for f in blocking)
    return _retry_or_fail(task, ctx, notes, tuple(sorted(f.issue for f in blocking)))


def _evidence(task: Task, e: GatesFinished | ChecksFinished, ctx: Context) -> Result:
    if task.state != State.CHECKING or e.sha != task.head_sha:
        return task, []
    if isinstance(e, GatesFinished):
        task = _set(task, gates=e.results)
    else:
        task = _set(task, checks=e.checks)
    if task.gates is None or task.checks is None:
        return task, []
    untrusted = [g.message for g in task.gates if g.status == "untrusted"]
    if untrusted:
        return _stop(task, State.NEEDS_DECISION, "; ".join(untrusted))
    failures = [f"{g.name}: {g.message}" for g in task.gates if g.status == "fail"]
    failures += [f"check failed: {name}" for name in task.checks.failing]
    if failures:
        return _retry_or_fail(task, ctx, tuple(failures), tuple(sorted(failures)))
    return _set(task, state=State.READY, next_role=Role.REVIEWER, reason=""), []


def _pr_approved(task: Task, e: PRApproved) -> Result:
    if task.state != State.AWAITING_APPROVAL or e.sha != task.head_sha:
        return task, []
    merge = EnqueueMerge(id=f"merge:{task.id}:{e.sha}", task=task.id, sha=e.sha)
    return _set(task, state=State.MERGING), [merge]


def _changes_requested(task: Task, e: ChangesRequested, ctx: Context) -> Result:
    if task.state != State.AWAITING_APPROVAL or e.sha != task.head_sha:
        return task, []
    notes = tuple(f"Maintainer: {n}" for n in e.notes) or ("The maintainer requested changes.",)
    return _retry_or_fail(task, ctx, notes, ())


def _merged(task: Task, ctx: Context) -> Result:
    if task.state in (State.DRAFT, State.DONE):
        return task, []
    task, commands = _end_active_run(task, ctx)
    return _set(task, state=State.DONE, reason=""), commands


def _merge_rejected(task: Task, e: MergeRejected, ctx: Context) -> Result:
    if task.state != State.MERGING or e.sha != task.head_sha:
        return task, []
    return _retry_or_fail(task, ctx, (f"The merge queue rejected the change: {e.reason}",), ())


def _cancel(task: Task, ctx: Context, reason: str) -> Result:
    if task.state in (State.DRAFT, State.DONE, State.CANCELLED):
        return task, []
    task, commands = _end_active_run(task, ctx)
    task, more = _stop(task, State.CANCELLED, reason or "cancelled")
    return task, commands + more


def _retry_or_fail(
    task: Task, ctx: Context, notes: tuple[str, ...], signature: tuple[str, ...]
) -> Result:
    """Queue a repair build, unless it would repeat the last failure or exceed the attempts."""
    task = _set(task, repair_notes=notes)
    if signature and signature == task.last_failure:
        return _stop(task, State.BLOCKED, "no progress: the same failures twice in a row")
    task = _set(task, last_failure=signature)
    if task.runs_since_approval(Role.BUILDER) >= ctx.limits.max_attempts:
        reason = f"used all {ctx.limits.max_attempts} attempts; last: " + "; ".join(notes)
        return _stop(task, State.FAILED, reason)
    return _set(task, state=State.READY, next_role=Role.BUILDER, reason=""), []


def _after_infra(task: Task, role: Role, ctx: Context, why: str) -> Result:
    if task.runs_since_approval(role) >= ctx.limits.max_attempts:
        return _stop(task, State.BLOCKED, f"repeated infrastructure failures; last: {why}")
    return _set(task, state=State.READY, next_role=role, reason=f"retrying after: {why}"), []


def _end_active_run(task: Task, ctx: Context) -> Result:
    run = task.active_run
    return _end_run(task, run, Outcome.CANCELLED, ctx) if run else (task, [])


def _end_run(task: Task, run: Run, outcome: Outcome, ctx: Context) -> Result:
    # Stopped before it reported a cost, so it counts its whole budget, the most it could
    # have spent: the spend caps must never undercount.
    cost = run_budget(task, ctx.limits)
    ended = run.model_copy(update={"finished_at": ctx.now, "outcome": outcome, "cost_usd": cost})
    return _replace_run(task, ended), [CancelRun(id=f"cancel:{run.id}", task=task.id, run=run.id)]


def _stop(task: Task, state: State, reason: str) -> Result:
    report = Report(
        id=f"report:{task.id}:{task.version + 1}", task=task.id, state=state, reason=reason
    )
    return _set(task, state=state, reason=reason), [report]


def _replace_run(task: Task, run: Run) -> Task:
    return _set(task, runs=tuple(run if r.id == run.id else r for r in task.runs))


def _set(task: Task, **update: object) -> Task:
    return task.model_copy(update=update)
