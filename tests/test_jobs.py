"""Factory jobs with real git: a bare repository stands in for GitHub's copy, and each job
gets its own clone, as each runs on its own machine."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from helpers import FakeHarness, implement, sample_repo

from factory import git
from factory.contract import parse_issue
from factory.jobs import Job, JobResult, publish, work
from factory.model import ChecksFinished, GatesFinished, Outcome, RunFinished, State, Task

REPO = "acme/sample"
NOW = datetime(2027, 1, 4, 22, 0, tzinfo=UTC)


def setup(tmp_path: Path) -> tuple[Path, Task]:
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
    return origin, task


def clone(tmp_path: Path, origin: Path, name: str) -> Path:
    into = tmp_path / name
    git.git(tmp_path, "clone", "--quiet", str(origin), str(into))
    return into


def job(kind: str, sha: str, **fields) -> Job:
    base = {"id": f"1-{kind}", "kind": kind, "task": "1", "repo": REPO, "sha": sha}
    return Job.model_validate({**base, "launched_at": NOW, **fields})


def builder(task: Task) -> Job:
    return job(
        "builder",
        task.base_sha,
        branch="factory-runs/1-builder-1",
        run="1-builder-1",
        budget_usd=2.0,
        timeout_min=10,
    )


def test_a_build_leaves_a_bundle_that_a_publish_job_pushes(tmp_path):
    origin, task = setup(tmp_path)
    out = tmp_path / "out"
    built = work(
        builder(task), task, clone(tmp_path, origin, "work"), out, FakeHarness([implement])
    )
    [finished] = built.events
    assert isinstance(finished, RunFinished) and finished.outcome == Outcome.SUCCEEDED
    assert built.bundle and (out / "run.bundle").exists()

    pushing = job(
        "publish", finished.head_sha, branch="factory-runs/1-builder-1", run="1-builder-1"
    )
    published = publish(pushing, built, clone(tmp_path, origin, "pub"), out / "run.bundle")
    assert git.rev(origin, "factory-runs/1-builder-1") == finished.head_sha
    assert published.events == built.events


def test_a_refused_push_becomes_a_failed_attempt(tmp_path):
    origin, task = setup(tmp_path)
    out = tmp_path / "out"
    built = work(
        builder(task), task, clone(tmp_path, origin, "work"), out, FakeHarness([implement])
    )
    pub = clone(tmp_path, origin, "pub")
    git.git(pub, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    published = publish(
        job("publish", "x", branch="factory-runs/1-builder-1"), built, pub, out / "run.bundle"
    )
    [finished] = published.events
    assert isinstance(finished, RunFinished)
    assert (finished.outcome, finished.head_sha) == (Outcome.FAILED, "")
    assert finished.summary.startswith("GitHub refused the commits")


def test_evidence_runs_the_gates_and_checks(tmp_path):
    origin, task = setup(tmp_path)
    repo = clone(tmp_path, origin, "work")
    implement(repo)
    head = git.commit_all(repo, "slugify")
    result = work(job("evidence", head), task, repo, tmp_path / "out", evidence_url="https://logs")
    gates, checks = result.events
    assert isinstance(gates, GatesFinished) and isinstance(checks, ChecksFinished)
    assert {g.status for g in gates.results} == {"pass"}
    assert checks.checks.failing == () and checks.checks.url == "https://logs"


def test_a_merge_check_reports_a_conflict(tmp_path):
    origin, task = setup(tmp_path)
    repo = clone(tmp_path, origin, "work")
    (repo / "sample/text.py").write_text("# main moved on\n")
    base = git.commit_all(repo, "main")
    git.git(repo, "checkout", "--quiet", "-b", "feature", task.base_sha)
    (repo / "sample/text.py").write_text("# the feature\n")
    head = git.commit_all(repo, "feature")
    result = work(job("merge-check", head, base=base), task, repo, tmp_path / "out")
    assert result.merge_check is not None
    assert result.merge_check.failing == ("merge conflict in sample/text.py",)


def test_a_merge_check_that_cant_find_the_commit_dies_instead_of_blaming_the_change(tmp_path):
    origin, task = setup(tmp_path)
    repo = clone(tmp_path, origin, "work")
    missing = "0" * 40
    with pytest.raises(RuntimeError):
        work(job("merge-check", missing, base=task.base_sha), task, repo, tmp_path / "out")


def test_a_reviewer_reads_the_diff_and_returns_findings(tmp_path):
    origin, task = setup(tmp_path)
    repo = clone(tmp_path, origin, "work")
    implement(repo)
    head = git.commit_all(repo, "slugify")
    reviewer = job("reviewer", head, run="1-reviewer-2", timeout_min=10)
    harness = FakeHarness([])
    result = work(reviewer, task, repo, tmp_path / "out", harness)
    [finished] = result.events
    assert isinstance(finished, RunFinished) and finished.outcome == Outcome.SUCCEEDED
    assert "+    plain = unicodedata.normalize" in harness.prompts[0][1]
    assert not result.bundle and JobResult.model_validate_json(result.model_dump_json()) == result


def test_diffs_ignore_the_machine_s_git_config(tmp_path):
    repo = sample_repo(tmp_path)
    base = git.rev(repo)
    git.git(repo, "config", "diff.external", "false")  # as a tool such as difftastic sets
    git.git(repo, "config", "color.diff", "always")
    (repo / "sample/text.py").write_text("# changed\n")
    head = git.commit_all(repo, "change")
    [change] = git.changes(repo, base, head)
    assert change.path == "sample/text.py" and "+# changed" in change.patch
