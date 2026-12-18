"""The repository's `.factory/workflow.yml`: how to prepare, check and work in a checkout."""

from pathlib import Path
from typing import Literal

from factory.model import Record
from factory.policy import load_settings


class Workflow(Record):
    harness: Literal["claude-code"] = "claude-code"
    model: str = ""  # empty: the harness's default
    setup: tuple[str, ...] = ()  # run in every fresh checkout, before the agent or the checks
    checks: tuple[str, ...] = ()  # the repository's own checks; acceptance checks run too
    builder_commands: tuple[str, ...] = ()  # command prefixes the builder may run


def load_workflow(path: Path) -> Workflow:
    return load_settings(path, Workflow)
