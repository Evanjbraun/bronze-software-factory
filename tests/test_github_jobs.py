"""The two halves of a factory job, with real git: a bare repository stands in for GitHub's,
and each half gets its own clone, as each runs on its own runner."""

from pathlib import Path

from fake_github import BOT, FakeGitHub
from helpers import NOW, FakeHarness, implement, sample_repo

from factory import git
from factory.contract import parse_issue
from factory.github import jobs
from factory.github.store import Saved, read_result, render_record
from factory.model import ChecksFinished, GatesFinished, Outcome, RunFinished, State, Task

RUN_URL = "https://github.com/evan/sandbox/actions/runs/1"


def setup(tmp_path: Path) -> tuple[FakeGitHub, Path, Task]:
    sample = sample_repo(tmp_path)
    origin = tmp_path / "origin.git"
    git.git(tmp_path, "clone", "--quiet", "--bare", str(sample), str(origin))
    task = Task(
        id="1",
        state=State.RUNNING,
        contract=parse_issue((sample / "issues/slugify.md").read_text()),
        base_sha=git.rev(sample),
        frozen_tests=("tests/test_text.py",),
        approved_at=NOW,
    )
    gh = FakeGitHub()
    gh.comment_as(1, render_record(Saved(task=task)), BOT)
    return gh, origin, task


def runner(tmp_path: Path, origin: Path, name: str) -> Path:
    clone = tmp_path / name
    git.git(tmp_path, "clone", "--quiet", str(origin), str(clone))
    return clone


def posted(gh: FakeGitHub):
    [comment] = [c for c in gh.comments(1) if c.author == BOT and "result" in c.body]
    return read_result(comment.body)


def test_a_build_is_pushed_and_reported_from_a_runner_with_the_write_token(tmp_path):
    gh, origin, task = setup(tmp_path)
    branch = "factory-runs/1-builder-1"
    out = tmp_path / "out"
    work = runner(tmp_path, origin, "work")
    result = jobs.work(
        "builder",
        "1",
        "1-builder-1",
        task.base_sha,
        branch,
        2.0,
        10,
        gh,
        BOT,
        work,
        out,
        RUN_URL,
        FakeHarness([implement]),
    )
    [finished] = result.events
    assert isinstance(finished, RunFinished) and finished.outcome == Outcome.SUCCEEDED
    assert (out / "run.bundle").exists()

    jobs.publish(
        "builder", "1", "1-builder-1", branch, gh, runner(tmp_path, origin, "pub"), out, RUN_URL
    )
    assert git.rev(origin, branch) == finished.head_sha
    report = posted(gh)
    assert report is not None and report.events == (finished,)


def test_evidence_runs_the_gates_and_checks_and_links_the_run(tmp_path):
    gh, origin, task = setup(tmp_path)
    work = runner(tmp_path, origin, "work")
    implement(work)
    head = git.commit_all(work, "slugify")
    result = jobs.work(
        "evidence", "1", "1-evidence", head, "", 0, 10, gh, BOT, work, tmp_path / "out", RUN_URL
    )
    gates, checks = result.events
    assert isinstance(gates, GatesFinished) and isinstance(checks, ChecksFinished)
    assert {g.status for g in gates.results} == {"pass"}
    assert checks.checks.failing == () and checks.checks.url == RUN_URL


def test_a_merge_check_reports_a_conflict(tmp_path):
    gh, origin, task = setup(tmp_path)
    work = runner(tmp_path, origin, "work")
    (work / "sample/text.py").write_text("# main's version\n")
    base = git.commit_all(work, "main moves on")
    git.git(work, "checkout", "--quiet", "-b", "feature", task.base_sha)
    (work / "sample/text.py").write_text("# the feature's version\n")
    head = git.commit_all(work, "feature")
    result = jobs.work(
        "merge-check", "1", "1-merge", head, base, 0, 10, gh, BOT, work, tmp_path / "out", RUN_URL
    )
    assert result.merge_check is not None
    assert result.merge_check.failing == ("merge conflict",)


def test_a_job_that_died_reports_an_infrastructure_failure(tmp_path):
    gh, origin, _ = setup(tmp_path)
    empty = tmp_path / "out"
    empty.mkdir()
    pub = runner(tmp_path, origin, "pub")
    jobs.publish("evidence", "1", "1-evidence", "", gh, pub, empty, RUN_URL)
    assert not [c for c in gh.comments(1) if "result" in c.body]  # asked again when overdue

    jobs.publish("builder", "1", "1-builder-1", "b", gh, pub, empty, RUN_URL)
    report = posted(gh)
    assert report is not None
    [lost] = report.events
    assert isinstance(lost, RunFinished) and lost.outcome == Outcome.INFRA
    assert RUN_URL in lost.summary


def test_a_push_github_refuses_becomes_a_failed_attempt(tmp_path):
    gh, origin, task = setup(tmp_path)
    branch = "factory-runs/1-builder-1"
    out = tmp_path / "out"
    work = runner(tmp_path, origin, "work")
    jobs.work(
        "builder",
        "1",
        "1-builder-1",
        task.base_sha,
        branch,
        2.0,
        10,
        gh,
        BOT,
        work,
        out,
        RUN_URL,
        FakeHarness([implement]),
    )
    pub = runner(tmp_path, origin, "pub")
    git.git(pub, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    jobs.publish("builder", "1", "1-builder-1", branch, gh, pub, out, RUN_URL)
    report = posted(gh)
    assert report is not None
    [finished] = report.events
    assert isinstance(finished, RunFinished)
    assert (finished.outcome, finished.head_sha) == (Outcome.FAILED, "")
    assert finished.summary.startswith("GitHub refused this attempt's commits")
