"""Random event sequences against the dispatcher, checking the rules every backend relies on."""

from datetime import timedelta

from helpers import NOW, contract
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from factory.dispatch import dispatch
from factory.limits import Limits
from factory.model import (
    ACTIVE,
    STOPPED,
    Cancel,
    ChangesRequested,
    Checks,
    ChecksFinished,
    ContractApproved,
    Criterion,
    Event,
    Finding,
    GateResult,
    GatesFinished,
    Merged,
    MergeRejected,
    Outcome,
    PRApproved,
    PRClosed,
    RunFinished,
    State,
    Task,
)
from factory.transition import Context, transition

TASKS = st.sampled_from(["1", "2", "3"])
LIMITS = Limits(max_workers=2, max_open_prs=2, max_attempts=3, max_day_usd=30, max_month_usd=60)


def mostly(common, *rare):
    """Weights draws toward the success path, so runs reach review, approval and merge."""
    return st.sampled_from([common] * 4 + list(rare))


FINDINGS = st.lists(
    st.builds(
        Finding,
        severity=mostly("note", "blocking"),
        location=st.just("app.py:1"),
        issue=st.sampled_from(["auth", "race"]),
    ),
    max_size=1,
)


class Factory(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.now = NOW
        self.tasks: dict[str, Task] = {}
        self.versions: dict[str, int] = {}
        self.approvals: set[tuple[str, str]] = set()
        self.history: list[Event] = []
        self.counter = 0

    def context(self) -> Context:
        merged = frozenset(t.id for t in self.tasks.values() if t.state == State.DONE)
        return Context(now=self.now, limits=LIMITS, merged=merged)

    def send(self, *events: Event) -> None:
        self.history += events
        self.tasks, _ = dispatch(self.tasks, events, self.context())

    def next_id(self, kind: str) -> str:
        self.counter += 1
        return f"{kind}-{self.counter}"

    def pick(self, data, preferred: set[State], candidates: list[Task]) -> Task:
        favored = [t for t in candidates if t.state in preferred]
        if favored and data.draw(mostly(True, False)):
            candidates = favored
        return data.draw(st.sampled_from(candidates))

    def sha(self, data, task: Task) -> str:
        return data.draw(mostly(task.head_sha, "stale"))

    @rule(task=TASKS, depends=st.lists(TASKS, max_size=1), checked=mostly(True, False))
    def approve(self, task, depends, checked):
        acceptance = (Criterion(text="works", check="pytest" if checked else ""),)
        terms = contract(acceptance=acceptance, depends_on=tuple(d for d in depends if d != task))
        self.send(
            ContractApproved(id=self.next_id("approve"), task=task, contract=terms, base_sha="base")
        )

    @precondition(lambda self: any(t.runs for t in self.tasks.values()))
    @rule(
        data=st.data(),
        outcome=mostly(Outcome.SUCCEEDED, *Outcome),
        new_commit=mostly(True, False),
        cost=st.floats(0, 12),
    )
    def finish_a_run(self, data, outcome, new_commit, cost):
        task = self.pick(data, set(ACTIVE), [t for t in self.tasks.values() if t.runs])
        run = task.active_run or data.draw(st.sampled_from(task.runs))  # or a stale one
        event = RunFinished(
            id=self.next_id("done"),
            task=task.id,
            run=run.id,
            outcome=outcome,
            cost_usd=cost,
            head_sha=self.next_id("sha") if new_commit else "",
            findings=tuple(data.draw(FINDINGS)),
        )
        self.send(event)

    @precondition(lambda self: any(t.head_sha for t in self.tasks.values()))
    @rule(
        data=st.data(),
        gate=mostly("pass", "fail", "flag", "untrusted"),
        failing=mostly((), ("lint",)),
    )
    def report_evidence(self, data, gate, failing):
        task = self.pick(data, {State.CHECKING}, [t for t in self.tasks.values() if t.head_sha])
        sha = self.sha(data, task)
        result = GateResult(name="g", status=gate, message="m")
        checks = Checks(failing=failing)
        self.send(
            GatesFinished(id=self.next_id("gates"), task=task.id, sha=sha, results=(result,)),
            ChecksFinished(id=self.next_id("checks"), task=task.id, sha=sha, checks=checks),
        )

    @precondition(lambda self: any(t.head_sha for t in self.tasks.values()))
    @rule(data=st.data(), action=mostly("approve", "merged", "changes", "rejected"))
    def maintainer_acts_on_a_pr(self, data, action):
        waiting = {State.AWAITING_APPROVAL, State.MERGING}
        task = self.pick(data, waiting, [t for t in self.tasks.values() if t.head_sha])
        sha, event_id = self.sha(data, task), self.next_id(action)
        if action == "approve":
            self.approvals.add((task.id, sha))
            self.send(PRApproved(id=event_id, task=task.id, sha=sha))
            if data.draw(st.booleans()):
                self.send(Merged(id=self.next_id("merged"), task=task.id, sha=sha))
        elif action == "merged" and (task.id, sha) in self.approvals:
            self.send(Merged(id=event_id, task=task.id, sha=sha))
        elif action == "changes":
            self.send(ChangesRequested(id=event_id, task=task.id, sha=sha, notes=("fix it",)))
        elif action == "rejected":
            self.send(MergeRejected(id=event_id, task=task.id, sha=sha, reason="conflict"))

    @rule(task=TASKS, close=st.booleans(), happens=mostly(False, True))
    def cancel(self, task, close, happens):
        if not happens:
            return
        event_id = self.next_id("cancel")
        event = (
            PRClosed(id=event_id, task=task)
            if close
            else Cancel(id=event_id, task=task, reason="stop")
        )
        self.send(event)

    @rule(minutes=st.one_of(st.integers(1, 60), st.integers(61, 1500)))
    def time_passes(self, minutes):
        self.now += timedelta(minutes=minutes)
        self.send()

    @precondition(lambda self: self.history)
    @rule(data=st.data())
    def an_event_arrives_twice(self, data):
        event = data.draw(st.sampled_from(self.history))
        task = self.tasks.get(event.task)
        if task and event.id in task.seen:
            again, commands = transition(task, event, self.context())
            assert again is task and commands == []
        self.send(event)

    @invariant()
    def a_run_is_in_flight_exactly_when_the_task_is_active(self):
        for t in self.tasks.values():
            assert (t.active_run is not None) == (t.state in ACTIVE), t
            assert all(r.finished_at is not None for r in t.runs[:-1])

    @invariant()
    def workers_never_exceed_the_limit(self):
        assert sum(t.state in ACTIVE for t in self.tasks.values()) <= LIMITS.max_workers

    @invariant()
    def merging_needs_the_maintainers_approval_of_that_commit(self):
        for t in self.tasks.values():
            if t.state == State.MERGING:
                assert (t.id, t.head_sha) in self.approvals

    @invariant()
    def a_stopped_task_says_why(self):
        for t in self.tasks.values():
            if t.state in STOPPED:
                assert t.reason

    @invariant()
    def run_ids_are_unique_and_versions_only_grow(self):
        for t in self.tasks.values():
            assert len({r.id for r in t.runs}) == len(t.runs)
            assert t.version >= self.versions.get(t.id, 0)
            self.versions[t.id] = t.version

    @invariant()
    def tasks_survive_a_round_trip_through_json(self):
        for t in self.tasks.values():
            assert Task.model_validate_json(t.model_dump_json()) == t


Factory.TestCase.settings = settings(max_examples=150, stateful_step_count=40, deadline=None)
TestFactory = Factory.TestCase
