"""A demo feed: a month of a busy factory, made by driving the real state machine.

`factory ui --demo` serves it, so the control center can be seen without a deployment. Agent
results, checks and reviews are invented; every state change comes from `dispatch`, so the
feed has the shape of a real one and follows its rules. While it's served the demo keeps
going: tasks arrive, agents work and finish, their transcripts grow, and Stop works.
"""

import gzip
import heapq
import itertools
import json
import random
import threading
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from typing import Any

from factory.dispatch import Step, counts_since, dispatch
from factory.feed import (
    Storage,
    TaskStatus,
    append_log,
    compact,
    entries,
    publish,
    read_control,
    snapshot,
)
from factory.jobs import Job
from factory.limits import Limits
from factory.model import (
    Cancel,
    CancelRun,
    ChangesRequested,
    Checks,
    ChecksFinished,
    Command,
    Contract,
    ContractApproved,
    Criterion,
    EnqueueMerge,
    Event,
    Finding,
    GateResult,
    GatesFinished,
    LaunchRun,
    MarkReady,
    Merged,
    MergeRejected,
    Outcome,
    PRApproved,
    PRClosed,
    Publish,
    Report,
    Role,
    RunFinished,
    RunGates,
    State,
    Task,
)
from factory.prompts import Prompts, PromptVersion, RolePrompt, write_prompts
from factory.report import render_report
from factory.transition import Context

MODEL = "claude-opus-5-5"
LIMITS = Limits(max_workers=3, max_open_prs=10, max_day_usd=60, max_month_usd=900)
WORK = {
    "acme/api": [
        "Add rate limiting to the public endpoints",
        "Return 404 instead of 500 for unknown invoices",
        "Paginate the orders list",
        "Add an idempotency key to payment requests",
        "Log request IDs in every error response",
        "Cache exchange rates for ten minutes",
        "Validate webhook signatures",
        "Add a health endpoint that checks the database",
        "Retry failed email sends with backoff",
        "Remove the deprecated v1 login route",
        "Reject uploads over 20 MB with a clear error",
        "Add filtering by status to the refunds endpoint",
    ],
    "acme/web": [
        "Show a spinner while invoices load",
        "Fix the date picker on Safari",
        "Add dark mode to the settings page",
        "Debounce the search box",
        "Make the pricing table fit small screens",
        "Show the error message from failed uploads",
        "Add keyboard shortcuts to the editor",
        "Lazy-load the dashboard charts",
        "Keep the sidebar state between visits",
        "Label every icon button for screen readers",
    ],
    "acme/app": [
        "Slugify titles with accents correctly",
        "Move CSV export to a background job",
        "Add an audit log for role changes",
        "Trim whitespace from imported emails",
        "Add a dry-run flag to the sync command",
        "Speed up the nightly report query",
        "Test billing proration at month boundaries",
        "Upgrade the date library and fix its deprecations",
        "Send a weekly digest of failed jobs",
        "Archive projects untouched for a year",
    ],
}
REPO_WEIGHTS = {"acme/api": 5, "acme/web": 3, "acme/app": 4}
BUILT = [
    "Implemented it with tests for the edge cases; the full suite passes.",
    "Added the change behind the existing service layer; acceptance tests pass.",
    "Done. Covered the empty and error cases too; check the new fixture.",
    "Implemented it and updated the two callers; all tests pass.",
]
GAVE_UP = "The existing tests depend on wall-clock time and fail before any change; stopped."
UNCLEAR = "The contract asks for 'fast' search but sets no target. Is 200 ms at p95 right?"
NO_ACCESS = "Needs a Stripe test-mode key for acme/api; none is configured for the factory."
BLOCKING = [
    (
        "src/api/limits.py:42",
        "The limiter keys on the client IP, so users behind one proxy share a bucket.",
    ),
    ("src/web/upload.tsx:88", "The error message renders raw HTML from the server response."),
    ("app/export.py:61", "The job reads the whole table into memory; large exports will fail."),
]
NOTES = [
    ("tests/test_orders.py:17", "The test name doesn't say which page size it checks."),
    ("src/api/errors.py:9", "Consider reusing the existing ErrorBody model."),
    ("app/sync.py:120", "The dry-run message could list the changes it would make."),
    ("src/web/search.ts:30", "300 ms debounce may feel slow; 200 ms is common."),
]
MAINTAINER_NOTES = [
    "Rename the helper so it matches the module's other names.",
    "Add a test for the empty case.",
    "Keep the old route for one more release; log a warning instead.",
]


