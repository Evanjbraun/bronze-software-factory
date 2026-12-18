"""The local backend: one task on this machine, run until it needs the maintainer.

It drives the same `dispatch` as every backend. Runs are synchronous, the repository's
branches stand in for the PR, and the checks run in a fresh checkout of the exact commit.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from factory import git
from factory.contract import acceptance_test_files
from factory.dispatch import dispatch
from factory.evidence import checks_for, gates_for
from factory.harness import Harness
from factory.limits import Limits
from factory.model import (
    CancelRun,
    ChecksFinished,
    Command,
    Contract,
    ContractApproved,
    EnqueueMerge,
    Event,
    GatesFinished,
    LaunchRun,
    MarkReady,
    Publish,
    Report,
    RunGates,
    Task,
)
from factory.policy import load_policy
from factory.transition import Context
from factory.worker import run_worker
from factory.workflow import load_workflow


def run_local(
    repo: Path,
    contract: Contract,
    task_id: str,
    harness: Harness,
    limits: Limits,
    say: Callable[[str], None] = print,
) -> Task:
    repo = repo.resolve()
    local = LocalBackend(repo, harness, limits, say)
    base = git.rev(repo)
    frozen = tuple(
        p for p in acceptance_test_files(contract, local.policy) if git.exists_at(repo, base, p)
    )
    events: list[Event] = [
        ContractApproved(
            id=f"approve:{task_id}:{base}",
            task=task_id,
            contract=contract,
            base_sha=base,
            frozen_tests=frozen,
        )
    ]
    tasks: dict[str, Task] = {}
    while events:
        tasks, commands = dispatch(tasks, events, local.context())
        events = [e for c in commands for e in local.execute(c, tasks[c.task])]
    return tasks[task_id]


class LocalBackend:
    def __init__(self, repo: Path, harness: Harness, limits: Limits, say: Callable[[str], None]):
        self.repo, self.harness, self.limits, self.say = repo, harness, limits, say
        self.policy = load_policy(repo / ".factory/policy.yml")
        self.workflow = load_workflow(repo / ".factory/workflow.yml")
        self.logs = git.common_dir(repo) / "factory"

    def context(self) -> Context:
        risks = frozenset(self.policy.unattended_risks)
        return Context(now=datetime.now(UTC), limits=self.limits, unattended_risks=risks)

    def execute(self, command: Command, task: Task) -> list[Event]:
        match command:
            case LaunchRun():
                self.say(f"{command.run}: {command.role} started")
                finished = run_worker(
                    command,
                    task,
                    self.repo,
                    self.workflow,
                    self.harness,
                    roles=self.repo / ".factory/roles",
                    logs=self.logs / command.run,
                )
                self.say(f"{command.run}: {finished.outcome}, ${finished.cost_usd:.2f}")
                return [finished]
            case Publish():
                git.set_branch(self.repo, f"factory/{task.id}", command.sha)
                return [self._checks(task, command.sha)]
            case RunGates():
                return [self._gates(task, command.sha)]
            case MarkReady():
                packet = self.logs / task.id / "packet.md"
                packet.parent.mkdir(parents=True, exist_ok=True)
                packet.write_text(command.packet, encoding="utf-8")
                self.say(f"task {task.id}: ready for review on factory/{task.id}; packet {packet}")
                return []
            case Report():
                self.say(f"task {task.id}: {command.state}: {command.reason}")
                return []
            case CancelRun() | EnqueueMerge():
                return []  # runs here are synchronous; merging stays with the maintainer
            case _:
                raise ValueError(f"unknown command {command!r}")

    def _gates(self, task: Task, sha: str) -> GatesFinished:
        return gates_for(self.repo, task, sha, self.policy)

    def _checks(self, task: Task, sha: str) -> ChecksFinished:
        log = self.logs / task.id / f"checks-{sha[:12]}.log"
        timeout_s = self.limits.attempt_timeout_min * 60
        finished = checks_for(self.repo, task, sha, self.workflow, timeout_s, log)
        failing = finished.checks.failing
        self.say(f"checks on {sha[:12]}: " + (f"failing {list(failing)}" if failing else "passed"))
        return finished
