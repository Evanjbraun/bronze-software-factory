from datetime import timedelta

import pytest
from helpers import (
    NOW,
    approve,
    built,
    checks,
    ctx,
    finished,
    gates,
    launches,
    only,
    reviewing,
    step,
)

from factory.model import (
    CancelRun,
    ChangesRequested,
    Criterion,
    EnqueueMerge,
    Finding,
    GateResult,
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
    RunGates,
    State,
    Task,
)
from factory.transition import transition

BLOCKING = Finding(severity="blocking", location="app.py:3", issue="no auth check")


def test_a_task_goes_from_approval_to_merge():
    tasks, commands = step({}, approve())
    build = only(commands, LaunchRun)
    assert (tasks["1"].state, build.role, build.start_sha) == (State.RUNNING, Role.BUILDER, "base")

    tasks, commands = step(tasks, finished(build, head_sha="c1"))
    assert tasks["1"].state == State.CHECKING
    assert only(commands, Publish).sha == only(commands, RunGates).sha == "c1"

    tasks, commands = step(tasks, gates("1", "c1"), checks("1", "c1"))
    review = only(commands, LaunchRun)
    assert (tasks["1"].state, review.role, review.start_sha) == (
        State.REVIEWING,
        Role.REVIEWER,
        "c1",
    )

    tasks, commands = step(tasks, finished(review))
    assert tasks["1"].state == State.AWAITING_APPROVAL
    assert "Add a health endpoint" in only(commands, MarkReady).packet

    tasks, commands = step(tasks, PRApproved(id="approved", task="1", sha="c1"))
    assert (tasks["1"].state, only(commands, EnqueueMerge).sha) == (State.MERGING, "c1")

    tasks, _ = step(tasks, Merged(id="merged", task="1", sha="c1"))
    assert tasks["1"].state == State.DONE


def test_approval_of_an_older_commit_is_ignored():
    tasks, launch = reviewing({})
    tasks, _ = step(tasks, finished(launch))
    tasks, commands = step(tasks, PRApproved(id="approved", task="1", sha="old"))
    assert tasks["1"].state == State.AWAITING_APPROVAL and not commands


def test_a_repeated_event_changes_nothing():
    tasks, commands = step({}, approve())
    event = finished(only(commands, LaunchRun), head_sha="c1")
    tasks, _ = step(tasks, event)
    again, commands = transition(tasks["1"], event, ctx())
    assert again is tasks["1"] and commands == []


def test_a_timed_out_run_is_replaced_and_its_late_result_only_records_its_cost():
    tasks, commands = step({}, approve())
    first = only(commands, LaunchRun)
    later = NOW + timedelta(minutes=91)
    tasks, commands = step(tasks, now=later)
    assert only(commands, CancelRun).run == first.run
    second = only(commands, LaunchRun)
    assert second.run != first.run and tasks["1"].state == State.RUNNING

    tasks, commands = step(tasks, finished(first, head_sha="stale", cost=3.0), now=later)
    assert tasks["1"].active_run is not None and tasks["1"].active_run.id == second.run
    assert tasks["1"].head_sha == "" and not commands
    assert tasks["1"].runs[0].cost_usd == 3.0


def test_failing_checks_go_back_to_the_builder_with_the_failures():
    tasks, _ = built({})
    tasks, commands = step(tasks, gates("1", "c1"), checks("1", "c1", "unit tests"))
    repair = only(commands, LaunchRun)
    assert (repair.role, repair.start_sha) == (Role.BUILDER, "c1")
    assert repair.notes == ("check failed: unit tests",)


def test_the_same_failures_twice_block_the_task():
    tasks, _ = built({})
    tasks, commands = step(tasks, gates("1", "c1"), checks("1", "c1", "unit tests"))
    tasks, _ = step(tasks, finished(only(commands, LaunchRun), head_sha="c2"))
    tasks, commands = step(tasks, gates("1", "c2"), checks("1", "c2", "unit tests"))
    assert tasks["1"].state == State.BLOCKED and "no progress" in tasks["1"].reason
    assert only(commands, Report).state == State.BLOCKED


def test_a_task_fails_when_its_attempts_are_used():
    tasks, _ = built({}, max_attempts=2)
    tasks, commands = step(tasks, gates("1", "c1"), checks("1", "c1", "lint"), max_attempts=2)
    tasks, _ = step(tasks, finished(only(commands, LaunchRun), head_sha="c2"), max_attempts=2)
    tasks, commands = step(tasks, gates("1", "c2"), checks("1", "c2", "types"), max_attempts=2)
    assert tasks["1"].state == State.FAILED and "types" in tasks["1"].reason
    assert not launches(commands)


def test_a_build_without_a_new_commit_is_a_failed_attempt():
    tasks, commands = step({}, approve())
    tasks, commands = step(tasks, finished(only(commands, LaunchRun), head_sha="base"))
    assert "no new commit" in only(commands, LaunchRun).notes[0]