@dataclass(order=True)
class _Due:
    at: datetime
    seq: int
    event: Event = field(compare=False)
    job: str = field(compare=False, default="")


class Demo:
    def __init__(self, feed: Storage, seed: int = 7):
        self.feed, self.rng = feed, random.Random(seed)
        self.tasks: dict[str, Task] = {}  # as the task store holds them
        self.repos: dict[str, str] = {}
        self.sources: dict[str, str] = {}
        self.prs: dict[str, int] = {}
        self.jobs: dict[str, dict[str, Job]] = {}
        self.merged: set[str] = set()
        self.queue: list[_Due] = []
        self.scripts: dict[str, dict[str, Any]] = {}
        self.attempts: dict[str, int] = {}
        self.transcripts: dict[str, list[dict[str, Any]]] = {}  # agent job -> its lines
        self.due: dict[str, tuple[datetime, datetime]] = {}  # agent job -> (start, end)
        self.shown: dict[str, int] = {}
        self.prompt_versions: dict[str, dict[str, list[PromptVersion]]] = {}
        self._seq = itertools.count()
        self._prs = itertools.count(118)
        self._chunks = itertools.count()
        self.live = False
        self.keep_transcripts_after: datetime | None = None

    # ---- a month of history ----

    def history(self, end: datetime, days: int = 30) -> None:
        start = (end - timedelta(days=days)).replace(second=0, microsecond=0)
        self.prompt_versions = self._prompt_history(end)
        self.keep_transcripts_after = end - timedelta(days=3)
        arrivals = self._arrivals(start, end) + self._scenarios(end)
        arrivals.sort(key=lambda a: a[0])
        t = start
        while t <= end:
            events: list[Event] = []
            while arrivals and arrivals[0][0] <= t:
                at, repo, objective, script = arrivals.pop(0)
                events.append(self.submit(at, repo, objective, script))
            trace = self.step(t, events)
            append_log(self.feed, entries(trace, self.repos, t), t)
            t += timedelta(minutes=10)
        self._stream(end)
        self.publish(end, [])
        while compact(self.feed, f"{end:%Y-%m-%d}"):
            pass  # the dispatcher folds three days a run; a month waits on none
        write_prompts(self.feed, self._prompts(end))

    def _arrivals(self, start: datetime, end: datetime) -> list[tuple[Any, ...]]:
        out = []
        day = start
        while day < end - timedelta(hours=12):
            count = self.rng.choice((1, 2, 2, 3, 3, 4) if day.weekday() < 5 else (0, 1))
            for _ in range(count):
                at = day.replace(hour=self.rng.randint(13, 23), minute=self.rng.randint(0, 59))
                if at < end - timedelta(hours=12):
                    out.append((at, self._repo(), None, None))
            day += timedelta(days=1)
        return out

    def _scenarios(self, end: datetime) -> list[tuple[Any, ...]]:
        """Tasks placed near the end so every state shows up on the page."""
        a = lambda hours: end - timedelta(hours=hours)  # noqa: E731
        return [
            (a(30), "acme/web", "Make search results feel instant", {"builder": [Outcome.UNCLEAR]}),
            (
                a(11),
                "acme/api",
                "Refund disputed payments automatically",
                {"builder": [Outcome.NO_ACCESS]},
            ),
            (
                a(16),
                "acme/app",
                "Speed up the nightly report query",
                {
                    "checks": [
                        ["uv run pytest"],
                        ["uv run ruff check"],
                        ["uv run pytest", "uv run ty check"],
                    ]
                },
            ),
            (
                a(7),
                "acme/api",
                "Validate webhook signatures",
                {"gates": "dependencies", "human": None},
            ),
            (a(5), "acme/web", "Debounce the search box", {"human": None}),
            (a(4.2), "acme/app", "Trim whitespace from imported emails", {"human": 245}),
            (a(3.2), "acme/api", "Paginate the orders list", {"human": None}),
            (a(1.6), "acme/web", "Lazy-load the dashboard charts", {"build": 30, "review": 70}),
            (a(0.75), "acme/api", "Add rate limiting to the public endpoints", {"build": 55}),
            (a(0.45), "acme/app", "Add a dry-run flag to the sync command", {"build": 50}),
            (a(0.2), "acme/web", "Keep the sidebar state between visits", {}),
            (a(0.1), "acme/api", "Log request IDs in every error response", {}),
        ]

    # ---- the loop: what a dispatcher run sees, and what the world does in reply ----

    def submit(
        self, at: datetime, repo: str, objective: str | None, script: dict[str, Any] | None
    ) -> ContractApproved:
        objective = objective or self.rng.choice(WORK[repo])
        task = f"{at:%Y%m%d-%H%M%S}-{self.rng.getrandbits(24):06x}"
        slug = "_".join(objective.lower().split()[:3]).replace("-", "_")
        contract = Contract(
            objective=objective,
            acceptance=(
                Criterion(
                    text=f"{objective}, with tests", check=f"uv run pytest tests/test_{slug}.py"
                ),
                Criterion(text="The existing suite still passes", check="uv run pytest"),
            ),
            context=f"Reported by support. See the {repo.split('/')[1]} README for local setup.",
            exclusions="No changes to the public API shape." if repo == "acme/api" else "",
            risk=self.rng.choice(("low", "standard", "standard", "standard")),
        )
        self.repos[task] = repo
        number = self.rng.randint(40, 400)
        self.sources[task] = self.rng.choice(
            (f"https://github.com/{repo}/issues/{number}", f"cli:tasks/{slug}.md")
        )
        if script is not None:
            self.scripts[task] = script
        return ContractApproved(
            id=f"submission:{task}", task=task, contract=contract, base_sha=_sha(self.rng)
        )

    def step(self, now: datetime, events: list[Event]) -> list[Step]:
        due: list[Event] = []
        while self.queue and self.queue[0].at <= now:
            item = heapq.heappop(self.queue)
            if item.job:
                self._finish_job(item.event.task, item.job, now)
            due.append(item.event)
        stopped = read_control(self.feed).stopped
        limits = replace(LIMITS, max_workers=0) if stopped else LIMITS
        trace: list[Step] = []
        ctx = Context(now, limits, frozenset(self.merged))
        tasks, commands = dispatch(self.tasks, [*events, *due], ctx, trace)
        for command in commands:
            self._carry_out(command, tasks[command.task], now)
        since = counts_since(now)
        for n, task in list(tasks.items()):
            if task.state == State.DONE:
                self.merged.add(n)
            if task.state in (State.DONE, State.CANCELLED):
                self.jobs.pop(n, None)
                if not any(r.finished_at and r.finished_at >= since for r in task.runs):
                    del tasks[n]  # as on AWS: kept only while their cost counts
        self.tasks = tasks
        return trace

    def publish(self, now: datetime, trace: list[Step]) -> None:
        control = read_control(self.feed)
        shown = [
            TaskStatus(
                task=task,
                repo=self.repos[n],
                source=self.sources[n],
                jobs=tuple(self.jobs.get(n, {}).values()),
                pr_url=f"https://github.com/{self.repos[n]}/pull/{self.prs[n]}"
                if n in self.prs
                else "",
            )
            for n, task in self.tasks.items()
        ]
        status = snapshot(shown, LIMITS, control, now)
        report = render_report([t.task for t in shown], LIMITS, now, control)
        publish(self.feed, status, entries(trace, self.repos, now), report)

    def _carry_out(self, command: Command, task: Task, now: datetime) -> None:
        script = self.scripts.get(task.id, {})
        match command:
            case LaunchRun():
                job = self._job(command.run, command.role.value, task, command.start_sha, now)
                job = job.model_copy(
                    update={"budget_usd": command.budget_usd, "timeout_min": command.timeout_min}
                )
                self.jobs.setdefault(task.id, {})[job.id] = job
                if command.role == Role.BUILDER:
                    self._build(command, task, script, now)
                else:
                    self._review(command, task, script, now)
            case RunGates():
                self._evidence(command, task, script, now)
            case Publish():
                if task.id not in self.prs:
                    self.prs[task.id] = next(self._prs)
            case MarkReady():
                self._maintainer(command, task, script, now)
            case EnqueueMerge():
                job = self._job(
                    f"{task.id}-merge-{command.sha[:12]}", "merge-check", task, command.sha, now
                )
                self.jobs.setdefault(task.id, {})[job.id] = job
                if self.rng.random() < 0.05:
                    reason = "conflicts with main in src/app/billing.py"
                    event: Event = MergeRejected(
                        id=f"merge-check:{task.id}:{command.sha}",
                        task=task.id,
                        sha=command.sha,
                        reason=reason,
                    )
                else:
                    event = Merged(id=f"merged:{task.id}", task=task.id, sha=command.sha)
                self._later(now, self.rng.uniform(4, 12), event, job.id)
            case CancelRun():
                self._finish_job(task.id, command.run, now)
            case Report() if not script and not self.live:
                # In the past, the maintainer closed what the factory couldn't finish.
                close = Cancel(
                    id=f"closed:{task.id}", task=task.id, reason="closed by the maintainer"
                )
                self._later(now, self.rng.uniform(4, 20) * 60, close)

    def _build(self, c: LaunchRun, task: Task, script: dict[str, Any], now: datetime) -> None:
        n = self.attempts[task.id] = self.attempts.get(task.id, 0) + 1
        forced = script.get("builder", [])
        outcome, late = (forced[n - 1], False) if n <= len(forced) else self._outcome()
        minutes = script.get("build") or self.rng.uniform(14, 42)
        if late:  # it reports after the timeout ended its run
            minutes = LIMITS.attempt_timeout_min + 6
        work = outcome in (Outcome.SUCCEEDED, Outcome.FAILED, Outcome.UNCLEAR, Outcome.NO_ACCESS)
        cost = round(self.rng.uniform(0.7, 3.4) if work else self.rng.uniform(0.02, 0.25), 2)
        summary = {
            Outcome.SUCCEEDED: self.rng.choice(BUILT),
            Outcome.FAILED: GAVE_UP,
            Outcome.UNCLEAR: UNCLEAR,
            Outcome.NO_ACCESS: NO_ACCESS,
            Outcome.INFRA: "The container ran out of disk while installing dependencies.",
            Outcome.PROVIDER: "The model API returned 529 overloaded three times.",
        }[outcome]
        event = RunFinished(
            id=f"done:{c.run}",
            task=task.id,
            run=c.run,
            outcome=outcome,
            cost_usd=cost,
            summary=summary,
            head_sha=_sha(self.rng) if outcome == Outcome.SUCCEEDED else "",
            prompt_sha=self._prompt_sha(task.id, "builder", now),
        )
        self._agent(
            c.run, now, minutes, _builder_lines(task, outcome, summary, cost, minutes, self.rng)
        )
        self._later(now, minutes, event, c.run)

    def _review(self, c: LaunchRun, task: Task, script: dict[str, Any], now: datetime) -> None:
        minutes = script.get("review") or self.rng.uniform(3, 9)
        roll = self.rng.random()
        if roll < 0.14 and not script:
            location, issue = self.rng.choice(BLOCKING)
            findings = (Finding(severity="blocking", location=location, issue=issue),)
        elif roll < 0.6:
            picks = self.rng.sample(NOTES, self.rng.randint(1, 2))
            findings = tuple(Finding(severity="note", location=loc, issue=i) for loc, i in picks)
        else:
            findings = ()
        outcome = Outcome.INFRA if self.rng.random() < 0.02 else Outcome.SUCCEEDED
        cost = round(self.rng.uniform(0.15, 0.8), 2)
        summary = f"{len(findings)} finding(s)." if findings else "No findings."
        event = RunFinished(
            id=f"done:{c.run}",
            task=task.id,
            run=c.run,
            outcome=outcome,
            cost_usd=cost,
            summary=summary,
            findings=findings,
            prompt_sha=self._prompt_sha(task.id, "reviewer", now),
        )
        self._agent(c.run, now, minutes, _reviewer_lines(task, findings, cost, minutes, self.rng))
        self._later(now, minutes, event, c.run)

    def _evidence(self, c: RunGates, task: Task, script: dict[str, Any], now: datetime) -> None:
        n = self.attempts.get(task.id, 1)
        job = self._job(f"{task.id}-evidence-{c.sha[:12]}-1", "evidence", task, c.sha, now)
        self.jobs.setdefault(task.id, {})[job.id] = job
        gates = [
            GateResult(name=name, status="pass")
            for name in (
                "protected_paths",
                "frozen_tests",
                "test_erosion",
                "dependencies",
                "diff_size",
            )
        ]
        if script.get("gates") == "dependencies" or (not script and self.rng.random() < 0.06):
            gates[3] = GateResult(
                name="dependencies", status="flag", message="adds httpx to pyproject.toml"
            )
        elif not script and self.rng.random() < 0.03:
            gates[2] = GateResult(
                name="test_erosion",
                status="fail",
                message="removes 2 assertions from tests/test_orders.py",
            )
        forced = script.get("checks")
        if forced:
            failing = tuple(forced[n - 1]) if n <= len(forced) else ()
        elif script:
            failing = ()
        else:
            failing = ("uv run pytest",) if self.rng.random() < (0.2 if n == 1 else 0.08) else ()
        minutes = self.rng.uniform(5, 13)
        self._later(
            now,
            minutes,
            GatesFinished(
                id=f"gates:{task.id}:{c.sha}", task=task.id, sha=c.sha, results=tuple(gates)
            ),
        )
        checks = Checks(failing=failing)
        self._later(
            now,
            minutes + 0.5,
            ChecksFinished(id=f"checks:{task.id}:{c.sha}", task=task.id, sha=c.sha, checks=checks),
            job.id,
        )

    def _maintainer(self, c: MarkReady, task: Task, script: dict[str, Any], now: datetime) -> None:
        if "human" in script and script["human"] is None:
            return  # still waiting on the maintainer
        if self.live:
            minutes = self.rng.uniform(3, 8)
        else:
            minutes = script.get("human") or self.rng.uniform(30, 14 * 60)
        roll = self.rng.random()
        rid = f"review:{self.rng.getrandbits(40):x}"
        if script or roll < 0.84:
            event: Event = PRApproved(id=rid, task=task.id, sha=c.sha)
        elif roll < 0.96:
            notes = (self.rng.choice(MAINTAINER_NOTES),)
            event = ChangesRequested(id=rid, task=task.id, sha=c.sha, notes=notes)
        else:
            event = PRClosed(id=f"pr-closed:{task.id}", task=task.id)
        self._later(now, minutes, event)

    # ---- jobs and transcripts ----

    def _job(self, job_id: str, kind: str, task: Task, sha: str, now: datetime) -> Job:
        return Job.model_validate(
            {
                "id": job_id,
                "kind": kind,
                "task": task.id,
                "repo": self.repos[task.id],
                "sha": sha,
                "branch": f"factory-runs/{job_id}",
                "run": job_id if kind in ("builder", "reviewer") else "",
                "timeout_min": LIMITS.attempt_timeout_min,
                "launched_at": now,
            }
        )

    def _agent(self, job: str, now: datetime, minutes: float, lines: list[dict[str, Any]]) -> None:
        self.transcripts[job] = lines
        self.due[job] = (now, now + timedelta(minutes=minutes / (12 if self.live else 1)))

    def _finish_job(self, task: str, job: str, now: datetime) -> None:
        self.jobs.get(task, {}).pop(job, None)
        lines = self.transcripts.pop(job, None)
        self.due.pop(job, None)
        self.shown.pop(job, None)
        keep = self.live or (self.keep_transcripts_after and now >= self.keep_transcripts_after)
        if lines and keep:
            data = "".join(json.dumps(line) + "\n" for line in lines).encode()
            self.feed.write(f"transcripts/{job}.jsonl.gz", gzip.compress(data))

    def _stream(self, now: datetime) -> None:
        """Write the part of each running agent's transcript it has reached, as a new chunk."""
        for job, lines in self.transcripts.items():
            start, end = self.due[job]
            share = min(1.0, (now - start) / max(end - start, timedelta(seconds=1)))
            reached = min(len(lines) - 1, max(1, int(len(lines) * share)))  # the result waits
            done = self.shown.get(job, 0)
            if reached > done:
                chunk = "".join(json.dumps(line) + "\n" for line in lines[done:reached])
                self.feed.write(f"live/{job}/{next(self._chunks):08d}.jsonl", chunk.encode())
                self.shown[job] = reached

    def _later(self, now: datetime, minutes: float, event: Event, job: str = "") -> None:
        if self.live:
            minutes /= 12  # a demo minute passes in five seconds
        heapq.heappush(
            self.queue, _Due(now + timedelta(minutes=minutes), next(self._seq), event, job)
        )

    def _outcome(self) -> tuple[Outcome, bool]:
        """A builder's outcome, and whether it overruns its timeout."""
        roll = self.rng.random()
        for outcome, late, share in (
            (Outcome.INFRA, False, 0.025),
            (Outcome.PROVIDER, False, 0.02),
            (Outcome.FAILED, False, 0.02),
            (Outcome.SUCCEEDED, True, 0.01),
        ):
            if roll < share:
                return outcome, late
            roll -= share
        return Outcome.SUCCEEDED, False

    def _repo(self) -> str:
        repos = list(REPO_WEIGHTS)
        return self.rng.choices(repos, weights=[REPO_WEIGHTS[r] for r in repos])[0]

    # ---- prompts, with how each version did ----

    def _prompt_history(self, end: datetime) -> dict[str, dict[str, list[PromptVersion]]]:
        """Each repository's role prompts and when they changed, oldest first."""
        texts = {
            role: files("factory.templates").joinpath(f"{role}.md").read_text(encoding="utf-8")
            for role in ("builder", "reviewer")
        }
        changes = {
            "builder": [
                (
                    29,
                    "Initial prompt from factory init",
                    _without(texts["builder"], ("- On a repair", "- You may run only")),
                ),
                (
                    17,
                    "List the commands the builder may run",
                    _without(texts["builder"], ("- On a repair",)),
                ),
                (6, "Tell the builder to fix last time's failures first", texts["builder"]),
            ],
            "reviewer": [
                (
                    29,
                    "Initial prompt from factory init",
                    _without(texts["reviewer"], ("- changes outside",)),
                ),
                (11, "Flag changes outside the contract", texts["reviewer"]),
            ],
        }
        shas = random.Random(1)  # apart from the main sequence, so the month plays the same
        return {
            repo: {
                role: [
                    PromptVersion(
                        sha=_sha(shas),
                        at=end - timedelta(days=ago, hours=shas.uniform(0, 8)),
                        message=message,
                        text=text,
                    )
                    for ago, message, text in versions
                ]
                for role, versions in changes.items()
            }
            for repo in WORK
        }

    def _prompt_sha(self, task: str, role: str, now: datetime) -> str:
        versions = self.prompt_versions.get(self.repos[task], {}).get(role, [])
        return next((v.sha for v in reversed(versions) if v.at <= now), "")

    def _prompts(self, now: datetime) -> Prompts:
        return Prompts(
            at=now,
            heads={repo: _sha(random.Random(repo)) for repo in self.prompt_versions},
            models={repo: MODEL for repo in self.prompt_versions},
            repos={
                repo: {
                    role: RolePrompt(
                        path=f".factory/roles/{role}.md",
                        versions=tuple(v for v in reversed(versions) if v.at <= now),
                    )
                    for role, versions in roles.items()
                }
                for repo, roles in self.prompt_versions.items()
            },
        )

    # ---- served: keep the factory moving ----

    def run_live(self, stop: threading.Event, tick_s: float = 3.0) -> None:
        self.live = True
        next_task = datetime.now(UTC) + timedelta(seconds=40)
        while not stop.wait(tick_s):
            now = datetime.now(UTC)
            events: list[Event] = []
            if now >= next_task:
                repo = self._repo()
                taken = {
                    t.contract.objective
                    for t in self.tasks.values()
                    if t.contract and t.state not in (State.DONE, State.CANCELLED)
                }
                fresh = [w for w in WORK[repo] if w not in taken] or WORK[repo]
                events.append(self.submit(now, repo, self.rng.choice(fresh), None))
                next_task = now + timedelta(seconds=self.rng.uniform(60, 150))
            try:
                trace = self.step(now, events)
                self._stream(now)
                self.publish(now, trace)
            except Exception as e:  # a demo keeps going; say what broke
                print(f"demo: {type(e).__name__}: {e}", flush=True)


