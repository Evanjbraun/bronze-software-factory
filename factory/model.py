"""What the orchestrator stores, the events it reacts to and the commands it emits.

Everything here is a frozen record that round-trips through JSON, so any backend can store
tasks and carry events and commands.
"""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class State(StrEnum):
    DRAFT = "draft"
    WAITING = "waiting"
    READY = "ready"
    RUNNING = "running"
    CHECKING = "checking"
    REVIEWING = "reviewing"
    AWAITING_APPROVAL = "awaiting_approval"
    MERGING = "merging"
    DONE = "done"
    NEEDS_DECISION = "needs_decision"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"


# Off the main path, each with a reason. Approving the contract again restarts the task.
STOPPED = frozenset({State.NEEDS_DECISION, State.BLOCKED, State.FAILED, State.CANCELLED})
# A worker run is in flight.
ACTIVE = frozenset({State.RUNNING, State.REVIEWING})


class Role(StrEnum):
    BUILDER = "builder"
    REVIEWER = "reviewer"


class Outcome(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNCLEAR = "unclear_requirement"
    NO_ACCESS = "missing_access"
    INFRA = "infra_error"
    PROVIDER = "provider_error"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


# Failures outside the task itself. Enough of them in a row open the circuit breaker.
INFRA_OUTCOMES = frozenset({Outcome.INFRA, Outcome.PROVIDER, Outcome.TIMED_OUT})


class Criterion(Record):
    text: str
    check: str


class Contract(Record):
    objective: str
    acceptance: tuple[Criterion, ...]
    context: str = ""
    exclusions: str = ""
    depends_on: tuple[str, ...] = ()
    risk: Literal["low", "standard", "high"] = "standard"
    access: tuple[str, ...] = ()
    budget_usd: float | None = None

    @property
    def allowed_paths(self) -> tuple[str, ...]:
        return tuple(
            line.removeprefix("path:").strip() for line in self.access if line.startswith("path:")
        )


class Finding(Record):
    severity: Literal["blocking", "note"]
    location: str
    issue: str
    evidence: str = ""


class GateResult(Record):
    name: str
    status: Literal["pass", "fail", "flag", "untrusted"]
    message: str = ""


class Checks(Record):
    failing: tuple[str, ...] = ()
    url: str = ""


class Run(Record):
    id: str
    role: Role
    started_at: datetime
    finished_at: datetime | None = None
    outcome: Outcome | None = None
    cost_usd: float = 0.0
    summary: str = ""
    prompt_sha: str = ""  # the commit that last changed the role prompt it ran with


class Task(Record):
    id: str
    state: State = State.DRAFT
    reason: str = ""
    version: int = 0
    contract: Contract | None = None
    base_sha: str = ""
    frozen_tests: tuple[str, ...] = ()
    approved_at: datetime | None = None
    runs: tuple[Run, ...] = ()
    first_run: int = 0  # runs before the latest approval don't count toward its limits
    next_role: Role = Role.BUILDER
    head_sha: str = ""
    gates: tuple[GateResult, ...] | None = None
    checks: Checks | None = None
    findings: tuple[Finding, ...] = ()
    repair_notes: tuple[str, ...] = ()
    last_failure: tuple[str, ...] = ()
    review_repairs: int = 0
    seen: tuple[str, ...] = ()

    @property
    def active_run(self) -> Run | None:
        if self.runs and self.runs[-1].finished_at is None:
            return self.runs[-1]
        return None

    def runs_since_approval(self, role: Role) -> int:
        return sum(1 for r in self.runs[self.first_run :] if r.role == role)


class Event(Record):
    id: str
    task: str


class ContractApproved(Event):
    kind: Literal["contract_approved"] = "contract_approved"
    contract: Contract
    base_sha: str
    frozen_tests: tuple[str, ...] = ()


class Tick(Event):
    kind: Literal["tick"] = "tick"
    id: str = "tick"


class Start(Event):
    kind: Literal["start"] = "start"


class RunFinished(Event):
    kind: Literal["run_finished"] = "run_finished"
    run: str
    outcome: Outcome
    cost_usd: float = 0.0
    summary: str = ""
    head_sha: str = ""
    findings: tuple[Finding, ...] = ()
    prompt_sha: str = ""


class GatesFinished(Event):
    kind: Literal["gates_finished"] = "gates_finished"
    sha: str
    results: tuple[GateResult, ...]


class ChecksFinished(Event):
    kind: Literal["checks_finished"] = "checks_finished"
    sha: str
    checks: Checks


class PRApproved(Event):
    kind: Literal["pr_approved"] = "pr_approved"
    sha: str


class ChangesRequested(Event):
    kind: Literal["changes_requested"] = "changes_requested"
    sha: str
    notes: tuple[str, ...] = ()


class Merged(Event):
    kind: Literal["merged"] = "merged"
    sha: str


class MergeRejected(Event):
    kind: Literal["merge_rejected"] = "merge_rejected"
    sha: str
    reason: str


class PRClosed(Event):
    kind: Literal["pr_closed"] = "pr_closed"


class Cancel(Event):
    kind: Literal["cancel"] = "cancel"
    reason: str


AnyEvent = Annotated[
    ContractApproved
    | Tick
    | Start
    | RunFinished
    | GatesFinished
    | ChecksFinished
    | PRApproved
    | ChangesRequested
    | Merged
    | MergeRejected
    | PRClosed
    | Cancel,
    Field(discriminator="kind"),
]


class Command(Record):
    """Its ID comes from the task, run or commit it acts on, so running it twice has one effect."""

    id: str
    task: str


class LaunchRun(Command):
    kind: Literal["launch_run"] = "launch_run"
    run: str
    role: Role
    start_sha: str
    branch: str
    notes: tuple[str, ...]
    budget_usd: float
    timeout_min: int


class CancelRun(Command):
    kind: Literal["cancel_run"] = "cancel_run"
    run: str


class Publish(Command):
    """Point the PR branch `factory/<task>` at the run's commit; open a draft PR if none."""

    kind: Literal["publish"] = "publish"
    run: str
    sha: str


class RunGates(Command):
    kind: Literal["run_gates"] = "run_gates"
    sha: str


class MarkReady(Command):
    kind: Literal["mark_ready"] = "mark_ready"
    sha: str
    packet: str


class EnqueueMerge(Command):
    kind: Literal["enqueue_merge"] = "enqueue_merge"
    sha: str


class Report(Command):
    """Tell the maintainer on the task's issue why it stopped."""

    kind: Literal["report"] = "report"
    state: State
    reason: str


AnyCommand = Annotated[
    LaunchRun | CancelRun | Publish | RunGates | MarkReady | EnqueueMerge | Report,
    Field(discriminator="kind"),
]