def test_a_change_to_protected_paths_goes_to_the_maintainer():
    tasks, _ = built({})
    untrusted = GateResult(name="protected_paths", status="untrusted", message="ci.yml changed")
    tasks, commands = step(tasks, gates("1", "c1", untrusted), checks("1", "c1"))
    assert (tasks["1"].state, tasks["1"].reason) == (State.NEEDS_DECISION, "ci.yml changed")
    assert not launches(commands)


@pytest.mark.parametrize(
    "outcome, state",
    [(Outcome.UNCLEAR, State.NEEDS_DECISION), (Outcome.NO_ACCESS, State.BLOCKED)],
)
def test_unclear_requirements_and_missing_access_stop_with_the_builders_words(outcome, state):
    tasks, commands = step({}, approve())
    launch = only(commands, LaunchRun)
    tasks, commands = step(tasks, finished(launch, outcome, summary="no sandbox key"))
    assert (tasks["1"].state, tasks["1"].reason) == (state, "no sandbox key")
    assert only(commands, Report).reason == "no sandbox key"


def test_infrastructure_failures_retry_then_block():
    tasks, commands = step({}, approve(), max_attempts=2)
    for _ in range(2):
        launch = only(commands, LaunchRun)
        tasks, commands = step(tasks, finished(launch, Outcome.INFRA), max_attempts=2)
    assert tasks["1"].state == State.BLOCKED and "infrastructure" in tasks["1"].reason


def test_blocking_review_findings_get_one_repair_then_fail():
    tasks, review = reviewing({})
    tasks, commands = step(tasks, finished(review, findings=(BLOCKING,)))
    repair = only(commands, LaunchRun)
    assert repair.notes == ("Review, app.py:3: no auth check",)

    tasks, _ = step(tasks, finished(repair, head_sha="c2"))
    tasks, commands = step(tasks, gates("1", "c2"), checks("1", "c2"))
    other = BLOCKING.model_copy(update={"issue": "a different issue"})
    tasks, _ = step(tasks, finished(only(commands, LaunchRun), findings=(other,)))
    assert tasks["1"].state == State.FAILED and "blocking" in tasks["1"].reason


def test_review_notes_reach_the_packet_without_a_repair():
    tasks, review = reviewing({})
    note = Finding(severity="note", location="app.py:9", issue="name could be clearer")
    tasks, commands = step(tasks, finished(review, findings=(note,)))
    assert "name could be clearer" in only(commands, MarkReady).packet


def test_requested_changes_start_a_repair_with_the_maintainers_notes():
    tasks, review = reviewing({})
    tasks, _ = step(tasks, finished(review))
    request = ChangesRequested(id="cr", task="1", sha="c1", notes=("use the shared client",))
    tasks, commands = step(tasks, request)
    assert only(commands, LaunchRun).notes == ("Maintainer: use the shared client",)


def test_a_rejected_merge_starts_a_repair():
    tasks, review = reviewing({})
    tasks, _ = step(tasks, finished(review))
    tasks, _ = step(tasks, PRApproved(id="approved", task="1", sha="c1"))
    tasks, commands = step(tasks, MergeRejected(id="mr", task="1", sha="c1", reason="conflict"))
    assert "conflict" in only(commands, LaunchRun).notes[0]


def test_closing_the_pr_cancels_the_task_and_its_run():
    tasks, commands = step({}, approve())
    run = only(commands, LaunchRun).run
    tasks, commands = step(tasks, PRClosed(id="closed", task="1"))
    assert tasks["1"].state == State.CANCELLED and only(commands, CancelRun).run == run
    assert tasks["1"].active_run is None


def test_a_task_waits_for_its_dependencies_to_merge():
    tasks, commands = step({}, approve("2", depends_on=("1",)))
    assert tasks["2"].state == State.WAITING and not commands
    tasks, commands = step(tasks, merged=("1",))
    assert only(commands, LaunchRun).task == "2"


def test_an_incomplete_contract_needs_a_decision_and_reapproval_restarts_it():
    unchecked = (Criterion(text="works", check=""),)
    tasks, commands = step({}, approve(acceptance=unchecked))
    assert tasks["1"].state == State.NEEDS_DECISION and "'works'" in tasks["1"].reason
    tasks, commands = step(tasks, approve(event_id="approve:1:again"))
    assert only(commands, LaunchRun).role == Role.BUILDER


def test_reapproval_after_failure_gives_fresh_attempts():
    tasks, _ = built({}, max_attempts=1)
    tasks, _ = step(tasks, gates("1", "c1"), checks("1", "c1", "lint"), max_attempts=1)
    assert tasks["1"].state == State.FAILED
    tasks, commands = step(tasks, approve(event_id="approve:1:again"), max_attempts=1)
    assert only(commands, LaunchRun).start_sha == "base"


def test_high_risk_work_doesnt_run_unattended_by_default():
    tasks, commands = step({}, approve(risk="high"))
    assert tasks["1"].state == State.NEEDS_DECISION and not launches(commands)


def test_an_event_for_another_task_is_refused():
    with pytest.raises(ValueError, match="task 2"):
        transition(Task(id="1"), approve("2"), ctx())


def test_events_for_unknown_tasks_are_dropped():
    tasks, commands = step({}, PRClosed(id="closed", task="99"))
    assert tasks == {} and commands == []
