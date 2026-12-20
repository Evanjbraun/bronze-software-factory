from datetime import timedelta

from helpers import NOW, contract

from factory.feed import Control
from factory.limits import Limits
from factory.model import Checks, Finding, GateResult, Outcome, Role, Run, State, Task
from factory.packet import render_packet
from factory.report import render_report


def run(run_id: str, cost: float, outcome: Outcome | None = Outcome.SUCCEEDED, **changes) -> Run:
    return Run(
        id=run_id,
        role=Role.BUILDER,
        started_at=NOW - timedelta(hours=2),
        finished_at=NOW - timedelta(hours=1) if outcome else None,
        outcome=outcome,
        cost_usd=cost,
        **changes,
    )


def test_the_packet_shows_evidence_decisions_and_cost():
    task = Task(
        id="7",
        state=State.AWAITING_APPROVAL,
        contract=contract(),
        head_sha="0123456789abcdef",
        runs=(run("7-builder-1", 2.5, summary="Added /health; no metrics yet."),),
        gates=(GateResult(name="dependencies", status="flag", message="changes package.json"),),
        checks=Checks(url="https://ci/1"),
        findings=(Finding(severity="note", location="app.py:4", issue="rename h"),),
    )
    packet = render_packet(task)
    for expected in (
        "`0123456789ab`",
        "GET /health returns 200: `pytest tests/test_health.py`",
        "CI: passed ([evidence](https://ci/1))",
        "### Needs your decision\n- changes package.json",
        "app.py:4: rename h",
        "Added /health; no metrics yet.",
        "$2.50",
    ):
        assert expected in packet


def test_the_report_groups_tasks_and_shows_spend_against_caps():
    tasks = [
        Task(id="1", state=State.AWAITING_APPROVAL, contract=contract(), head_sha="c1"),
        Task(
            id="2", state=State.BLOCKED, reason="needs the Stripe sandbox key", contract=contract()
        ),
        Task(id="3", state=State.RUNNING, contract=contract(), runs=(run("3-builder-1", 0, None),)),
        Task(id="4", state=State.DONE, runs=(run("4-builder-1", 4),)),
    ]
    report = render_report(tasks, Limits(), NOW)
    assert "$4.00 of $40.00 in the last 24 hours" in report
    assert "Open PRs: 1 of 6" in report
    assert (
        "## Blocked\n\n- Task 2: Add a health endpoint (blocked, $0.00). needs the Stripe" in report
    )
    assert "builder running for 120 min" in report
    assert "## Ready for your approval" in report and "Task 4" not in report


def test_the_report_says_who_stopped_the_factory_and_why():
    control = Control(stopped=True, by="maintainer", at=NOW, reason="reviewing costs")
    report = render_report([], Limits(), NOW, control)
    assert "**Stopped** by maintainer at 2027-01-04 22:00 UTC: reviewing costs." in report
