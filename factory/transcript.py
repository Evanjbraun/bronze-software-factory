"""A running agent's transcript, written out as it grows.

Every few seconds the lines since the last write go out as a new numbered chunk,
`live/<n>.jsonl`, since object stores can't append. When the run ends the whole transcript is
written once more, compressed, as `transcript.jsonl.gz`. A write that fails is tried again
with the next chunk; the transcript is for watching, so it never stops the run.
"""

import gzip
import threading
from collections.abc import Callable

Put = Callable[[str, bytes], None]  # key, body


class LiveTranscript:
    def __init__(self, put: Put, every_s: float = 10.0, say: Callable[[str], None] = print):
        self.put, self.every_s, self.say = put, every_s, say
        self.lines: list[str] = []
        self.sent = 0  # lines already written in a chunk
        self.chunk = 0
        self._lock = threading.Lock()  # guards lines; held only to copy them
        self._writing = threading.Lock()  # one write at a time, in order
        self._stop = threading.Event()
        self._timer = threading.Thread(target=self._every, daemon=True)

    def __enter__(self) -> "LiveTranscript":
        self._timer.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def add(self, line: str) -> None:
        if line.strip():
            with self._lock:
                self.lines.append(line)

    def flush(self) -> None:
        with self._writing:
            with self._lock:
                fresh = self.lines[self.sent :]
            if not fresh:
                return
            body = "".join(line + "\n" for line in fresh).encode()
            try:
                self.put(f"live/{self.chunk:08d}.jsonl", body)
            except Exception as e:  # never stop the run over its transcript
                self.say(f"transcript chunk {self.chunk} not written: {e}")
                return
            self.sent += len(fresh)
            self.chunk += 1

    def close(self) -> None:
        self._stop.set()
        if self._timer.is_alive():
            self._timer.join()
        self.flush()
        with self._lock:
            whole = "".join(line + "\n" for line in self.lines).encode()
        if not whole:
            return
        try:
            self.put("transcript.jsonl.gz", gzip.compress(whole))
        except Exception as e:
            self.say(f"transcript not written: {e}")

    def _every(self) -> None:
        while not self._stop.wait(self.every_s):
            self.flush()
