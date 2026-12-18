import json
import sys
import time
from pathlib import Path

import pytest

from factory import proc
from factory.harness import ClaudeCode, auth_mode, parse_output, worker_env
from factory.model import Role


def test_the_builder_can_edit_and_run_only_the_listed_commands():
    args = ClaudeCode(executable="claude").command(Role.BUILDER, 2.5, ("uv run pytest",))
    assert args[:2] == ["claude", "-p"]
    for flag in ("--restricted", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in args
    assert args[args.index("--max-budget-usd") + 1] == "2.50"
    assert args[args.index("--permission-mode") + 1] == "acceptEdits"
    assert args[-2:] == ["--allowedTools", "Bash(uv run pytest:*)"]


def test_the_reviewer_can_only_read():
    args = ClaudeCode(executable="claude", model="sonnet").command(Role.REVIEWER, 1, ())
    assert args[args.index("--tools") + 1] == "Read,Glob,Grep"
    assert args[args.index("--permission-mode") + 1] == "dontAsk"
    assert args[args.index("--model") + 1] == "sonnet"
    assert "--allowedTools" not in args


def test_workers_start_detached_from_the_parent_session():
    env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s", "CLAUDE_CODE_OAUTH_TOKEN": "t"}
    assert worker_env({**env, "PATH": "p"}) == {"CLAUDE_CODE_OAUTH_TOKEN": "t", "PATH": "p"}


@pytest.mark.parametrize(
    "env, message",
    [
        ({"ANTHROPIC_API_KEY": "k"}, "would bill it"),
        ({"FACTORY_MODEL_AUTH": "api"}, "isn't set"),
        ({"FACTORY_MODEL_AUTH": "both"}, "subscription or api"),
    ],
)
def test_the_auth_mode_must_match_the_credentials(env, message):
    with pytest.raises(ValueError, match=message):
        auth_mode(env)


def test_subscription_is_the_default_and_api_needs_a_key():
    assert auth_mode({}) == "subscription"
    assert auth_mode({"FACTORY_MODEL_AUTH": "api", "ANTHROPIC_API_KEY": "k"}) == "api"


def output(**fields) -> str:
    return json.dumps({"is_error": False, "subtype": "success", "result": "done"} | fields)


@pytest.mark.parametrize(
    "out, kind",
    [
        (output(total_cost_usd=0.4), "ok"),
        (output(is_error=True, subtype="error_max_budget_usd"), "budget"),
        (output(is_error=True, subtype="error_during_execution", api_error_status=529), "provider"),
        (output(is_error=True, result="You've hit your usage limit"), "provider"),
        (output(is_error=True, subtype="error_during_execution"), "infra"),
        ("Error: not logged in", "infra"),
    ],
)
def test_classifies_what_the_harness_reports(out, kind):
    result = parse_output(out, "")
    assert result.kind == kind
    if kind == "ok":
        assert (result.text, result.cost_usd) == ("done", 0.4)


def test_a_timeout_kills_the_whole_process_tree(tmp_path: Path):
    sleep = "import time; time.sleep(60)"
    child = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {sleep!r}]); {sleep}"
    started = time.monotonic()
    done = proc.run([sys.executable, "-c", child], tmp_path, timeout_s=2)
    assert done.timed_out and time.monotonic() - started < 20
