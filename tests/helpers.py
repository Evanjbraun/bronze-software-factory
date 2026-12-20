import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory import git
from factory.dispatch import dispatch
from factory.harness import HarnessResult
from factory.limits import Limits
from factory.model import (
    Checks,
    ChecksFinished,
    Command,
    Contract,
    ContractApproved,
    Criterion,
    Event,
    Finding,
    GateResult,
    GatesFinished,
    LaunchRun,
    Outcome,
    Role,
    RunFinished,
    Task,
)
from factory.transition import Context

NOW = datetime(2027, 1, 4, 22, 0, tzinfo=UTC)


@dataclass
class MemoryStorage:
    """The feed in memory."""

    files: dict[str, bytes] = field(default_factory=dict)

    def read(self, key: str) -> bytes | None:
        return self.files.get(key)

    def write(self, key: str, data: bytes) -> None:
        self.files[key] = data

    def keys(self, prefix: str) -> list[str]:
        return sorted(k for k in self.files if k.startswith(prefix))

    def delete(self, key: str) -> None:
        self.files.pop(key, None)


def contract(**changes: Any) -> Contract:
    fields: dict[str, Any] = {
        "objective": "Add a health endpoint",
        "acceptance": (
            Criterion(text="GET /health returns 200", check="pytest tests/test_health.py"),
        ),
    }
    return Contract(**(fields | changes))


def ctx(now: datetime = NOW, merged: tuple[str, ...] = (), **limits: Any) -> Context:
    return Context(now=now, limits=Limits(**limits), merged=frozenset(merged))


def approve(task: str = "1", event_id: str = "", **changes: Any) -> ContractApproved:
    return ContractApproved(
        id=event_id or f"approve:{task}", task=task, contract=contract(**changes), base_sha="base"
    )


def finished(
    launch: LaunchRun,
    outcome: Outcome = Outcome.SUCCEEDED,
    head_sha: str = "",
    cost: float = 1.0,
    findings: tuple[Finding, ...] = (),
    summary: str = "",
) -> RunFinished:
    return RunFinished(
        id=f"done:{launch.run}",
        task=launch.task,
        run=launch.run,
        outcome=outcome,
        cost_usd=cost,
        head_sha=head_sha,
        findings=findings,
        summary=summary,
    )


def gates(task: str, sha: str, *results: GateResult) -> GatesFinished:
    results = results or (GateResult(name="protected_paths", status="pass"),)
    return GatesFinished(id=f"gates:{task}:{sha}", task=task, sha=sha, results=results)


def checks(task: str, sha: str, *failing: str) -> ChecksFinished:
    return ChecksFinished(
        id=f"checks:{task}:{sha}", task=task, sha=sha, checks=Checks(failing=failing, url="ci")
    )


def step(
    tasks: dict[str, Task],
    *events: Event,
    now: datetime = NOW,
    merged: tuple[str, ...] = (),
    **limits: Any,
) -> tuple[dict[str, Task], list[Command]]:
    return dispatch(tasks, events, ctx(now, merged, **limits))


def only[C: Command](commands: list[Command], kind: type[C]) -> C:
    found = [c for c in commands if isinstance(c, kind)]
    assert len(found) == 1, f"expected one {kind.__name__}, got {commands}"
    return found[0]


def launches(commands: list[Command]) -> list[LaunchRun]:
    return [c for c in commands if isinstance(c, LaunchRun)]


def built(tasks: dict[str, Task], task: str = "1", sha: str = "c1", **limits: Any):
    """Approve a task and finish its first build. Returns the tasks after checking starts."""
    tasks, commands = step(tasks, approve(task), **limits)
    return step(tasks, finished(only(commands, LaunchRun), head_sha=sha), **limits)


def reviewing(tasks: dict[str, Task], task: str = "1", sha: str = "c1", **limits: Any):
    """Bring a task to its first review. Returns the tasks and the reviewer's launch."""
    tasks, _ = built(tasks, task, sha, **limits)
    tasks, commands = step(tasks, gates(task, sha), checks(task, sha), **limits)
    return tasks, only(commands, LaunchRun)


SAMPLE = Path(__file__).parent.parent / "apps" / "sample"
SLUGIFY = """import re
import unicodedata


def slugify(title: str) -> str:
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    return "-".join(re.findall(r"[a-z0-9]+", plain.lower()))
"""


def sample_repo(root: Path) -> Path:
    """A git repository copied from apps/sample, with one commit."""
    repo = root / "repo"
    shutil.copytree(SAMPLE, repo)
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "sample"]):
        git.git(repo, *git.IDENTITY, *args)
    return repo


@dataclass
class FakeHarness:
    """Stands in for Claude Code: each builder call edits the checkout and returns its text."""

    builds: list[Callable[[Path], str]]
    findings: str = '{"findings": []}'
    prompts: list[tuple[Role, str]] = field(default_factory=list)
    on_line: Callable[[str], None] | None = None  # gets a short transcript, as Claude Code's

    def run(self, role, prompt, cwd, budget_usd, timeout_min, commands) -> HarnessResult:
        self.prompts.append((role, prompt))
        if self.on_line:
            self.on_line('{"type": "system", "subtype": "init"}')
            self.on_line('{"type": "result", "subtype": "success"}')
        if role == Role.REVIEWER:
            return HarnessResult("ok", self.findings, cost_usd=0.25)
        return HarnessResult("ok", self.builds.pop(0)(cwd), cost_usd=1.0)


def implement(cwd: Path) -> str:
    (cwd / "sample/text.py").write_text(SLUGIFY)
    return 'Done.\n{"outcome": "succeeded", "summary": "Implemented slugify with NFKD."}'
