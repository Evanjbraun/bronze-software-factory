"""A running agent's transcript: numbered chunks as it grows, then the whole of it."""

import gzip
import time

from factory.transcript import LiveTranscript


def test_chunks_hold_new_lines_and_the_end_writes_everything():
    written: dict[str, bytes] = {}
    live = LiveTranscript(lambda key, body: written.__setitem__(key, body), every_s=3600)
    live.add('{"n": 1}')
    live.add("   ")  # blank lines are dropped
    live.flush()
    live.flush()  # nothing new: no empty chunk
    live.add('{"n": 2}')
    live.add('{"n": 3}')
    live.close()
    assert written["live/00000000.jsonl"] == b'{"n": 1}\n'
    assert written["live/00000001.jsonl"] == b'{"n": 2}\n{"n": 3}\n'
    whole = gzip.decompress(written["transcript.jsonl.gz"])
    assert whole == b'{"n": 1}\n{"n": 2}\n{"n": 3}\n' and len(written) == 3


def test_a_failed_write_is_retried_with_the_next_chunk():
    written: dict[str, bytes] = {}
    failures = [RuntimeError("SlowDown")]

    def put(key: str, body: bytes) -> None:
        if failures:
            raise failures.pop()
        written[key] = body

    said: list[str] = []
    live = LiveTranscript(put, every_s=3600, say=said.append)
    live.add("a")
    live.flush()
    live.add("b")
    live.flush()
    assert written == {"live/00000000.jsonl": b"a\nb\n"} and "SlowDown" in said[0]


def test_the_timer_writes_chunks_while_the_run_goes_on():
    written: dict[str, bytes] = {}
    with LiveTranscript(lambda k, b: written.__setitem__(k, b), every_s=0.05) as live:
        live.add("a")
        for _ in range(100):
            if written:
                break
            time.sleep(0.05)
        assert written.get("live/00000000.jsonl") == b"a\n"
    assert "transcript.jsonl.gz" in written
