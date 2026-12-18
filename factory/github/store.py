"""What the factory keeps in issue comments: one task record per issue, and job results.

Only comments by the factory's own GitHub App count. Anyone else's are ignored.
"""

import re
from datetime import datetime

from factory.model import AnyEvent, Record, Task

RECORD_MARK = "<!-- bronze-factory:record -->"
RESULT_MARK = "<!-- bronze-factory:result -->"
_JSON = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
COMMENT_LIMIT = 65_536


class Saved(Record):
    """The task, plus what this backend has asked for and when."""

    task: Task
    evidence_asked: dict[str, datetime] = {}  # commit -> when its gates and checks were asked for
    merge_asked: dict[str, datetime] = {}  # default-branch commit -> when a merge check was


class MergeCheck(Record):
    sha: str
    base: str
    failing: tuple[str, ...]


class Result(Record):
    """What a job reports: events for the orchestrator, or a merge check for the backend."""

    events: tuple[AnyEvent, ...] = ()
    merge_check: MergeCheck | None = None


def render_record(saved: Saved) -> str:
    task = saved.task
    status = f"Factory state: **{task.state}**" + (f". {task.reason}" if task.reason else "")
    return _with_json(status, "record", saved.model_dump_json(indent=1), RECORD_MARK)


def read_record(body: str) -> Saved | None:
    return Saved.model_validate_json(_json(body)) if RECORD_MARK in body else None


def render_result(result: Result, summary: str) -> str:
    return _with_json(summary, "result", result.model_dump_json(indent=1), RESULT_MARK)


def read_result(body: str) -> Result | None:
    return Result.model_validate_json(_json(body)) if RESULT_MARK in body else None


def _with_json(summary: str, name: str, data: str, mark: str) -> str:
    details = f"<details><summary>{name}</summary>\n\n```json\n{data}\n```\n\n</details>"
    body = f"{summary}\n\n{details}\n{mark}"
    if len(body) > COMMENT_LIMIT:
        raise ValueError(f"the {name} is {len(body)} characters, over GitHub's comment limit")
    return body


def _json(body: str) -> str:
    found = _JSON.search(body)
    if not found:
        raise ValueError("a factory comment lost its JSON block")
    return found.group(1)
