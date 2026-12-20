"""The local backend end to end, with a real git repository and checks, and a fake harness."""

import shutil

from helpers import SAMPLE, FakeHarness, implement, sample_repo

from factory import git
from factory.contract import parse_issue
from factory.limits import Limits
from factory.local import run_local
from factory.model import Role, State


def run(repo, harness, **limits):
    contract = parse_issue((repo / "issues/slugify.md").read_text())
    return run_local(repo, contract, "1", harness, Limits(**limits), say=lambda _: None)


def test_the_sample_task_reaches_review_with_evidence(tmp_path):
    repo = sample_repo(tmp_path)
    harness = FakeHarness([implement])
    task = run(repo, harness)

    assert task.state == State.AWAITING_APPROVAL, task.reason
    assert task.frozen_tests == ("tests/test_text.py",)
    assert task.checks is not None and task.checks.failing == ()
    assert git.rev(repo, "factory/1") == task.head_sha
    assert "unicodedata" in git.git(repo, "show", f"{task.head_sha}:sample/text.py")
    reviewer_prompt = next(p for role, p in harness.prompts if role == Role.REVIEWER)
    assert "+    plain = unicodedata.normalize" in reviewer_prompt
    assert (git.common_dir(repo) / "factory/1/packet.md").exists()
    assert git.git(repo, "worktree", "list").count("\n") == 1  # checkouts cleaned up
    assert {r.prompt_sha for r in task.runs} == {git.rev(repo, "main")}  # the prompts' commit


def test_editing_a_frozen_test_sends_the_work_back(tmp_path):
    def cheat(cwd):
        (cwd / "tests/test_text.py").write_text("")
        return implement(cwd)

    def restore(cwd):
        shutil.copy(SAMPLE / "tests/test_text.py", cwd / "tests/test_text.py")
        return '{"outcome": "succeeded", "summary": "Put the test back."}'

    repo = sample_repo(tmp_path)
    harness = FakeHarness([cheat, restore])
    task = run(repo, harness)
    assert task.state == State.AWAITING_APPROVAL, task.reason
    second_build = [p for role, p in harness.prompts if role == Role.BUILDER][1]
    assert "changes frozen acceptance tests: tests/test_text.py" in second_build


def test_a_repair_that_changes_nothing_is_a_failed_attempt(tmp_path):
    def nothing(cwd):
        return '{"outcome": "succeeded", "summary": "Nothing to do."}'

    repo = sample_repo(tmp_path)
    task = run(repo, FakeHarness([nothing, nothing]))
    assert task.state == State.BLOCKED and "no progress" in task.reason


def test_failing_checks_are_repaired(tmp_path):
    def half_done(cwd):
        (cwd / "sample/text.py").write_text("def slugify(title: str) -> str:\n    return title\n")
        return '{"outcome": "succeeded", "summary": "first try"}'

    repo = sample_repo(tmp_path)
    task = run(repo, FakeHarness([half_done, implement]))
    assert task.state == State.AWAITING_APPROVAL
    assert [r.role for r in task.runs] == [Role.BUILDER, Role.BUILDER, Role.REVIEWER]


def test_changing_factory_config_needs_a_decision(tmp_path):
    def reconfigure(cwd):
        (cwd / ".factory/workflow.yml").write_text("checks: []\n")
        return implement(cwd)

    repo = sample_repo(tmp_path)
    task = run(repo, FakeHarness([reconfigure]))
    assert task.state == State.NEEDS_DECISION and ".factory/workflow.yml" in task.reason
