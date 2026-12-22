"""The Durable Orchestrator with in-memory ports: a submission in, jobs and a pull request out."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pytest
from fake_github import FakeGitHub
from helpers import NOW, MemoryStorage, contract
from pydantic import ValidationError

from factory.feed import Control, read_log, read_status, write_control
from factory.github.client import GitHubError
from factory.jobs import Job, JobResult, MergeCheck
from factory.limits import Limits
from factory.model import (
    Checks,
    ChecksFinished,
    GateResult,
    GatesFinished,
    Outcome,
    RunFinished,
    State,
    Task,
)
from factory.orchestrator import Conflict, Orchestrator, Submission, TaskRecord
from factory.policy import Policy
from factory.prompts import read_prompts

REPO = "acme/app"


@dataclass
class FakeStore:
    records: dict[str, TaskRecord] = field(default_factory=dict)

    def current(self, since: datetime) -> dict[str, TaskRecord]:
        finished = {State.DONE, State.CANCELLED}
        return {
            n: r
            for n, r in self.records.items()
            if r.task.state not in finished
            or any(run.finished_at and run.finished_at >= since for run in r.task.runs)
        }

    def get(self, task: str) -> TaskRecord | None:
        return self.records.get(task)

    def done(self, tasks: set[str]) -> set[str]:
        return {t for t in tasks if t in self.records and self.records[t].task.state == "done"}

    def save(self, record: TaskRecord, expected: int | None) -> None:
        stored = self.records.get(record.task.id)
        if (stored.revision if stored else None) != expected:
            raise Conflict(record.task.id)
        self.records[record.task.id] = record


@dataclass
class FakeRunner:
    launched: list[Job] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)
    results: dict[str, JobResult] = field(default_factory=dict)

    def launch(self, job: Job, task: Task) -> str:
        self.launched.append(job)
        return ""

    def cancel(self, job: Job) -> None:
        self.cancelled.append(job.id)

    def result(self, job: Job) -> JobResult | None:
        return self.results.get(job.id)


class World:
    def __init__(self, **limits):
        self.gh, self.store, self.runner, self.now = FakeGitHub(), FakeStore(), FakeRunner(), NOW
        self.feed = MemoryStorage()
        self.orchestrator = Orchestrator(
            self.store,
            self.runner,
            lambda repo: self.gh,
            lambda repo: Policy(),
            Limits(**limits),
            lambda: self.now,
            self.feed,
            say=lambda _: None,
        )

    def run(self, *submissions: Submission):
        return self.orchestrator.run(list(submissions))

    def submit(self, sid: str = "s1", **changes) -> str:
        self.run(Submission(id=sid, repo=REPO, contract=contract(**changes), source="cli"))
        return sid

    def jobs(self, kind: str) -> list[Job]:
        return [j for j in self.runner.launched if j.kind == kind]

    def record(self, task: str = "s1") -> TaskRecord:
        return self.store.records[task]

    def finish(self, job: Job, *events, **fields) -> None:
        self.runner.results[job.id] = JobResult(job=job.id, events=events, **fields)

    def build(self, sha: str = "c1") -> None:
        builder = self.jobs("builder")[-1]
        done = RunFinished(
            id=f"done:{builder.run}",
            task=builder.task,
            run=builder.run,
            outcome=Outcome.SUCCEEDED,
            head_sha=sha,
            cost_usd=0.5,
        )
        self.finish(builder, done, bundle=True)
        self.run()
        publish = self.jobs("publish")[-1]
        self.gh.branches[builder.branch] = sha
        self.finish(publish, done)
        self.run()

    def evidence(self, sha: str = "c1", failing: tuple[str, ...] = ()) -> None:
        job = next(j for j in reversed(self.jobs("evidence")) if j.sha == sha)
        gates = GatesFinished(
            id=f"gates:{sha}",
            task=job.task,
            sha=sha,
            results=(GateResult(name="protected_paths", status="pass"),),
        )
        checks = ChecksFinished(
            id=f"checks:{sha}", task=job.task, sha=sha, checks=Checks(failing=failing)
        )
        self.finish(job, gates, checks)
        self.run()

    def review(self) -> None:
        job = self.jobs("reviewer")[-1]
        done = RunFinished(
            id=f"done:{job.run}", task=job.task, run=job.run, outcome=Outcome.SUCCEEDED
        )
        self.finish(job, done)
        self.run()

    def to_approval(self) -> None:
        self.submit()
        self.build()
        self.evidence()
        self.review()


def test_a_submission_starts_a_builder_on_the_default_branch():
    w = World()
    w.submit()
    [job] = w.jobs("builder")
    assert (job.task, job.repo, job.sha, job.branch) == (
        "s1",
        REPO,
        "m1",
        f"factory-runs/{job.run}",
    )
    record = w.record()
    assert record.task.state == State.RUNNING and record.source == "cli"
    assert record.revision == 1 and job.id in record.jobs
    assert b"Factory report" in (w.feed.read("report.md") or b"")
    assert read_prompts(w.feed).heads == {REPO: "m1"}


def test_a_repository_without_factory_settings_is_refused():
    w = World()
    del w.gh.files[(".factory/workflow.yml", "m1")]
    w.submit()
    assert w.runner.launched == [] and w.store.records == {}


def test_a_redelivered_submission_starts_nothing_new():
    w = World()
    sid = w.submit()
    w.run(Submission(id=sid, repo=REPO, contract=contract()))
    assert len(w.jobs("builder")) == 1


def test_a_build_is_published_before_the_task_sees_it():
    w = World()
    w.submit()
    builder = w.jobs("builder")[0]
    done = RunFinished(
        id=f"done:{builder.run}",
        task="s1",
        run=builder.run,
        outcome=Outcome.SUCCEEDED,
        head_sha="c1",
    )
    w.finish(builder, done, bundle=True)
    w.run()
    [publish] = w.jobs("publish")
    assert (publish.run, publish.branch) == (builder.run, builder.branch)
    assert w.record().task.state == State.RUNNING  # nothing published yet

    w.gh.branches[builder.branch] = "c1"
    w.finish(publish, done)
    w.run()
    pr = w.gh.pull_for("factory/s1")
    assert pr is not None and pr.draft and pr.head_sha == "c1"
    assert [j.sha for j in w.jobs("evidence")] == ["c1"]
    assert w.record().task.state == State.CHECKING
    status = read_status(w.feed)
    assert status is not None
    assert status.tasks[0].pr_url == f"https://github.com/{REPO}/pull/{pr.number}"


def test_a_clean_review_marks_the_pull_request_ready_with_the_packet():
    w = World()
    w.to_approval()
    pr = w.gh.pull_for("factory/s1")
    assert pr is not None and not pr.draft
    assert "Add a health endpoint" in w.gh.bodies[pr.number]
    assert "Requested from cli." in w.gh.bodies[pr.number]
    assert w.record().task.state == State.AWAITING_APPROVAL


def test_approval_runs_a_merge_check_then_merges():
    w = World()
    w.to_approval()
    pr = w.gh.pull_for("factory/s1")
    assert pr is not None
    w.gh.review(pr.number, "APPROVED", "c1")
    w.run()
    [check] = w.jobs("merge-check")
    assert (check.sha, check.base) == ("c1", "m1") and w.gh.merges == []

    w.finish(check, merge_check=MergeCheck(sha="c1", base="m1", failing=()))
    w.run()
    assert w.gh.merges == [(pr.number, "c1")]
    assert w.record().task.state == State.DONE


def test_a_merged_task_still_counts_against_the_daily_cap():
    w = World(max_attempt_usd=1, max_day_usd=1.5)
    w.to_approval()  # the build cost $0.50
    pr = w.gh.pull_for("factory/s1")
    assert pr is not None
    w.gh.review(pr.number, "APPROVED", "c1")
    w.run()
    w.finish(w.jobs("merge-check")[0], merge_check=MergeCheck(sha="c1", base="m1", failing=()))
    w.run()
    assert w.record().task.state == State.DONE

    w.submit("s2", budget_usd=1.2)  # $1.00 of room is left today
    assert w.record("s2").task.state == State.READY and len(w.jobs("builder")) == 1
    status = read_status(w.feed)
    assert status is not None and status.spent_day_usd == 0.5

    w.now += timedelta(days=1, minutes=1)
    w.run()  # yesterday's spend has aged out of the 24 hours
    assert w.record("s2").task.state == State.RUNNING


def test_a_merge_check_against_an_old_base_runs_again():
    w = World()
    w.to_approval()
    pr = w.gh.pull_for("factory/s1")
    assert pr is not None
    w.gh.review(pr.number, "APPROVED", "c1")
    w.run()
    w.gh.branches["main"] = "m2"
    w.finish(w.jobs("merge-check")[0], merge_check=MergeCheck(sha="c1", base="m1", failing=()))
    w.run()
    assert w.gh.merges == [] and [j.base for j in w.jobs("merge-check")] == ["m1", "m2"]


def test_a_failed_merge_check_sends_the_work_back():
    w = World()
    w.to_approval()
    pr = w.gh.pull_for("factory/s1")
    assert pr is not None
    w.gh.review(pr.number, "APPROVED", "c1")
    w.run()
    failing = MergeCheck(sha="c1", base="m1", failing=("merge conflict",))
    w.finish(w.jobs("merge-check")[0], merge_check=failing)
    w.run()
    assert len(w.jobs("builder")) == 2
    assert "merge conflict" in w.record().task.repair_notes[0]


def test_reviews_only_count_from_people_with_write_access():
    w = World()
    w.to_approval()
    pr = w.gh.pull_for("factory/s1")
    assert pr is not None
    w.gh.review(pr.number, "APPROVED", "c1", author="drive-by")
    w.run()
    assert w.jobs("merge-check") == []


def test_a_job_that_dies_is_an_infrastructure_failure_for_its_run():
    w = World()
    w.submit()
    builder = w.jobs("builder")[0]
    w.runner.results[builder.id] = JobResult(job=builder.id, died="OutOfMemoryError")
    w.run()
    run = w.record().task.runs[0]
    assert (run.outcome, run.summary) == (Outcome.INFRA, "OutOfMemoryError")
    assert len(w.jobs("builder")) == 2  # retried


def test_evidence_jobs_that_keep_dying_become_a_failure_the_task_can_act_on():
    w = World()
    w.submit()
    w.build()
    for _ in range(3):
        job = w.jobs("evidence")[-1]
        w.runner.results[job.id] = JobResult(job=job.id, died="image pull failed")
        w.run()
        del w.runner.results[job.id]
    assert "the checks job failed 3 times" in w.record().task.repair_notes[0]


def test_closing_the_pull_request_cancels_the_task_and_its_jobs():
    w = World()
    w.submit()
    w.build()
    pr = w.gh.pull_for("factory/s1")
    assert pr is not None
    w.gh.close_pull(pr.number)
    w.run()
    assert w.record().task.state == State.CANCELLED
    assert w.runner.cancelled == [w.jobs("evidence")[0].id] and w.record().jobs == {}


def test_submitting_a_stopped_task_again_restarts_it():
    w = World()
    w.submit()
    builder = w.jobs("builder")[0]
    unclear = RunFinished(
        id=f"done:{builder.run}",
        task="s1",
        run=builder.run,
        outcome=Outcome.UNCLEAR,
        summary="Which endpoint?",
    )
    w.finish(builder, unclear)
    w.run()
    assert w.record().task.state == State.NEEDS_DECISION
    w.run(Submission(id="s2", task="s1", repo=REPO, contract=contract()))
    assert w.record().task.state == State.RUNNING and len(w.jobs("builder")) == 2


def test_a_task_id_belongs_to_one_repository():
    w = World()
    w.submit()
    w.run(Submission(id="s9", task="s1", repo="acme/other", contract=contract()))
    assert len(w.jobs("builder")) == 1


def test_each_repository_s_policy_decides_its_risk_tiers():
    w = World()
    w.submit(risk="high")
    assert w.record().task.state == State.NEEDS_DECISION
    w.orchestrator.policy = lambda repo: Policy(unattended_risks=("low", "standard", "high"))
    w.submit(sid="s2", risk="high")
    assert w.record("s2").task.state == State.RUNNING


def test_a_quiet_run_saves_and_starts_nothing():
    w = World()
    w.submit()
    before = (list(w.runner.launched), w.record().revision)
    w.run()
    assert (w.runner.launched, w.record().revision) == before


def test_a_stale_save_is_refused():
    store = FakeStore()
    record = TaskRecord(task=Task(id="t"), repo=REPO, revision=1)
    store.save(record, None)
    try:
        store.save(record.model_copy(update={"revision": 2}), 0)
    except Conflict:
        return
    raise AssertionError("expected a conflict")


def test_timed_out_runs_are_cancelled_on_the_runner():
    w = World(attempt_timeout_min=30)
    w.submit()
    first = w.jobs("builder")[0]
    w.now += timedelta(minutes=31)
    w.run()
    assert w.runner.cancelled == [first.id]
    assert len(w.jobs("builder")) == 2


def test_each_run_publishes_the_status_and_logs_what_changed():
    w = World()
    w.submit()
    status = read_status(w.feed)
    assert status is not None
    [shown] = status.tasks
    assert (shown.task.id, shown.repo, shown.task.state) == ("s1", REPO, State.RUNNING)
    assert [j.kind for j in shown.jobs] == ["builder"]
    log = read_log(w.feed)
    assert [(e.event.kind, e.before, e.after) for e in log] == [
        ("contract_approved", State.DRAFT, State.READY),
        ("start", State.READY, State.RUNNING),
    ]
    assert log[-1].repo == REPO and [c.kind for c in log[-1].commands] == ["launch_run"]
    assert log[-1].run is not None and log[-1].run.role == "builder" and log[0].run is None
    w.run()
    assert len(w.feed.keys("events/")) == 1  # nothing changed, nothing logged


def test_stop_holds_new_agent_runs_until_resumed():
    w = World()
    write_control(w.feed, Control(stopped=True, by="maintainer", reason="reviewing costs"))
    w.submit()
    assert not w.jobs("builder") and w.record().task.state == State.READY
    status = read_status(w.feed)
    assert status is not None and status.control.stopped
    assert b"**Stopped** by maintainer: reviewing costs." in (w.feed.read("report.md") or b"")

    write_control(w.feed, Control())
    w.run()
    assert len(w.jobs("builder")) == 1 and w.record().task.state == State.RUNNING


def test_stop_lets_a_finished_build_publish_and_get_its_checks():
    w = World()
    w.submit()
    write_control(w.feed, Control(stopped=True))
    w.build("c1")
    assert w.jobs("publish") and w.jobs("evidence")


def test_an_unreadable_stop_switch_starts_nothing():
    w = World()
    w.feed.write("control.json", b"{broken")
    try:
        w.submit()
    except ValueError:
        assert not w.runner.launched
        return
    raise AssertionError("expected the run to fail")


def test_after_a_failed_merge_check_the_repaired_commit_gets_its_own_check():
    w = World()
    w.to_approval()
    pr = w.gh.pull_for("factory/s1")
    assert pr is not None
    w.gh.review(pr.number, "APPROVED", "c1")
    w.run()
    failing = MergeCheck(sha="c1", base="m1", failing=("merge conflict",))
    w.finish(w.jobs("merge-check")[0], merge_check=failing)
    w.run()
    w.build("c2")
    w.evidence("c2")
    w.review()
    w.gh.review(pr.number, "APPROVED", "c2")
    w.run()  # main hasn't moved, but this is a different commit
    assert [(j.sha, j.base) for j in w.jobs("merge-check")] == [("c1", "m1"), ("c2", "m1")]


def test_a_task_submitted_again_after_its_pr_closed_opens_a_new_one():
    w = World()
    w.to_approval()
    closed = w.gh.pull_for("factory/s1")
    assert closed is not None
    w.gh.close_pull(closed.number)
    w.run()
    assert w.record().task.state == State.CANCELLED
    w.run(Submission(id="s1-again", task="s1", repo=REPO, contract=contract()))
    w.build("c2")
    pr = w.gh.pull_for("factory/s1")
    assert pr is not None and pr.state == "open" and pr.number != closed.number
    assert w.record().pr == pr.number


def test_a_repository_that_fails_holds_up_only_its_own_submission():
    class Gone(FakeGitHub):
        def branch_sha(self, branch: str) -> str | None:
            raise GitHubError("GET repos/acme/gone/installation: HTTP 404", 404)

    w, gone = World(), Gone()
    w.orchestrator.host = lambda repo: gone if repo == "acme/gone" else w.gh
    bad = Submission(id="s2", repo="acme/gone", contract=contract())
    w.run(bad, Submission(id="s1", repo=REPO, contract=contract()))
    assert [j.task for j in w.jobs("builder")] == ["s1"] and w.record().revision == 1
    assert w.orchestrator.unaccepted == ["s2"] and "s2" not in w.store.records


def test_a_command_that_fails_is_tried_again_next_run_without_repeating_the_rest():
    w = World()
    w.submit()
    create, failures = w.gh.create_pull, []

    def flaky(head: str, title: str, body: str) -> int:
        if not failures:
            failures.append(head)
            raise GitHubError("POST pulls: HTTP 502", 502)
        return create(head, title, body)

    w.gh.create_pull = flaky  # type: ignore[method-assign]
    w.build()
    assert w.gh.pull_for("factory/s1") is None and w.record().retry
    assert w.record().task.state == State.CHECKING  # the rest of the run was kept
    w.run()
    pr = w.gh.pull_for("factory/s1")
    assert pr is not None and w.record().pr == pr.number and not w.record().retry
    assert len(w.jobs("builder")) == 1 and len(w.jobs("evidence")) == 1


def test_a_submission_whose_task_wasn_t_saved_is_delivered_again():
    w = World()
    save, failures = w.store.save, []

    def flaky(record: TaskRecord, expected: int | None) -> None:
        if not failures:
            failures.append(record.task.id)
            raise RuntimeError("DynamoDB: throughput exceeded")
        save(record, expected)

    w.store.save = flaky  # type: ignore[method-assign]
    submission = Submission(id="s1", repo=REPO, contract=contract())
    w.run(submission)
    assert w.orchestrator.unaccepted == ["s1"] and "s1" not in w.store.records
    w.run(submission)
    assert w.orchestrator.unaccepted == [] and w.record().task.state == State.RUNNING
    assert len(w.jobs("builder")) == 2  # the first one's result is never read


def test_the_status_and_report_count_parked_submissions():
    w = World()
    w.orchestrator.parked = lambda: 2
    w.run()
    status = read_status(w.feed)
    assert status is not None and status.parked == 2
    assert "Parked submissions: 2." in (w.feed.read("report.md") or b"").decode()

    def unreadable() -> int:
        raise RuntimeError("SQS: access denied")

    w.orchestrator.parked = unreadable
    w.run()  # the rest of the run goes on
    status = read_status(w.feed)
    assert status is not None and status.parked == 0


@pytest.mark.parametrize("bad", ["a..b", ".x", "x.", "x.lock", "tâche", "x" * 65, "a/b"])
def test_task_ids_must_make_branch_and_job_names(bad):
    with pytest.raises(ValidationError):
        Submission(id=bad, repo=REPO, contract=contract())


def test_a_submission_names_a_repository_by_owner_and_name():
    with pytest.raises(ValidationError):
        Submission(id="s1", repo="app", contract=contract())
