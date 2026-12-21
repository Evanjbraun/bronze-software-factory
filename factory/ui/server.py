"""`factory ui`: the control center, served on this machine only.

A small HTTP server: the page and its scripts from `static/`, and a JSON API that reads the
feed through the same storage interface as everything else, so the UI never talks to a cloud
service itself. It binds to 127.0.0.1, answers only requests addressed to it by that name,
and takes a write (Stop or Resume) only from its own page.
"""

import gzip
import json
import mimetypes
import re
import threading
import webbrowser
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from factory.feed import (
    PROMPTS,
    Control,
    Storage,
    read_control,
    read_day_folded,
    write_control,
)

STATIC = Path(__file__).parent / "static"
MAX_DAYS = 90
# Live transcript chunks kept in memory: written once, in all but a retried write, and the
# finished run's whole transcript replaces them.
MAX_CHUNKS = 20_000
SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,200}$")
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "connect-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
        "form-action 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
}


class Api:
    """What the page asks for, read from the feed. Finished days of the log are cached."""

    def __init__(self, feed: Storage, who: Callable[[], str], meta: dict[str, Any]):
        self.feed, self.who, self.meta = feed, who, meta
        self._days: dict[str, list[Any]] = {}
        self._chunks: dict[str, list[Any]] = {}
        self._lock = threading.Lock()

    def status(self) -> dict[str, Any]:
        raw = self.feed.read("status.json")
        status = json.loads(raw) if raw else None
        return {
            "meta": {**self.meta, "now": _now().isoformat(), "activity": self._activity(status)},
            "status": status,
            "control": read_control(self.feed).model_dump(mode="json"),
        }

    def _activity(self, status: dict[str, Any] | None) -> dict[str, str]:
        """The latest thing each working agent did, from its live transcript."""
        out: dict[str, str] = {}
        for task in (status or {}).get("tasks", []):
            for job in task.get("jobs", []):
                if job.get("kind") not in ("builder", "reviewer") or not SAFE_ID.match(job["id"]):
                    continue
                keys = self.feed.keys(f"live/{job['id']}/")
                lines = _lines(self.feed.read(keys[-1]) or b"") if keys else []
                if doing := _latest(lines):
                    out[job["id"]] = doing
        return out

    def events(self, days: int) -> list[Any]:
        today = _now().date()
        out: list[Any] = []
        for back in range(min(max(days, 1), MAX_DAYS) - 1, -1, -1):
            day = (today - timedelta(days=back)).isoformat()
            with self._lock:
                cached = self._days.get(day)
            if cached is None:
                data, folded = read_day_folded(self.feed, day)
                cached = _lines(data)
                # A folded day never changes. Until it's folded, yesterday may still gain a
                # run file the dispatcher wrote by its own clock; older days are done.
                if folded or back >= 2:
                    with self._lock:
                        self._days[day] = cached
            out += cached
        return out

    def transcript(self, job: str) -> list[Any]:
        if not SAFE_ID.match(job):
            raise ValueError("bad job id")
        whole = self.feed.read(f"transcripts/{job}.jsonl.gz")
        if whole:
            return _lines(gzip.decompress(whole))
        out: list[Any] = []
        for key in self.feed.keys(f"live/{job}/"):
            with self._lock:
                lines = self._chunks.get(key)
            if lines is None:
                data = self.feed.read(key)
                if data is None:
                    continue
                lines = _lines(data)
                with self._lock:
                    if len(self._chunks) >= MAX_CHUNKS:
                        self._chunks.clear()
                    self._chunks[key] = lines
            out += lines
        return out

    def prompts(self) -> Any:
        raw = self.feed.read(PROMPTS)
        return json.loads(raw) if raw else None

    def control(self, body: dict[str, Any]) -> dict[str, Any]:
        stopped = body.get("stopped")
        if not isinstance(stopped, bool):
            raise ValueError("'stopped' must be true or false")
        reason = str(body.get("reason", ""))[:500] if stopped else ""
        control = Control(stopped=stopped, by=self.who(), at=_now(), reason=reason)
        write_control(self.feed, control)
        return control.model_dump(mode="json")