def build(feed: Storage, now: datetime | None = None) -> Demo:
    demo = Demo(feed)
    demo.history(now or datetime.now(UTC))
    return demo


def _sha(rng: random.Random) -> str:
    return f"{rng.getrandbits(160):040x}"


def _without(text: str, starts: tuple[str, ...]) -> str:
    kept, skipping = [], False
    for line in text.splitlines():
        if line.startswith(starts):
            skipping = True
            continue
        if skipping and line.startswith("  "):
            continue
        skipping = False
        kept.append(line)
    return "\n".join(kept) + "\n"


def _area(task: Task) -> tuple[str, str]:
    words = [
        w
        for w in (task.contract.objective if task.contract else "change").lower().split()
        if len(w) > 3
    ]
    word = words[-1] if words else "change"
    return word.strip(".,"), f"src/{word.strip('.,')}.py"


def _text(text: str) -> dict[str, Any]:
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def _tool(n: int, name: str, args: dict[str, Any], result: str) -> list[dict[str, Any]]:
    tid = f"toolu_{n:03d}"
    return [
        {
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": args}]},
        },
        {
            "type": "user",
            "message": {
                "content": [{"type": "tool_result", "tool_use_id": tid, "content": result}]
            },
        },
    ]


def _builder_lines(
    task: Task,
    outcome: Outcome | str,
    summary: str,
    cost: float,
    minutes: float,
    rng: random.Random,
) -> list[dict[str, Any]]:
    word, path = _area(task)
    test = f"tests/test_{word}.py"
    lines: list[dict[str, Any]] = [
        {
            "type": "system",
            "subtype": "init",
            "model": MODEL,
            "cwd": "/work/repo",
            "tools": ["Bash", "Read", "Edit", "Write", "Glob", "Grep"],
        },
        _text("I'll read AGENTS.md and find where this lives before changing anything."),
        *_tool(1, "Read", {"file_path": "AGENTS.md"}, "(64 lines)"),
        *_tool(
            2,
            "Grep",
            {"pattern": word, "path": "src"},
            f"{path}:{rng.randint(10, 90)}: def {word}(...)",
        ),
        *_tool(3, "Read", {"file_path": path}, f"({rng.randint(60, 240)} lines)"),
    ]
    if outcome == Outcome.UNCLEAR:
        lines.append(_text("The contract doesn't say how fast is fast enough. I'll stop and ask."))
    elif outcome == Outcome.NO_ACCESS:
        lines += _tool(
            4,
            "Bash",
            {"command": "uv run pytest tests/test_refunds.py"},
            "KeyError: STRIPE_TEST_KEY",
        )
        lines.append(_text("The tests need a Stripe test key that isn't available. Stopping."))
    else:
        lines += [
            _text(f"The logic sits in {path}. I'll write the acceptance test first."),
            *_tool(4, "Write", {"file_path": test}, f"File created successfully at: {test}"),
            *_tool(
                5, "Bash", {"command": f"uv run pytest -q {test}"}, "2 failed, 1 passed in 0.41s"
            ),
            _text("Both new cases fail as expected. Now the change."),
            *_tool(
                6,
                "Edit",
                {"file_path": path, "old_string": "...", "new_string": "..."},
                f"The file {path} has been updated.",
            ),
            *_tool(
                7, "Bash", {"command": f"uv run pytest -q {test}"}, "1 failed, 2 passed in 0.44s"
            ),
            _text("One case still fails: empty input. Guarding it."),
            *_tool(
                8,
                "Edit",
                {"file_path": path, "old_string": "...", "new_string": "..."},
                f"The file {path} has been updated.",
            ),
            *_tool(
                9,
                "Bash",
                {"command": "uv run pytest -q"},
                f"{rng.randint(40, 180)} passed in {rng.uniform(2, 9):.2f}s",
            ),
            *_tool(10, "Bash", {"command": "uv run ruff check"}, "All checks passed!"),
        ]
    status = outcome if isinstance(outcome, str) else outcome.value
    lines += [
        _text(json.dumps({"outcome": status, "summary": summary})),
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "total_cost_usd": cost,
            "num_turns": len(lines) // 2,
            "duration_ms": int(minutes * 60000),
            "result": summary,
        },
    ]
    return lines


