"""The GitHub dispatcher against an in-memory GitHub: issues in, jobs and pull requests out."""

from datetime import timedelta

from fake_github import BOT, FakeGitHub
from helpers import NOW

from factory.github.dispatcher import READY, Dispatcher
from factory.github.store import MergeCheck, Result, read_record, render_result
from factory.limits import Limits
from factory.model import (
    Checks,
    ChecksFinished,
    Finding,
    GateResult,
    GatesFinished,
    Outcome,
    RunFinished,
    State,
)
from factory.policy import Policy

CONTRACT = """### Objective

Add /health

### Acceptance criteria

- returns 200 | pytest tests/test_health.py

### Risk

low
"""


class World:
    def __init__(self, **limits):
        self.gh, self.now = FakeGitHub(), NOW
        self.dispatcher = Dispatcher(self.gh, Policy(), Limits(**limits), BOT, lambda: self.now)

    def run(self):
        return self.dispatcher.run()

    def approve(self, body: str = CONTRACT, actor: str = "evan") -> int:
        number = self.gh.open_issue(body)
        self.gh.label(number, READY, actor)
        return number

    def jobs(self, kind: str) -> list[dict[str, str]]:
        return [j for j in self.gh.dispatched if j["kind"] == kind]

    def post(self, number: int, result: Result, author: str = BOT) -> None:
        self.gh.comment_as(number, render_result(result, "done"), author)

    def record(self, number: int):
        bodies = [c.body for c in self.gh.comments(number) if c.author == BOT]
        return next(r for r in map(read_record, bodies) if r).task

    def build(self, number: int, sha: str = "c1") -> None:
        job = self.jobs("builder")[-1]
        finished = RunFinished(
            id=f"done:{job['id']}",
            task=str(number),
            run=job["id"],
            outcome=Outcome.SUCCEEDED,
            head_sha=sha,
            cost_usd=0.5,
        )
        self.gh.branches[job["branch"]] = sha
        self.post(number, Result(events=(finished,)))

    def evidence(self, number: int, sha: str = "c1", failing: tuple[str, ...] = ()) -> None:
        gates = GatesFinished(
            id=f"gates:{sha}",
            task=str(number),
            sha=sha,
            results=(GateResult(name="protected_paths", status="pass"),),
        )
        checks = ChecksFinished(
            id=f"checks:{sha}", task=str(number), sha=sha, checks=Checks(failing=failing)
        )
        self.post(number, Result(events=(gates, checks)))

    def review(self, number: int, findings: tuple[Finding, ...] = ()) -> None:
        job = self.jobs("reviewer")[-1]
        finished = RunFinished(
            id=f"done:{job['id']}",
            task=str(number),
            run=job["id"],
            outcome=Outcome.SUCCEEDED,
            findings=findings,
        )
        self.post(number, Result(events=(finished,)))

    def to_approval(self) -> int:
        number = self.approve()
        self.run()
        self.build(number)
        self.run()
        self.evidence(number)
        self.run()
        self.review(number)
        self.run()
        return number


def test_an_approved_issue_starts_a_builder():
    w = World()
    number = w.approve()
    w.run()
    [job] = w.jobs("builder")
    assert (job["task"], job["sha"], job["branch"]) == (
        str(number),
        "m1",
        f"factory-runs/{job['id']}",
    )
    assert w.record(number).state == State.RUNNING
    labels = w.gh.issues_by_number[number].labels
    assert {"factory:running", "factory:active", READY} <= set(labels)
    assert w.gh.issues("factory:report")


def test_a_label_from_someone_without_write_access_is_ignored():
    w = World()
    w.approve(actor="drive-by")
    w.run()
    assert w.gh.dispatched == []


def test_an_unreadable_contract_is_reported_and_unlabelled():
    w = World()
    number = w.approve(body="### Risk\n\nurgent\n")
    w.run()
    assert READY not in w.gh.issues_by_number[number].labels
    assert "can't read this contract" in w.gh.comments(number)[-1].body
    assert w.gh.dispatched == []


def test_a_finished_build_opens_a_draft_pull_request_and_asks_for_evidence():
    w = World()
    number = w.approve()
    w.run()
    w.build(number)
    w.run()
    pr = w.gh.pull_for(f"factory/{number}")
    assert pr is not None and pr.draft and pr.head_sha == "c1"
    assert [j["sha"] for j in w.jobs("evidence")] == ["c1"]
    assert w.record(number).state == State.CHECKING


def test_results_posted_by_anyone_but_the_factory_are_ignored():
    w = World()
    number = w.approve()
    w.run()
    job = w.jobs("builder")[0]
    forged = RunFinished(
        id=f"done:{job['id']}",
        task=str(number),
        run=job["id"],
        outcome=Outcome.SUCCEEDED,
        head_sha="evil",
    )
    w.post(number, Result(events=(forged,)), author="evan")
    w.run()
    assert w.record(number).state == State.RUNNING


