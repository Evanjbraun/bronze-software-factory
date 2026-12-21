"""Run a process with a deadline, and kill its whole tree when the deadline passes."""

import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO

DRAIN_S = 10  # how long to wait for the rest of the output once the process has ended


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
    output as it's written, without its line ending.

    The deadline holds even when the process never reads its input, or leaves something
    behind that keeps its output open: threads do the writing and reading, and the run
    waits only on the process itself."""
    windows = os.name == "nt"
    # Not `with Popen`: closing a pipe that an escaped process still holds would wait on it.
    process = subprocess.Popen(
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
    )
    feed, stdout, stderr = process.stdin, process.stdout, process.stderr
    assert feed is not None and stdout is not None and stderr is not None
    out: list[str] = []
    err: list[str] = []

    def pump(stream: IO[str], into: list[str], each: Callable[[str], None] | None) -> None:
        for line in stream:
            into.append(line)
            if each is not None:
                each(line.rstrip("\r\n"))

    def write() -> None:
        # It may exit, or be killed, before reading everything; its exit says why.
        with suppress(OSError, ValueError):
            feed.write(stdin)
        with suppress(OSError, ValueError):
            feed.close()

    readers = [
        threading.Thread(target=pump, args=(stdout, out, on_line), daemon=True),
        threading.Thread(target=pump, args=(stderr, err, None), daemon=True),
    ]
    for thread in (*readers, threading.Thread(target=write, daemon=True)):
        thread.start()
    timed_out = False
    try:
        process.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _kill_tree(process.pid)
        process.wait()
        timed_out = True
    drained = time.monotonic() + DRAIN_S
    for reader, stream in zip(readers, (stdout, stderr), strict=True):
        # Something it left running, or that escaped the kill, may hold the pipe open.
        reader.join(timeout=max(0.0, drained - time.monotonic()))
        if not reader.is_alive():
            stream.close()
    return Completed(process.returncode, "".join(out), "".join(err), timed_out)


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    else:
        os.killpg(pid, signal.SIGKILL)
