from datetime import timedelta

from helpers import NOW, approve, built, checks, ctx, finished, gates, launches, only, step

from factory.dispatch import Step, admit, breaker_open, dispatch
from factory.limits import Limits
from factory.model import ContractApproved, LaunchRun, Outcome, Run, Start, State, Task


def test_starts_no_more_runs_than_workers():
    tasks, commands = step({}, approve("1"), approve("2"), approve("3"), max_workers=2)
    assert len(launches(commands)) == 2
    assert sorted(t.state for t in tasks.values()) == [State.READY, State.RUNNING, State.RUNNING]


def test_zero_workers_stops_dispatch():
    tasks, commands = step({}, approve(), max_workers=0)
    assert tasks["1"].state == State.READY and not launches(commands)


def test_new_work_waits_while_the_review_queue_is_full_but_repairs_continue():
    tasks, _ = built({}, "1", "c1", max_open_prs=1)
    tasks, commands = step(tasks, approve("2"), max_open_prs=1)
    assert tasks["2"].state == State.READY and not launches(commands)

    tasks, commands = step(tasks, gates("1", "c1"), checks("1", "c1", "lint"), max_open_prs=1)
    assert only(commands, LaunchRun).task == "1"


def test_runs_in_flight_reserve_their_budget_against_the_daily_cap():
    tasks, commands = step({}, approve("1"), approve("2"), max_day_usd=15, max_attempt_usd=10)
    assert [launch.task for launch in launches(commands)] == ["1"]


def test_past_spend_counts_against_the_caps():
    spent = Run(
        id="0-builder-1",
        role="builder",
        started_at=NOW - timedelta(hours=3),
        finished_at=NOW - timedelta(hours=2),
        outcome=Outcome.SUCCEEDED,
        cost_usd=35,
    )
    old = Task(id="0", state=State.DONE, runs=(spent,))
    ready = Task(id="1", state=State.READY, approved_at=NOW)
    assert admit([old, ready], Limits(max_day_usd=40), NOW) == []
    assert admit([old, ready], Limits(max_day_usd=40), NOW + timedelta(days=1)) == ["1"]
    assert admit([old, ready], Limits(max_month_usd=40), NOW + timedelta(days=1)) == []


def test_a_contract_budget_overrides_the_default_per_run():
    _, commands = step({}, approve(budget_usd=2.5))
    assert only(commands, LaunchRun).budget_usd == 2.5


def test_open_prs_go_first_then_the_oldest_approval():
    def ready(task_id: str, minutes_ago: int, head_sha: str = "") -> Task:
        approved = NOW - timedelta(minutes=minutes_ago)
        return Task(id=task_id, state=State.READY, approved_at=approved, head_sha=head_sha)

    queue = [ready("new", 5), ready("old", 50), ready("repair", 1, head_sha="c1")]
    assert admit(queue, Limits(max_workers=3), NOW) == ["repair", "old", "new"]


def test_the_breaker_opens_after_three_infrastructure_failures_and_closes_after_cooldown():
    tasks, commands = step({}, approve("1"), approve("2"), approve("3"), max_workers=3)
    failures = [finished(launch, Outcome.PROVIDER) for launch in launches(commands)]
    tasks, commands = step(tasks, *failures, max_workers=3)
    assert breaker_open(tasks.values(), NOW) and not launches(commands)

    later = NOW + timedelta(hours=1)
    tasks, commands = step(tasks, now=later, max_workers=3)
    assert len(launches(commands)) == 3


def test_the_trace_holds_only_steps_that_did_something():
    trace: list[Step] = []
    tasks, _ = dispatch({}, [approve("1")], ctx(), trace)
    assert [(type(s.event), s.before.state, s.after.state) for s in trace] == [
        (ContractApproved, State.DRAFT, State.READY),
        (Start, State.READY, State.RUNNING),
    ]
    assert isinstance(trace[-1].commands[0], LaunchRun)
    trace.clear()
    dispatch(tasks, [approve("1")], ctx(), trace)  # a duplicate and an idle tick
    assert trace == []