def _reviewer_lines(
    task: Task, findings: tuple[Finding, ...], cost: float, minutes: float, rng: random.Random
) -> list[dict[str, Any]]:
    word, path = _area(task)
    lines: list[dict[str, Any]] = [
        {
            "type": "system",
            "subtype": "init",
            "model": MODEL,
            "cwd": "/work/repo",
            "tools": ["Read", "Glob", "Grep"],
        },
        _text("Reading the contract's criteria against the diff and the check results."),
        *_tool(1, "Read", {"file_path": path}, f"({rng.randint(60, 240)} lines)"),
        *_tool(
            2,
            "Grep",
            {"pattern": word, "path": "tests"},
            f"tests/test_{word}.py:12: def test_{word}_empty()",
        ),
        *_tool(3, "Read", {"file_path": f"tests/test_{word}.py"}, "(48 lines)"),
        _text("The tests cover the criteria. Checking error paths and inputs at the boundary."),
    ]
    body = [{"severity": f.severity, "location": f.location, "issue": f.issue} for f in findings]
    lines += [
        _text(json.dumps({"findings": body})),
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "total_cost_usd": cost,
            "num_turns": len(lines) // 2,
            "duration_ms": int(minutes * 60000),
            "result": f"{len(findings)} finding(s).",
        },
    ]
    return lines
