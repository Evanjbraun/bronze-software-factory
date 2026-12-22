"""The morning report: what needs the maintainer, what's running, and what it cost."""

from collections.abc import Iterable
from datetime import datetime, timedelta

from factory.dispatch import breaker_open, month_start, open_prs, spent
from factory.feed import Control
from factory.limits import Limits
from factory.model import State, Task

SECTIONS = (
    ("Ready for your approval", (State.AWAITING_APPROVAL,)),
    ("Needs a decision", (State.NEEDS_DECISION,)),
    ("Blocked", (State.BLOCKED,)),
    ("Failed", (State.FAILED,)),
    ("Running", (State.RUNNING, State.CHECKING, State.REVIEWING, State.MERGING)),
    ("Queued", (State.READY, State.WAITING)),
)


def render_report(
    tasks: Iterable[Task],
    limits: Limits,
    now: datetime,
    control: Control | None = None,
    parked: int = 0,
) -> str:
    tasks = sorted(tasks, key=lambda t: t.id)
    day = spent(tasks, now - timedelta(days=1))
    month = spent(tasks, month_start(now))
    out = [
        f"# Factory report, {now:%Y-%m-%d %H:%M} UTC",
        "",
        f"Spend: ${day:.2f} of ${limits.max_day_usd:.2f} in the last 24 hours, "
        f"${month:.2f} of ${limits.max_month_usd:.2f} this month. "
        f"Open PRs: {open_prs(tasks)} of {limits.max_open_prs}.",
    ]
    if control and control.stopped:
        why = f": {control.reason}" if control.reason else ""
        when = f" at {control.at:%Y-%m-%d %H:%M} UTC" if control.at else ""
        who = control.by or "someone"
        out.append(f"**Stopped** by {who}{when}{why}. No agent run starts until resumed.")
    if breaker_open(tasks, now):
        out.append(
            "**Dispatch is paused:** the last runs failed for infrastructure or provider reasons."
        )
    if limits.max_workers == 0:
        out.append("**Dispatch is stopped:** FACTORY_MAX_WORKERS is 0.")
    if parked:
        out.append(
            f"**Parked submissions: {parked}.** The factory couldn't take them after repeated "
            "tries; the dispatcher's log says why. Fix that, then send them back to the inbox."
        )
    for title, states in SECTIONS:
        lines = [_line(t, now) for t in tasks if t.state in states]
        if lines:
            out += ["", f"## {title}", "", *lines]
    return "\n".join(out) + "\n"


def _line(task: Task, now: datetime) -> str:
    objective = task.contract.objective if task.contract else ""
    detail = task.reason
    run = task.active_run
    if run:
        detail = f"{run.role} running for {int((now - run.started_at).total_seconds() // 60)} min"
    elif task.state == State.READY:
        detail = f"next: {task.next_role}"
    cost = sum(r.cost_usd for r in task.runs)
    return f"- Task {task.id}: {objective} ({task.state}, ${cost:.2f})" + (
        f". {detail}" if detail else ""
    )
