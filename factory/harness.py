"""Coding-agent harnesses. The first is the unmodified Claude Code CLI in headless mode."""

import json
import os
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from factory import proc
from factory.model import Role

Kind = Literal["ok", "infra", "provider", "timeout", "budget"]


@dataclass(frozen=True)
class HarnessResult:
    kind: Kind
    text: str = ""  # the agent's final message
    cost_usd: float = 0.0  # at API rates, even when a subscription pays
    error: str = ""
    raw: str = ""  # the whole stream: the transcript


class Harness(Protocol):
    def run(
        self,
        role: Role,
        prompt: str,
        cwd: Path,
        budget_usd: float,
        timeout_min: int,
        commands: tuple[str, ...],
    ) -> HarnessResult: ...


# Variables that tie a process to a parent Claude Code session. Workers start fresh.
# Settings, not ties to a parent session. Git for Windows' bash in an unusual place needs
# the last one.
_KEEP = {"CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH"}
_PROVIDER_SIGNS = ("usage limit", "rate limit", "rate_limit", "overloaded", "credit balance")


def auth_mode(env: Mapping[str, str]) -> Literal["subscription", "api"]:
    """FACTORY_MODEL_AUTH, checked against the credentials present, since an API key wins."""
    mode = env.get("FACTORY_MODEL_AUTH", "").strip() or "subscription"
    has_key = bool(env.get("ANTHROPIC_API_KEY", "").strip())
    if mode == "subscription":
        if has_key:
            raise ValueError(
                "FACTORY_MODEL_AUTH is subscription, but ANTHROPIC_API_KEY is set and headless "
                "Claude Code would bill it. Unset the key, or set FACTORY_MODEL_AUTH=api."
            )
        return "subscription"
    if mode == "api":
        if not has_key:
            raise ValueError("FACTORY_MODEL_AUTH is api, but ANTHROPIC_API_KEY isn't set")
        return "api"
    raise ValueError(f"FACTORY_MODEL_AUTH must be subscription or api, got {mode!r}")


def worker_env(env: Mapping[str, str]) -> dict[str, str]:
    return {k: v for k, v in env.items() if not k.startswith("CLAUDE") or k in _KEEP}


@dataclass(frozen=True)
class ClaudeCode:
    model: str = ""
    executable: str = "claude"
    on_line: Callable[[str], None] | None = None  # sees each line of the transcript as it comes

    @classmethod
    def from_env(
        cls,
        model: str = "",
        env: Mapping[str, str] = os.environ,
        on_line: Callable[[str], None] | None = None,
    ) -> "ClaudeCode":
        auth_mode(env)
        found = shutil.which("claude")
        if not found:
            raise ValueError("the claude CLI isn't on PATH; install Claude Code and sign in")
        return cls(model=model, executable=found, on_line=on_line)

    def command(self, role: Role, budget_usd: float, commands: tuple[str, ...]) -> list[str]:
        # --restricted ignores user settings, hooks and plugins and keeps file tools inside the
        # checkout; unlike --bare, it keeps the subscription login.
        args = [
            self.executable,
            "-p",
            "--output-format",
            "stream-json",  # one JSON object per line as the agent works, then the result
            "--verbose",  # print mode needs it for stream-json
            "--no-session-persistence",
            "--restricted",
            "--strict-mcp-config",
            "--max-budget-usd",
            f"{budget_usd:.2f}",
        ]
        if self.model:
            args += ["--model", self.model]
        if role == Role.REVIEWER:
            return [*args, "--tools", "Read,Glob,Grep", "--permission-mode", "dontAsk"]
        args += ["--tools", "Bash,Read,Edit,Write,Glob,Grep", "--permission-mode", "acceptEdits"]
        if commands:
            args += ["--allowedTools", *(f"Bash({c}:*)" for c in commands)]
        return args

    def run(
        self,
        role: Role,
        prompt: str,
        cwd: Path,
        budget_usd: float,
        timeout_min: int,
        commands: tuple[str, ...],
    ) -> HarnessResult:
        done = proc.run(
            self.command(role, budget_usd, commands),
            cwd,
            timeout_s=timeout_min * 60,
            stdin=prompt,
            env=worker_env(os.environ),
            on_line=self.on_line,
        )
        if done.timed_out:
            # Killed before it reported a cost: count its whole budget, the most it could
            # have spent, and keep what it wrote as the transcript.
            error = f"stopped after {timeout_min} minutes"
            return HarnessResult("timeout", cost_usd=budget_usd, error=error, raw=done.out)
        return parse_output(done.out, done.err)


def parse_output(out: str, err: str) -> HarnessResult:
    data = _result(out)
    if data is None:
        return HarnessResult("infra", error=(err or out).strip()[-2000:] or "no output", raw=out)
    text = str(data.get("result") or "")
    cost = float(data.get("total_cost_usd") or 0)
    subtype = str(data.get("subtype", ""))
    if not data.get("is_error") and subtype == "success":
        return HarnessResult("ok", text, cost, raw=out)
    error = text or subtype or "the harness reported an error"
    if "budget" in subtype:
        return HarnessResult("budget", text, cost, error, out)
    status = data.get("api_error_status")
    if status in (429, 529) or any(sign in error.lower() for sign in _PROVIDER_SIGNS):
        return HarnessResult("provider", text, cost, error, out)
    return HarnessResult("infra", text, cost, error, out)


def _result(out: str) -> dict | None:
    """The stream's closing `result` object. In the older single-object format it's the
    only line."""
    for line in reversed(out.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("type", "result") == "result":
            return data
    return None
