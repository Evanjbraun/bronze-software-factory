"""The feed: what the factory publishes for people to see, and the switch that stops it.

Every backend writes the same files to object storage (S3, Azure Blob Storage or a folder),
and the UI and `factory stop` read only these files, so neither depends on a cloud:

    status.json                 the current state, replaced on every dispatcher run
    events/<day>/<time>.jsonl   what each dispatcher run changed; never edited
    report.md                   the morning report
    control.json                Stop: no agent run starts while it says stopped
"""

import os
import tempfile
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

from factory.dispatch import Step, breaker_open, month_start, open_prs, spent
from factory.jobs import Job
from factory.limits import Limits
from factory.model import AnyCommand, AnyEvent, Record, Run, State, Task

STATUS = "status.json"
CONTROL = "control.json"
REPORT = "report.md"
EVENTS = "events/"
PROMPTS = "prompts.json"


class Storage(Protocol):
    def read(self, key: str) -> bytes | None: ...  # None when there is no such file
    def write(self, key: str, data: bytes) -> None: ...
    def keys(self, prefix: str) -> list[str]: ...  # sorted


class Control(Record):
    stopped: bool = False
    by: str = ""
    at: datetime | None = None
    reason: str = ""


class Entry(Record):
    """One line of the event log: an event the dispatcher applied, and what it did."""

    at: datetime
    repo: str
    event: AnyEvent
    before: State
    after: State
    reason: str = ""
    commands: tuple[AnyCommand, ...] = ()
    run: Run | None = None  # the run this event started, finished or ended


class TaskStatus(Record):
    task: Task
    repo: str
    source: str = ""
    jobs: tuple[Job, ...] = ()  # launched, results not yet read
    pr_url: str = ""


class Status(Record):
    at: datetime
    control: Control
    limits: dict[str, int | float]
    breaker_open: bool
    spent_day_usd: float
    spent_month_usd: float
    open_prs: int
    tasks: tuple[TaskStatus, ...]


def read_control(storage: Storage) -> Control:
    """A control file that can't be read or parsed raises, so the dispatcher starts nothing."""
    data = storage.read(CONTROL)
    return Control.model_validate_json(data) if data else Control()


def write_control(storage: Storage, control: Control) -> None:
    storage.write(CONTROL, control.model_dump_json(indent=2).encode())


def read_status(storage: Storage) -> Status | None:
    data = storage.read(STATUS)
    return Status.model_validate_json(data) if data else None


def snapshot(tasks: list[TaskStatus], limits: Limits, control: Control, now: datetime) -> Status:
    plain = [t.task for t in tasks]
    return Status(
        at=now,
        control=control,
        limits=asdict(limits),
        breaker_open=breaker_open(plain, now),
        spent_day_usd=spent(plain, now - timedelta(days=1)),
        spent_month_usd=spent(plain, month_start(now)),
        open_prs=open_prs(plain),
        tasks=tuple(sorted(tasks, key=lambda t: t.task.id)),
    )


def entries(steps: list[Step], repos: dict[str, str], now: datetime) -> list[Entry]:
    # Validated from a mapping: each event and command is one member of the unions.
    return [
        Entry.model_validate(
            {
                "at": now,
                "repo": repos.get(s.event.task, ""),
                "event": s.event,
                "before": s.before.state,
                "after": s.after.state,
                "reason": s.after.reason,
                "commands": tuple(s.commands),
                "run": _changed_run(s.before, s.after),
            }
        )
        for s in steps
    ]


def _changed_run(before: Task, after: Task) -> Run | None:
    return next((r for r in after.runs if r not in before.runs), None)


def publish(storage: Storage, status: Status, log: list[Entry], report: str) -> None:
    append_log(storage, log, status.at)
    storage.write(REPORT, report.encode())
    storage.write(STATUS, status.model_dump_json().encode())


def append_log(storage: Storage, log: list[Entry], at: datetime) -> None:
    if log:  # a new file per run: object stores can't append
        key = f"{EVENTS}{at:%Y-%m-%d/%H%M%S%f}-{uuid.uuid4().hex[:6]}.jsonl"
        storage.write(key, "".join(e.model_dump_json() + "\n" for e in log).encode())


def read_log(storage: Storage, day: str = "") -> list[Entry]:
    """Every entry, oldest first; `day` (YYYY-MM-DD) narrows it to one day."""
    out = []
    for key in storage.keys(f"{EVENTS}{day}"):
        data = storage.read(key) or b""
        out += [Entry.model_validate_json(line) for line in data.splitlines() if line.strip()]
    return out


class Folder:
    """The feed as a folder: for development, tests and runs on one machine."""

    def __init__(self, root: Path):
        self.root = root.resolve()

    def read(self, key: str) -> bytes | None:
        path = self._path(key)
        return path.read_bytes() if path.is_file() else None

    def write(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write then rename, so a reader never sees half a file.
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        for attempt in range(40):
            try:
                os.replace(temp, path)
                return
            except PermissionError:  # Windows refuses while a reader has the file open
                if attempt == 39:
                    os.unlink(temp)
                    raise
                time.sleep(0.025)

    def keys(self, prefix: str) -> list[str]:
        # Search only the folder the prefix names, not the whole feed.
        base = self._path(prefix.rpartition("/")[0]) if "/" in prefix else self.root
        if not base.is_dir():
            return []
        found = (
            p.relative_to(self.root).as_posix()
            for p in base.rglob("*")
            if p.is_file() and not p.name.startswith(".tmp-")
        )
        return sorted(k for k in found if k.startswith(prefix))

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError(f"feed key {key!r} leaves the feed folder")
        return path


def open_storage(url: str) -> Storage:
    """`s3://bucket[/prefix]`, or a folder path. Azure Blob Storage comes with its backend."""
    if url.startswith("s3://"):
        from factory.aws.feed import S3Storage  # the aws extra; only S3 feeds need it

        bucket, _, prefix = url.removeprefix("s3://").partition("/")
        return S3Storage(bucket, prefix)
    if "://" in url:
        raise ValueError(f"unsupported feed {url!r}: use s3://bucket or a folder path")
    if not url:
        raise ValueError("no feed given: pass --feed or set FACTORY_FEED (a Terraform output)")
    return Folder(Path(url))