def test_a_clean_review_marks_the_pull_request_ready_with_the_packet():
    w = World()
    number = w.to_approval()
    pr = w.gh.pull_for(f"factory/{number}")
    assert pr is not None and not pr.draft
    assert "Add /health" in w.gh.pull_bodies[pr.number]
    assert f"Closes #{number}." in w.gh.pull_bodies[pr.number]
    assert w.record(number).state == State.AWAITING_APPROVAL


def test_approval_runs_a_merge_check_then_merges():
    w = World()
    number = w.to_approval()
    pr = w.gh.pull_for(f"factory/{number}")
    assert pr is not None
    w.gh.review(pr.number, "APPROVED", "c1")
    w.run()
    [check] = w.jobs("merge-check")
    assert (check["sha"], check["branch"]) == ("c1", "m1")
    assert w.gh.merges == []

    w.post(number, Result(merge_check=MergeCheck(sha="c1", base="m1", failing=())))
    w.run()
    assert w.gh.merges == [(pr.number, "c1")]
    assert w.record(number).state == State.DONE
    assert set(w.gh.issues_by_number[number].labels) == {"factory", "factory:done"}


def test_a_merge_check_against_an_old_base_is_run_again():
    w = World()
    number = w.to_approval()
    pr = w.gh.pull_for(f"factory/{number}")
    assert pr is not None
    w.gh.review(pr.number, "APPROVED", "c1")
    w.run()
    w.gh.branches["main"] = "m2"  # someone merged something else meanwhile
    w.post(number, Result(merge_check=MergeCheck(sha="c1", base="m1", failing=())))
    w.run()
    assert w.gh.merges == []
    assert [j["branch"] for j in w.jobs("merge-check")] == ["m1", "m2"]


def test_a_failed_merge_check_sends_the_work_back():
    w = World()
    number = w.to_approval()
    pr = w.gh.pull_for(f"factory/{number}")
    assert pr is not None
    w.gh.review(pr.number, "APPROVED", "c1")
    w.run()
    w.post(number, Result(merge_check=MergeCheck(sha="c1", base="m1", failing=("merge conflict",))))
    w.run()
    assert len(w.jobs("builder")) == 2
    assert w.record(number).repair_notes == ("The merge queue rejected the change: merge conflict",)


def test_reviews_from_people_without_write_access_dont_count():
    w = World()
    number = w.to_approval()
    pr = w.gh.pull_for(f"factory/{number}")
    assert pr is not None
    w.gh.review(pr.number, "APPROVED", "c1", author="drive-by")
    w.run()
    assert w.jobs("merge-check") == []


def test_requested_changes_go_back_to_the_builder_as_a_draft():
    w = World()
    number = w.to_approval()
    pr = w.gh.pull_for(f"factory/{number}")
    assert pr is not None
    w.gh.review(pr.number, "CHANGES_REQUESTED", "c1", body="Use the shared client.")
    w.run()
    assert len(w.jobs("builder")) == 2
    w.build(number, sha="c2")
    w.run()
    pr = w.gh.pull_for(f"factory/{number}")
    assert pr is not None and pr.draft and pr.head_sha == "c2"


def test_closing_the_issue_cancels_the_task_and_its_job():
    w = World()
    number = w.approve()
    w.run()
    w.gh.close(number)
    w.run()
    assert w.record(number).state == State.CANCELLED
    assert w.gh.cancelled == [f"factory {w.jobs('builder')[0]['id']}"]


def test_a_quiet_run_starts_nothing_new():
    w = World()
    number = w.approve()
    w.run()
    before = (list(w.gh.dispatched), list(w.gh.comments(number)))
    w.run()
    assert (w.gh.dispatched, w.gh.comments(number)) == before


def test_evidence_that_never_arrives_is_asked_for_again():
    w = World(attempt_timeout_min=30)
    number = w.approve()
    w.run()
    w.build(number)
    w.run()
    w.now += timedelta(minutes=10)
    w.run()
    assert len(w.jobs("evidence")) == 1
    w.now += timedelta(minutes=30)
    w.run()
    assert len(w.jobs("evidence")) == 2


def test_readding_the_label_after_a_stop_restarts_the_task():
    w = World()
    number = w.approve()
    w.run()
    job = w.jobs("builder")[0]
    unclear = RunFinished(
        id=f"done:{job['id']}",
        task=str(number),
        run=job["id"],
        outcome=Outcome.UNCLEAR,
        summary="Which endpoint?",
    )
    w.post(number, Result(events=(unclear,)))
    w.run()
    assert w.record(number).state == State.NEEDS_DECISION
    assert READY not in w.gh.issues_by_number[number].labels
    w.gh.label(number, READY)
    w.run()
    assert w.record(number).state == State.RUNNING and len(w.jobs("builder")) == 2


def test_frozen_tests_are_the_acceptance_files_on_the_default_branch():
    w = World()
    w.gh.files.add(("tests/test_health.py", "m1"))
    number = w.approve()
    w.run()
    assert w.record(number).frozen_tests == ("tests/test_health.py",)
