"""Run a process with a deadline, and kill its whole tree when the deadline passes."""

import os
import signal
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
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
    on_line: Callable[[str], None] | None = None,
) -> Completed:
    """A string runs through the shell; a sequence runs directly. `on_line` sees each line of
    output as it's written, without its line ending."""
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
        if on_line is not None:
            return _streamed(process, stdin, timeout_s, on_line)
        try:
            out, err = process.communicate(stdin, timeout=timeout_s)
            return Completed(process.returncode, out, err, timed_out=False)
        except subprocess.TimeoutExpired:
            _kill_tree(process.pid)
            out, err = process.communicate()
            return Completed(process.returncode, out, err, timed_out=True)


def _streamed(
    process: subprocess.Popen[str], stdin: str, timeout_s: float, on_line: Callable[[str], None]
) -> Completed:
    feed, stdout, stderr = process.stdin, process.stdout, process.stderr
    assert feed is not None and stdout is not None and stderr is not None
    out: list[str] = []
    err: list[str] = []

    def pump() -> None:
        for line in stdout:
            out.append(line)
            on_line(line.rstrip("\r\n"))

    readers = [
        threading.Thread(target=pump, daemon=True),
        threading.Thread(target=lambda: err.append(stderr.read()), daemon=True),
    ]
    for reader in readers:
        reader.start()
    try:
        feed.write(stdin)
        feed.close()
    except (BrokenPipeError, OSError):
        pass  # it exited before reading everything; its exit code says why
    timed_out = False
    try:
        process.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _kill_tree(process.pid)
        process.wait()
        timed_out = True
    for reader in readers:
        reader.join(timeout=10)  # a process that escaped the kill may hold the pipe open
    return Completed(process.returncode, "".join(out), "".join(err), timed_out)


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    else:
        os.killpg(pid, signal.SIGKILL)
