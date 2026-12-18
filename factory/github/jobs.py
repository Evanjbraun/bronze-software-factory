"""What runs inside the factory's Actions job, in two halves.

`work` runs code a model wrote, so its runner holds no write token: only the model credential
(for agent runs) and read access. It leaves a result file, and a git bundle of a builder's
commits. `publish` runs on a fresh runner with the factory's token: it pushes the bundle and
posts the result, which wakes the dispatcher.
"""

from pathlib import Path

from factory import git
from factory.evidence import checks_for, gates_for, merge_check
from factory.github.client import GitHub
from factory.github.store import MergeCheck, Result, read_record, render_result
from factory.harness import Harness
from factory.model import (
    ChecksFinished,
    GatesFinished,
    LaunchRun,
    Outcome,
    Role,
    RunFinished,
    Task,
)
from factory.policy import load_policy
from factory.worker import run_worker
from factory.workflow import load_workflow

AGENT_KINDS = ("builder", "reviewer")
KINDS = (*AGENT_KINDS, "evidence", "merge-check")


def work(
    kind: str,
    task_id: str,
    job_id: str,
    sha: str,
    branch: str,
    budget_usd: float,
    timeout_min: int,
    gh: GitHub,
    bot: str,
    root: Path,
    out: Path,
    run_url: str,
    harness: Harness | None = None,
) -> Result:
    """`root` is a full clone at the default branch, whose `.factory/` settings are trusted."""
    if kind not in KINDS:
        raise ValueError(f"unknown job kind {kind!r}; expected one of {', '.join(KINDS)}")
    task = load_task(gh, bot, task_id)
    workflow = load_workflow(root / ".factory/workflow.yml")
    out.mkdir(parents=True, exist_ok=True)
    timeout_s = timeout_min * 60
    if kind in AGENT_KINDS:
        if harness is None:
            raise ValueError(f"a {kind} job needs a harness")
        role = Role(kind)
        launch = LaunchRun(
            id=f"launch:{job_id}",
            task=task_id,
            run=job_id,
            role=role,
            start_sha=sha,
            branch=branch,
            notes=task.repair_notes if role == Role.BUILDER else (),
            budget_usd=budget_usd,
            timeout_min=timeout_min,
        )
        roles = root / ".factory/roles"
        finished = run_worker(launch, task, root, workflow, harness, roles, out / "logs")
        if role == Role.BUILDER and finished.head_sha and finished.head_sha != sha:
            git.git(root, "bundle", "create", str(out / "run.bundle"), f"{sha}..{branch}")
        result = Result(events=(finished,))
    elif kind == "evidence":
        gates = gates_for(root, task, sha, load_policy(root / ".factory/policy.yml"))
        checks = checks_for(root, task, sha, workflow, timeout_s, out / "logs/checks.log")
        linked = checks.checks.model_copy(update={"url": run_url})
        result = Result(events=(gates, checks.model_copy(update={"checks": linked})))
    else:
        log = out / "logs/merge-check.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        failing = merge_check(root, task, branch, sha, workflow, timeout_s, log)
        result = Result(merge_check=MergeCheck(sha=sha, base=branch, failing=failing))
    (out / "result.json").write_text(result.model_dump_json(), encoding="utf-8")
    return result


def publish(
    kind: str,
    task_id: str,
    job_id: str,
    branch: str,
    gh: GitHub,
    root: Path,
    out: Path,
    run_url: str,
) -> None:
    path = out / "result.json"
    if path.exists():
        result = Result.model_validate_json(path.read_text(encoding="utf-8"))
    elif kind in AGENT_KINDS:
        summary = f"The job ended without a result. Logs: {run_url}"
        lost = RunFinished(
            id=f"done:{job_id}", task=task_id, run=job_id, outcome=Outcome.INFRA, summary=summary
        )
        result = Result(events=(lost,))
    else:
        return  # the dispatcher asks for the evidence again once it's overdue
    bundle = out / "run.bundle"
    if bundle.exists():
        ref = f"refs/heads/{branch}"
        try:
            git.git(root, "fetch", "--quiet", str(bundle), f"{ref}:{ref}")
            git.git(root, "push", "--quiet", "--force", "origin", f"{ref}:{ref}")
        except RuntimeError as e:
            # GitHub refuses, for example, workflow changes the factory's app may not push.
            result = refused(result, f"GitHub refused this attempt's commits: {e}")
    gh.add_comment(int(task_id), render_result(result, describe(kind, job_id, result, run_url)))


def refused(result: Result, reason: str) -> Result:
    """The build failed after all: its commits never reached GitHub."""
    events = tuple(
        e.model_copy(update={"outcome": Outcome.FAILED, "summary": reason, "head_sha": ""})
        if isinstance(e, RunFinished)
        else e
        for e in result.events
    )
    return result.model_copy(update={"events": events})


def load_task(gh: GitHub, bot: str, task_id: str) -> Task:
    for comment in gh.comments(int(task_id)):
        if comment.author == bot and (saved := read_record(comment.body)):
            return saved.task
    raise ValueError(f"issue #{task_id} has no factory record by {bot}")


def describe(kind: str, job_id: str, result: Result, run_url: str) -> str:
    logs = f"[logs]({run_url})"
    if result.merge_check:
        failing = result.merge_check.failing
        verdict = "failed: " + ", ".join(failing) if failing else "passed"
        return f"Merge check {job_id} {verdict}. {logs}"
    parts = []
    for event in result.events:
        if isinstance(event, RunFinished):
            parts.append(f"{event.run}: {event.outcome}, ${event.cost_usd:.2f}")
        elif isinstance(event, ChecksFinished):
            failing = event.checks.failing
            parts.append("checks " + ("failed: " + ", ".join(failing) if failing else "passed"))
        elif isinstance(event, GatesFinished):
            flagged = [g.name for g in event.results if g.status != "pass"]
            parts.append("gates " + ("flagged: " + ", ".join(flagged) if flagged else "passed"))
    return f"{kind} {job_id}: " + "; ".join(parts) + f". {logs}"
