"""The sample task with the real Claude Code. Spends plan usage or API credit, so it's opt-in:

FACTORY_LIVE=1 uv run pytest tests/test_live.py
"""

import os

import pytest
from helpers import sample_repo

from factory import git
from factory.contract import parse_issue
from factory.harness import ClaudeCode
from factory.limits import Limits
from factory.local import run_local
from factory.model import Role, State

pytestmark = pytest.mark.skipif(
    os.environ.get("FACTORY_LIVE") != "1", reason="set FACTORY_LIVE=1 to use the real Claude Code"
)


def test_claude_code_takes_the_sample_task_to_review(tmp_path):
    repo = sample_repo(tmp_path)
    contract = parse_issue((repo / "issues/slugify.md").read_text())
    limits = Limits(max_attempt_usd=3, attempt_timeout_min=15)
    task = run_local(repo, contract, "1", ClaudeCode.from_env(), limits)

    assert task.state == State.AWAITING_APPROVAL, task.reason
    assert task.checks is not None and task.checks.failing == ()
    assert [r.role for r in task.runs][-1] == Role.REVIEWER
    changed = git.git(repo, "diff", "--name-only", task.base_sha, task.head_sha).split()
    assert changed == ["sample/text.py"]
