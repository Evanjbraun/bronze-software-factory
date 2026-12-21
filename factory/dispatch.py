"""One dispatcher run: apply new events, sweep every task, then start what the limits allow.

Every run reconciles all tasks, so a dropped trigger delays work but never loses it. The
scheduled sweep is this same function on a timer.
"""

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import NamedTuple

from factory.limits import Limits
from factory.model import (
    ACTIVE,
    INFRA_OUTCOMES,
    Command,
    ContractApproved,
    Event,
    Outcome,
    Start,
    State,
    Task,
    Tick,
)
from factory.transition import Context, run_budget, transition

BREAKER_FAILURES = 3
BREAKER_COOLDOWN = timedelta(hours=1)


class Step(NamedTuple):
    """One event that changed a task or produced commands: a line of the event log."""

    event: Event
    before: Task
    after: Task
    commands: list[Command]


def dispatch(
    tasks: Mapping[str, Task],
    events: Iterable[Event],
    ctx: Context,
    trace: list[Step] | None = None,
) -> tuple[dict[str, Task], list[Command]]:
    """Apply events, then tick and admit. With `trace`, appends every step that did something."""
    store = dict(tasks)
    commands: list[Command] = []

    def apply(event: Event) -> None:
        task = store.get(event.task)
        if task is None:
            if not isinstance(event, ContractApproved):
                return  # not a factory task
            task = Task(id=event.task)
        store[event.task], new = transition(task, event, ctx)
        commands.extend(new)
        if trace is not None and (new or store[event.task] != task):
            trace.append(Step(event, task, store[event.task], new))

    for event in events:
        apply(event)
    for task_id in list(store):
        apply(Tick(task=task_id))
    for task_id in admit(store.values(), ctx.limits, ctx.now):
        apply(Start(id=f"start:{task_id}:{len(store[task_id].runs)}", task=task_id))
    return store, commands


def admit(tasks: Iterable[Task], limits: Limits, now: datetime) -> list[str]:
    """Ready tasks to start now: open PRs first, then oldest approval, within every cap."""
    tasks = list(tasks)
    tripped = _tripped(tasks)
    if tripped and now - tripped < BREAKER_COOLDOWN:
        return []
    active = [t for t in tasks if t.state in ACTIVE]
    reserved = sum(run_budget(t, limits) for t in active)  # runs in flight may spend this much
    day_room = limits.max_day_usd - spent(tasks, now - timedelta(days=1)) - reserved
    month_room = limits.max_month_usd - spent(tasks, month_start(now)) - reserved
    slots = limits.max_workers - len(active)
    if tripped:  # the pause is over: one run tries again before the rest
        slots = min(slots, 1 - len(active))
    # A first build in flight opens a PR when it finishes, so it holds a place already.
    prs = open_prs(tasks) + sum(1 for t in active if not t.head_sha)
    queue = sorted(
        (t for t in tasks if t.state == State.READY),
        key=lambda t: (not t.head_sha, t.approved_at or now, t.id),
    )
    chosen: list[str] = []
    for task in queue:
        if len(chosen) >= slots:
            break
        budget = run_budget(task, limits)
        if budget > day_room or budget > month_room:
            continue
        if not task.head_sha:  # new work opens a PR; repairs and reviews don't
            if prs >= limits.max_open_prs:
                continue
            prs += 1
        chosen.append(task.id)
        day_room -= budget
        month_room -= budget
    return chosen


def open_prs(tasks: Iterable[Task]) -> int:
    """Pull requests waiting on review or merge: what the review queue holds."""
    return sum(1 for t in tasks if t.head_sha and t.state not in (State.DONE, State.CANCELLED))


def breaker_open(tasks: Iterable[Task], now: datetime) -> bool:
    tripped = _tripped(tasks)
    return tripped is not None and now - tripped < BREAKER_COOLDOWN


def _tripped(tasks: Iterable[Task]) -> datetime | None:
    """When the last of the latest runs ended, if they all failed outside the task."""
    ends = sorted(
        (r.finished_at, r.outcome)
        for t in tasks
        for r in t.runs
        if r.finished_at is not None and r.outcome is not Outcome.CANCELLED
    )
    last = ends[-BREAKER_FAILURES:]
    if len(last) == BREAKER_FAILURES and all(o in INFRA_OUTCOMES for _, o in last):
        return last[-1][0]
    return None


def spent(tasks: Iterable[Task], since: datetime) -> float:
    return sum(
        r.cost_usd
        for t in tasks
        for r in t.runs
        if r.finished_at is not None and r.finished_at >= since
    )


def month_start(now: datetime) -> datetime:
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def counts_since(now: datetime) -> datetime:
    """The earliest a run can have finished and still count against a cap or the breaker.
    A merged or cancelled task's runs count as long as an active one's do."""
    return min(now - timedelta(days=1), month_start(now))
