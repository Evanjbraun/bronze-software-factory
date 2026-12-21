"""Factory jobs: the work the orchestrator starts on its compute.

Every job gets a full clone of the repository at its default branch, whose `.factory/`
settings are trusted, and the task. Work jobs (builder, reviewer, evidence, merge-check) may
run code a model wrote, so they never hold a write token. A builder's commits leave as a git
bundle; a publish job, which runs no model-written code and holds the write token, pushes them.
"""

from datetime import datetime
from pathlib import Path
from typing import Literal

from factory import git
from factory.evidence import checks_for, gates_for, merge_check
from factory.harness import Harness
from factory.model import AnyEvent, LaunchRun, Outcome, Record, Role, RunFinished, Task
from factory.policy import load_policy
from factory.worker import run_worker
from factory.workflow import load_workflow

Kind = Literal["builder", "reviewer", "evidence", "merge-check", "publish"]
AGENT_KINDS = ("builder", "reviewer")


class Job(Record):
    id: str
    kind: Kind
    task: str
    repo: str  # owner/name
    sha: str  # the commit to start from, check or publish
    branch: str = ""  # the builder's branch
    base: str = ""  # a merge check's default-branch commit
    run: str = ""  # the orchestrator's run this job reports for
    budget_usd: float = 0.0
    timeout_min: int = 90
    launched_at: datetime
    ref: str = ""  # the runner's handle for it, such as an ECS task's ARN


class MergeCheck(Record):
    sha: str
    base: str
    failing: tuple[str, ...]


class JobResult(Record):
    job: str
    events: tuple[AnyEvent, ...] = ()
    merge_check: MergeCheck | None = None
    bundle: bool = False  # the builder's commits wait in run.bundle for a publish job
    died: str = ""  # why a job ended without a result


def work(
    job: Job,
    task: Task,
    repo: Path,
    out: Path,
    harness: Harness | None = None,
    evidence_url: str = "",
) -> JobResult:
    """Run a work job in `repo`, writing logs and any bundle to `out`."""
    out.mkdir(parents=True, exist_ok=True)
    workflow = load_workflow(repo / ".factory/workflow.yml")
    timeout_s = job.timeout_min * 60
    if job.kind in AGENT_KINDS:
        if harness is None:
            raise ValueError(f"a {job.kind} job needs a harness")
        role = Role(job.kind)
        launch = LaunchRun(
            id=f"launch:{job.run}",
            task=job.task,
            run=job.run,
            role=role,
            start_sha=job.sha,
            branch=job.branch,
            notes=task.repair_notes if role == Role.BUILDER else (),
            budget_usd=job.budget_usd,
            timeout_min=job.timeout_min,
        )
        roles = repo / ".factory/roles"
        finished = run_worker(launch, task, repo, workflow, harness, roles, out / "logs")
        if role == Role.BUILDER and finished.head_sha and finished.head_sha != job.sha:
            git.git(repo, "bundle", "create", str(out / "run.bundle"), f"{job.sha}..{job.branch}")
            return JobResult(job=job.id, events=(finished,), bundle=True)
        return JobResult(job=job.id, events=(finished,))
    if job.kind == "evidence":
        gates = gates_for(repo, task, job.sha, load_policy(repo / ".factory/policy.yml"))
        checks = checks_for(repo, task, job.sha, workflow, timeout_s, out / "logs/checks.log")
        if evidence_url:
            linked = checks.checks.model_copy(update={"url": evidence_url})
            checks = checks.model_copy(update={"checks": linked})
        return JobResult(job=job.id, events=(gates, checks))
    if job.kind == "merge-check":
        log = out / "logs/merge-check.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        failing = merge_check(repo, task, job.base, job.sha, workflow, timeout_s, log)
        check = MergeCheck(sha=job.sha, base=job.base, failing=failing)
        return JobResult(job=job.id, merge_check=check)
    raise ValueError(f"{job.kind} isn't a work job")


def publish(job: Job, built: JobResult, repo: Path, bundle: Path) -> JobResult:
    """Push a builder's commits from its bundle. Its RunFinished becomes this job's event."""
    ref = f"refs/heads/{job.branch}"
    try:
        git.git(repo, "fetch", "--quiet", str(bundle), f"{ref}:{ref}")
    except RuntimeError as e:
        return JobResult(
            job=job.id, events=refused(built, f"the builder's commits are unreadable: {e}")
        )
    try:
        git.git(repo, "push", "--quiet", "--force", "origin", f"{ref}:{ref}")
    except RuntimeError as e:
        # GitHub refuses, for example, workflow changes the factory's app may not push.
        return JobResult(job=job.id, events=refused(built, f"GitHub refused the commits: {e}"))
    return JobResult(job=job.id, events=built.events)


def refused(result: JobResult, reason: str) -> tuple[AnyEvent, ...]:
    """The build failed after all: its commits never reached the code host."""
    return tuple(
        e.model_copy(update={"outcome": Outcome.FAILED, "summary": reason, "head_sha": ""})
        if isinstance(e, RunFinished)
        else e
        for e in result.events
    )


def lost(job: Job, reason: str) -> RunFinished:
    """The RunFinished for an agent run whose job ended without a result."""
    return RunFinished(
        id=f"done:{job.run}", task=job.task, run=job.run, outcome=Outcome.INFRA, summary=reason
    )