def _lines(data: bytes) -> list[Any]:
    """Each line that is a JSON object. A process killed mid-write leaves half a line, and
    a harness may print a warning that isn't JSON; neither should hide the rest."""
    out = []
    for line in data.splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            out.append(value)
    return out


def _latest(lines: list[Any]) -> str:
    for line in reversed(lines):
        message = line.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        for part in reversed(content if isinstance(content, list) else []):
            if not isinstance(part, dict):
                continue
            if part.get("type") == "tool_use":
                args = part.get("input")
                args = args if isinstance(args, dict) else {}
                arg = args.get("command") or args.get("file_path") or args.get("pattern") or ""
                return f"{part.get('name', '')} {arg}"[:120]
            if part.get("type") == "text":
                return str(part.get("text", ""))[:120]
    return ""


def _now() -> datetime:
    return datetime.now(UTC)


def handler_for(api: Api, port: int) -> type[BaseHTTPRequestHandler]:
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "factory-ui"

        def do_GET(self) -> None:
            if not self._trusted_host():
                return
            url = urlparse(self.path)
            query = parse_qs(url.query)
            try:
                match url.path:
                    case "/" | "/index.html":
                        self._file(STATIC / "index.html")
                    case "/api/status":
                        self._json(api.status())
                    case "/api/events":
                        self._json(api.events(int(query.get("days", ["30"])[0])))
                    case "/api/transcript":
                        self._json(api.transcript(query.get("job", [""])[0]))
                    case "/api/prompts":
                        self._json(api.prompts())
                    case path if path.startswith("/static/"):
                        self._file(STATIC / path.removeprefix("/static/"))
                    case _:
                        self._error(404, "not found")
            except ValueError as e:
                self._error(400, str(e))
            except Exception as e:  # the feed unreachable or holding something unexpected
                self._error(500, f"{type(e).__name__}: {e}")

        def do_POST(self) -> None:
            if not self._trusted_host():
                return
            # A page elsewhere can't send this header to us without a CORS preflight we refuse.
            origin = self.headers.get("Origin")
            if self.headers.get("X-Factory-UI") != "1" or (
                origin and origin not in {f"http://{h}" for h in hosts}
            ):
                self._error(403, "writes come only from the factory's own page")
                return
            if urlparse(self.path).path != "/api/control":
                self._error(404, "not found")
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > 10_000:
                self._error(413, "too large")
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                self._json(api.control(body if isinstance(body, dict) else {}))
            except ValueError as e:
                self._error(400, str(e))
            except Exception as e:
                self._error(500, f"{type(e).__name__}: {e}")

        def log_message(self, format: str, *args: Any) -> None:
            pass  # quiet; errors reach the page

        def _trusted_host(self) -> bool:
            # Refusing other Host names stops a website from reaching us by DNS rebinding.
            if self.headers.get("Host") in hosts:
                return True
            self._error(403, "unexpected host")
            return False

        def _file(self, path: Path) -> None:
            path = path.resolve()
            if not path.is_relative_to(STATIC.resolve()) or not path.is_file():
                self._error(404, "not found")
                return
            kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            if path.suffix == ".js":
                kind = "text/javascript"
            self._send(200, path.read_bytes(), kind, cache=path.suffix in (".woff2", ".svg"))

        def _json(self, value: Any) -> None:
            self._send(200, json.dumps(value).encode(), "application/json")

        def _error(self, code: int, message: str) -> None:
            self._send(code, json.dumps({"error": message}).encode(), "application/json")

        def _send(self, code: int, body: bytes, kind: str, cache: bool = False) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
            for name, value in HEADERS.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

    return Handler


def serve(api: Api, port: int, open_browser: bool = True) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), handler_for(api, port))
    url = f"http://127.0.0.1:{port}/"
    print(f"Bronze Software Factory UI at {url}  (Ctrl+C to stop)", flush=True)
    if open_browser:
        threading.Timer(0.8, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
