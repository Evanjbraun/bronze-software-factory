"""One worker run: a fresh checkout, the role's prompt, the harness, and a RunFinished event.

Workers never write task state; their result goes back through the orchestrator.
"""

import json
import tempfile
from pathlib import Path

from pydantic import ValidationError

from factory import git, proc
from factory.harness import Harness, HarnessResult
from factory.model import Contract, Finding, LaunchRun, Outcome, Role, RunFinished, Task
from factory.workflow import Workflow

_BUILDER_OUTCOMES = {
    o.value: o for o in (Outcome.SUCCEEDED, Outcome.FAILED, Outcome.UNCLEAR, Outcome.NO_ACCESS)
}
_HARNESS_OUTCOMES = {
    "infra": Outcome.INFRA,
    "provider": Outcome.PROVIDER,
    "timeout": Outcome.TIMED_OUT,
    "budget": Outcome.FAILED,
}
SETUP_TIMEOUT_S = 15 * 60


def run_worker(
    launch: LaunchRun,
    task: Task,
    repo: Path,
    workflow: Workflow,
    harness: Harness,
    roles: Path,
    logs: Path,
) -> RunFinished:
    """`roles` holds the role prompts; `logs` receives the prompt and the transcript."""
    logs.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix=f"factory-{launch.run}-")) / "checkout"
    builder = launch.role == Role.BUILDER
    git.add_worktree(repo, workdir, launch.start_sha, launch.branch if builder else "")
    try:
        for command in workflow.setup:
            done = proc.run(command, workdir, SETUP_TIMEOUT_S)
            if done.code != 0 or done.timed_out:
                summary = f"setup command failed: {command}\n{(done.err or done.out)[-1500:]}"
                return _finished(launch, Outcome.INFRA, summary=summary)
        prompt = build_prompt(launch, task, repo, workflow, roles)
        version = git.last_change(repo, roles / f"{launch.role}.md")
        (logs / "prompt.md").write_text(prompt, encoding="utf-8")
        commands = workflow.builder_commands if builder else ()
        result = harness.run(
            launch.role, prompt, workdir, launch.budget_usd, launch.timeout_min, commands
        )
        (logs / "transcript.jsonl").write_text(result.raw or result.error, encoding="utf-8")
        head = (
            git.commit_all(workdir, f"factory: task {task.id}, run {launch.run}") if builder else ""
        )
        return to_event(launch, result, head, version)
    finally:
        git.remove_worktree(repo, workdir)
        workdir.parent.rmdir()


def build_prompt(launch: LaunchRun, task: Task, repo: Path, workflow: Workflow, roles: Path) -> str:
    if task.contract is None:
        raise ValueError(f"task {task.id} has no contract")
    parts = [
        (roles / f"{launch.role}.md").read_text(encoding="utf-8"),
        render_contract(task.contract),
    ]
    if launch.role == Role.BUILDER:
        if workflow.builder_commands:
            allowed = "\n".join(f"- `{c}`" for c in workflow.builder_commands)
            parts.append(f"## Commands you may run\n\n{allowed}")
        if launch.notes:
            parts.append("## What failed last time\n\n" + "\n".join(f"- {n}" for n in launch.notes))
    else:
        diff = git.diff(repo, task.base_sha, launch.start_sha)
        parts += [_evidence(task), f"## The change\n\n```diff\n{diff}\n```"]
    return "\n\n".join(parts) + "\n"


def render_contract(contract: Contract) -> str:
    out = ["## Task contract", "", f"Objective: {contract.objective}", "", "Acceptance criteria:"]
    out += [f"- {c.text} (proved by `{c.check}`)" for c in contract.acceptance]
    for title, text in (("Context", contract.context), ("Exclusions", contract.exclusions)):
        if text:
            out += ["", f"{title}:", text]
    if contract.access:
        out += ["", "Access:", *(f"- {line}" for line in contract.access)]
    return "\n".join(out)


def last_json(text: str, key: str) -> dict | None:
    """The last JSON object in the text that has `key`, as agents end their reply with one."""
    decoder = json.JSONDecoder()
    for start in range(len(text) - 1, -1, -1):
        if text[start] != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and key in value:
            return value
    return None


def _evidence(task: Task) -> str:
    lines = ["## Evidence"]
    if task.checks:
        failing = ", ".join(task.checks.failing) or "none"
        lines.append(f"- Checks failing: {failing}")
    lines += [f"- Gate {g.name}: {g.status} {g.message}".rstrip() for g in task.gates or ()]
    return "\n".join(lines)


def to_event(
    launch: LaunchRun, result: HarnessResult, head: str, prompt_sha: str = ""
) -> RunFinished:
    event = _to_event(launch, result, head)
    return event.model_copy(update={"prompt_sha": prompt_sha})


def _to_event(launch: LaunchRun, result: HarnessResult, head: str) -> RunFinished:
    if result.kind != "ok":
        return _finished(
            launch, _HARNESS_OUTCOMES[result.kind], result.cost_usd, result.error, head
        )
    if launch.role == Role.BUILDER:
        data = last_json(result.text, "outcome")
        outcome = _BUILDER_OUTCOMES.get(str(data.get("outcome"))) if data else None
        if data is None or outcome is None:
            summary = "the builder ended without a valid result line"
            return _finished(launch, Outcome.FAILED, result.cost_usd, summary, head)
        return _finished(launch, outcome, result.cost_usd, str(data.get("summary", "")), head)
    data = last_json(result.text, "findings")
    try:
        findings = tuple(_finding(f) for f in data["findings"]) if data else None
    except (ValidationError, TypeError):
        findings = None
    if findings is None:
        summary = "the reviewer ended without a valid findings line"
        return _finished(launch, Outcome.FAILED, result.cost_usd, summary)
    return _finished(launch, Outcome.SUCCEEDED, result.cost_usd, findings=findings)


def _finding(raw: object) -> Finding:
    """A finding, ignoring keys a reviewer added beyond the format."""
    if isinstance(raw, dict):
        raw = {k: v for k, v in raw.items() if k in Finding.model_fields}
    return Finding.model_validate(raw)


def _finished(
    launch: LaunchRun,
    outcome: Outcome,
    cost: float = 0.0,
    summary: str = "",
    head: str = "",
    findings: tuple[Finding, ...] = (),
) -> RunFinished:
    return RunFinished(
        id=f"done:{launch.run}",
        task=launch.task,
        run=launch.run,
        outcome=outcome,
        cost_usd=cost,
        summary=summary,
        head_sha=head,
        findings=findings,
    )
