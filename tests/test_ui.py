"""The control center's server and its demo feed."""

import http.client
import json
import socket
import threading
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer

import pytest

from factory.feed import Control, Folder, read_control, read_log, read_status, write_control
from factory.model import State
from factory.ui.demo import Demo
from factory.ui.server import Api, handler_for

NOW = datetime.now(UTC).replace(second=0, microsecond=0)  # the API reads back from today


@pytest.fixture(scope="module")
def demo_feed(tmp_path_factory) -> Folder:
    feed = Folder(tmp_path_factory.mktemp("feed"))
    Demo(feed).history(NOW, days=4)
    return feed


def test_the_demo_drives_the_real_rules_into_every_state_the_ui_shows(demo_feed):
    status = read_status(demo_feed)
    assert status is not None and status.at == NOW
    states = {t.task.state for t in status.tasks}
    for shown in (
        State.AWAITING_APPROVAL,
        State.NEEDS_DECISION,
        State.BLOCKED,
        State.FAILED,
        State.RUNNING,
    ):
        assert shown in states
    log = read_log(demo_feed)
    assert {e.event.kind for e in log} >= {"contract_approved", "run_finished", "merged"}
    assert any(e.run and e.run.finished_at for e in log)
    assert demo_feed.read("prompts.json") and demo_feed.keys("live/")


def test_the_api_reads_the_feed_and_writes_only_the_stop_switch(demo_feed):
    api = Api(demo_feed, lambda: "maintainer", {"demo": True})
    status = api.status()
    assert status["status"]["tasks"] and status["control"]["stopped"] is False
    assert any(status["meta"]["activity"].values())
    assert api.events(10_000)  # clamped to what the server keeps
    job = next(iter(status["meta"]["activity"]))
    assert api.transcript(job)[0]["type"] == "system"
    with pytest.raises(ValueError):
        api.transcript("../status.json")
    with pytest.raises(ValueError):
        api.control({"stopped": "yes"})
    api.control({"stopped": True, "reason": "reviewing costs"})
    assert read_control(demo_feed).by == "maintainer"
    write_control(demo_feed, Control())


@pytest.fixture
def server(tmp_path):
    feed = Folder(tmp_path)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    httpd = ThreadingHTTPServer(
        ("127.0.0.1", port), handler_for(Api(feed, lambda: "maintainer", {}), port)
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield feed, port
    httpd.shutdown()
    httpd.server_close()


def call(port: int, method: str, path: str, host: str = "", body: bytes = b"", **headers):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body, {"Host": host or f"127.0.0.1:{port}", **headers})
    res = conn.getresponse()
    return res.status, res.read(), res


def test_the_server_answers_only_its_own_name_and_writes_only_from_its_page(server):
    feed, port = server
    status, page, res = call(port, "GET", "/")
    assert status == 200 and b"Bronze Software Factory" in page
    assert "script-src 'self'" in res.getheader("Content-Security-Policy")
    assert call(port, "GET", "/api/status", host=f"rebound.example:{port}")[0] == 403
    assert call(port, "GET", "/static/../server.py")[0] == 404
    stop = json.dumps({"stopped": True}).encode()
    assert call(port, "POST", "/api/control", body=stop)[0] == 403  # no page header
    foreign = {"X-Factory-UI": "1", "Origin": "https://example.com"}
    assert call(port, "POST", "/api/control", body=stop, **foreign)[0] == 403
    ours = {"X-Factory-UI": "1", "Origin": f"http://127.0.0.1:{port}"}
    assert call(port, "POST", "/api/control", body=stop, **ours)[0] == 200
    assert read_control(feed).stopped


def test_a_cut_off_transcript_line_doesnt_hide_the_rest(tmp_path):
    feed = Folder(tmp_path / "feed")
    Demo(feed).history(NOW, days=1)
    api = Api(feed, lambda: "maintainer", {})
    job = next(iter(api.status()["meta"]["activity"]))
    last = feed.keys(f"live/{job}/")[-1]
    whole = feed.read(last) or b""
    feed.write(
        last, whole + b'{"type": "assistant", "message": {"content": "plain"}}\n{"type": "ass'
    )
    assert api.status()["meta"]["activity"][job]  # the last whole line still says what it did
    assert all(isinstance(line, dict) for line in api.transcript(job))
