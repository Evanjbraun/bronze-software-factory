"""Run a process with a deadline, and kill its whole tree when the deadline passes."""

import os
import signal
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Completed:
    code: int
    out: str
    err: str
    timed_out: bool


def run(
    command: str | Sequence[str],
    cwd: Path,
    timeout_s: float,
    stdin: str = "",
    env: Mapping[str, str] | None = None,
) -> Completed:
    """A string runs through the shell; a sequence runs directly."""
    windows = os.name == "nt"
    with subprocess.Popen(
        command,
        cwd=cwd,
        env=None if env is None else dict(env),
        shell=isinstance(command, str),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        # its own process group, so a timeout can kill everything it started
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if windows else 0,
        start_new_session=not windows,
    ) as process:
        try:
            out, err = process.communicate(stdin, timeout=timeout_s)
            return Completed(process.returncode, out, err, timed_out=False)
        except subprocess.TimeoutExpired:
            _kill_tree(process.pid)
            out, err = process.communicate()
            return Completed(process.returncode, out, err, timed_out=True)


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    else:
        os.killpg(pid, signal.SIGKILL)
