import json
import os
import signal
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
    assert args[args.index("--output-format") + 1] == "stream-json" and "--verbose" in args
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


def test_the_result_is_the_stream_s_last_result_line():
    stream = "\n".join(
        [
            json.dumps({"type": "system", "subtype": "init"}),
            json.dumps({"type": "assistant", "message": {"content": []}}),
            output(type="result", total_cost_usd=1.25),
            "",
        ]
    )
    result = parse_output(stream, "")
    assert (result.kind, result.cost_usd, result.raw) == ("ok", 1.25, stream)
    cut_off = stream.rsplit("\n", 2)[0]  # killed before the result
    assert parse_output(cut_off, "killed").kind == "infra"


def test_lines_are_seen_as_the_process_writes_them(tmp_path: Path):
    script = "import sys\nfor line in sys.stdin: print(line.strip().upper(), flush=True)"
    seen: list[str] = []
    done = proc.run([sys.executable, "-c", script], tmp_path, 30, "a\nb\n", on_line=seen.append)
    assert seen == ["A", "B"] and done.out.split() == ["A", "B"] and done.code == 0


def test_a_streamed_timeout_kills_the_whole_process_tree(tmp_path: Path):
    sleep = "import time; time.sleep(60)"
    child = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {sleep!r}]); {sleep}"
    started = time.monotonic()
    done = proc.run([sys.executable, "-c", child], tmp_path, timeout_s=2, on_line=print)
    assert done.timed_out and time.monotonic() - started < 20


def test_the_deadline_holds_when_the_process_never_reads_its_input(tmp_path: Path):
    started = time.monotonic()
    sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
    done = proc.run(sleeper, tmp_path, timeout_s=2, stdin="x" * 1_000_000)
    assert done.timed_out and time.monotonic() - started < 15


def test_output_a_leftover_process_holds_open_doesnt_hold_the_run(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(proc, "DRAIN_S", 1)
    leftover = "import time; time.sleep(30)"
    parent = (
        "import subprocess, sys\n"
        f"child = subprocess.Popen([sys.executable, '-c', {leftover!r}], stdout=sys.stdout)\n"
        "print(child.pid, flush=True)"
    )
    started = time.monotonic()
    done = proc.run([sys.executable, "-c", parent], tmp_path, timeout_s=20)
    try:
        assert done.code == 0 and not done.timed_out and time.monotonic() - started < 10
    finally:
        os.kill(int(done.out.split()[0]), signal.SIGTERM)


def test_a_timeout_kills_the_whole_process_tree(tmp_path: Path):
    sleep = "import time; time.sleep(60)"
    child = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {sleep!r}]); {sleep}"
    started = time.monotonic()
    done = proc.run([sys.executable, "-c", child], tmp_path, timeout_s=2)
    assert done.timed_out and time.monotonic() - started < 20
