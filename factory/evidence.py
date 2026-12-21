"""Evidence for a commit, shared by every backend: the gates, and the checks run in a fresh
checkout of the exact commit."""

import tempfile
from pathlib import Path

from factory import git, proc
from factory.gates import evaluate
from factory.model import Checks, ChecksFinished, GatesFinished, Task
from factory.policy import Policy
from factory.workflow import Workflow


def gates_for(repo: Path, task: Task, sha: str, policy: Policy) -> GatesFinished:
    allowed = task.contract.allowed_paths if task.contract else ()
    changes = git.changes(repo, task.base_sha, sha)
    results = evaluate(changes, policy, allowed, task.frozen_tests)
    return GatesFinished(id=f"gates:{sha}", task=task.id, sha=sha, results=results)


def checks_for(
    repo: Path, task: Task, sha: str, workflow: Workflow, timeout_s: float, log: Path
) -> ChecksFinished:
    """The repository's checks and the task's acceptance checks, at `sha`."""
    failing = run_checks(repo, sha, commands(task, workflow), workflow.setup, timeout_s, log)
    checks = Checks(failing=failing, url=log.as_uri())
    return ChecksFinished(id=f"checks:{sha}", task=task.id, sha=sha, checks=checks)


def merge_check(
    repo: Path, task: Task, base: str, sha: str, workflow: Workflow, timeout_s: float, log: Path
) -> tuple[str, ...]:
    """The checks on `sha` merged into `base`, as a merge queue runs them. Returns what failed."""
    workdir = Path(tempfile.mkdtemp(prefix=f"factory-merge-{task.id}-")) / "checkout"
    git.add_worktree(repo, workdir, base)
    try:
        try:
            git.git(workdir, *git.IDENTITY, "merge", "--no-edit", "--no-ff", sha)
        except RuntimeError as e:
            conflicted = git.git(workdir, "diff", "--name-only", "--diff-filter=U").split()
            if not conflicted:
                raise  # not the change's fault, such as a missing commit: the job dies
            log.write_text(f"{sha} doesn't merge cleanly into {base}\n{e}\n", encoding="utf-8")
            return ("merge conflict in " + ", ".join(conflicted[:5]),)
        merged = git.rev(workdir)
    finally:
        git.remove_worktree(repo, workdir)
        workdir.parent.rmdir()
    return run_checks(repo, merged, commands(task, workflow), workflow.setup, timeout_s, log)


def commands(task: Task, workflow: Workflow) -> tuple[str, ...]:
    acceptance = tuple(c.check for c in task.contract.acceptance) if task.contract else ()
    return tuple(dict.fromkeys((*workflow.checks, *acceptance)))


def run_checks(
    repo: Path,
    sha: str,
    checks: tuple[str, ...],
    setup: tuple[str, ...],
    timeout_s: float,
    log: Path,
) -> tuple[str, ...]:
    """Run setup, then each check, in a fresh checkout of `sha`. Returns the failing commands."""
    workdir = Path(tempfile.mkdtemp(prefix="factory-checks-")) / "checkout"
    git.add_worktree(repo, workdir, sha)
    failing: list[str] = []
    output: list[str] = []
    try:
        for command in (*setup, *checks):
            done = proc.run(command, workdir, timeout_s)
            output.append(f"$ {command}\n{done.out}{done.err}exit {done.code}\n")
            if done.code != 0 or done.timed_out:
                failing.append(command)
                if command in setup:
                    break  # nothing after a failed setup means anything
    finally:
        git.remove_worktree(repo, workdir)
        workdir.parent.rmdir()
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("\n".join(output), encoding="utf-8")
    return tuple(failing)
