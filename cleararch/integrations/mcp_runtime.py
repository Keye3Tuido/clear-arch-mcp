"""Keep the client's stdio transport open while replacing an installed MCP server.

Only the supervisor owns the host pipes. A candidate gets the session handshake,
never a replay of tool calls. One event loop serializes routing and activation.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import __version__, updates

_START_TIMEOUT = 30
_READY = b"cleararch-worker-ready\n"
_WORKER = """import sys
if sys.path and not sys.path[0]:
    sys.path.pop(0)
sys.path.insert(0, sys.argv[1])
from cleararch.integrations.mcp_server import build, __version__
if __version__ != sys.argv[2]:
    raise RuntimeError('installed MCP version mismatch')
server = build()
sys.stdout.buffer.write(b'cleararch-worker-ready\\n')
sys.stdout.buffer.flush()
server.run('stdio')
"""


def _read(stream, owner, events):
    try:
        with stream:
            for line in stream:
                events.put((owner, line))
    finally:
        events.put((owner, None))


def _start(home: Path, version: str, events):
    updates.parse_version(version)
    versions = (home / "versions").resolve()
    path = (versions / version).resolve()
    if path.parent != versions or not (path / "cleararch/__init__.py").is_file():
        raise updates.UpdateError(f"missing MCP version {version}")
    proc = subprocess.Popen([sys.executable, "-c", _WORKER, str(path), version],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    threading.Thread(target=_read, args=(proc.stdout, proc, events), daemon=True).start()
    return proc


def _close(proc):
    if proc is None:
        return
    try:
        proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _send(proc, line):
    proc.stdin.write(line)
    proc.stdin.flush()


def _message(line):
    try:
        data = json.loads(line)
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}  # let the SDK respond to malformed input


def _with_note(message, note):
    result = message.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("content"), list):
        return None
    content = result["content"]
    if content and content[0].get("type") == "text":
        content[0]["text"] += "\n" + note
    else:
        content.append({"type": "text", "text": note})
    data = result.get("structuredContent")
    if isinstance(data, dict) and isinstance(data.get("notes"), list):
        data["notes"].append(note)
    return json.dumps(message, ensure_ascii=False).encode() + b"\n"


class Supervisor:
    def __init__(self, home: Path, output):
        self.home = home
        self.output = output
        self.events: queue.Queue = queue.Queue(maxsize=256)
        self.version = __version__
        self.active = None
        self.candidate = None
        self.target = ""
        self.pending: dict = {}
        self.initialize: bytes | None = None
        self.initialized: bytes | None = None
        self.discover: bytes | None = None
        self.probing = False
        self.ready = False
        self.deadline = 0.0
        self.next_check = 0.0
        self.next_local = 0.0
        self.note = ""
        self.announcement = ""

    def _check(self):
        try:
            result = updates.check(self.home, stage_only=True)
        except Exception as exc:
            result = {"status": "error", "error": str(exc)}
        self.events.put(("check", result))

    def _failure(self, reason):
        note = f"cleararch update failed: {reason}. Keeping {self.version}; will retry."
        if note != self.note:
            print(note, file=sys.stderr, flush=True)
        self.note = note
        self.next_local = self.next_check = time.monotonic() + updates.RETRY_SECONDS
        if self.candidate:
            threading.Thread(target=_close, args=(self.candidate,), daemon=True).start()
            self.candidate = None
        self.ready = False

    def _prepare(self, target):
        if not target or self.candidate or updates.parse_version(target) <= updates.parse_version(self.version):
            return
        self.candidate = _start(self.home, target, self.events)
        self.target = target
        self.deadline = time.monotonic() + _START_TIMEOUT
        self.probing = False
        self.ready = False

    def _tick(self):
        now = time.monotonic()
        if self.candidate:
            if not self.ready and now >= self.deadline:
                self._failure("replacement MCP server did not start in time")
            return
        if now >= self.next_local:
            self.next_local = now + 2
            if updates.settings(self.home).get("auto"):
                self._prepare(updates.current_version(self.home))
        if not self.candidate and now >= self.next_check:
            self.next_check = float("inf")
            threading.Thread(target=self._check, daemon=True).start()

    def _checked(self, result):
        if self.candidate:
            # Another session completed its installation while our check was running.
            self.next_check = time.monotonic() + updates.THROTTLE_SECONDS
            return
        if result["status"] == "error":
            self._failure(result["error"])
            return
        delay = result.get("retry_after", updates.THROTTLE_SECONDS)
        if result.get("errors"):
            delay = updates.RETRY_SECONDS
        self.next_check = time.monotonic() + max(1, delay)
        if result["status"] == "staged":
            self._prepare(result["latest"])
        else:
            self.note = updates.summary({**result, "current": self.version}) or ""

    def _request(self, line):
        message = _message(line)
        method = message.get("method")
        if method == "server/discover":
            self.discover = line
        elif method == "initialize" and "id" in message:
            self.initialize = line
        elif method == "notifications/initialized":
            self.initialized = line
        if method and isinstance(message.get("id"), (str, int)):
            self.pending[message["id"]] = method
        _send(self.active, line)

    def _reply(self, line):
        if line == _READY:
            return
        message = _message(line)
        if isinstance(message.get("id"), (str, int)) and "method" not in message:
            method = self.pending.pop(message["id"], None)
            if method == "tools/call" and (self.note or self.announcement):
                annotated = _with_note(message, self.note or self.announcement)
                if annotated:
                    line = annotated
                    if not self.note:
                        self.announcement = ""
        self.output.write(line)
        self.output.flush()

    def _candidate_reply(self, line):
        if not line:
            self._failure("replacement MCP server exited during startup")
        elif line == _READY:
            if self.initialize:
                _send(self.candidate, self.initialize)
            elif self.discover:
                _send(self.candidate, self.discover)
            else:
                self.ready = True  # no negotiated session yet
        elif not self.ready:
            message = _message(line)
            if self.probing:
                if message.get("id") != "cleararch-health":
                    return
                if not message.get("result", {}).get("tools"):
                    self._failure("replacement MCP tool discovery failed")
                    return
                self.ready = True
            elif self.initialize:
                if message.get("id") != _message(self.initialize)["id"]:
                    return
                if message.get("result", {}).get("serverInfo", {}).get("version") != self.target:
                    self._failure("replacement MCP handshake failed")
                    return
                self.probing = True
                _send(self.candidate, b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
                _send(self.candidate, b'{"jsonrpc":"2.0","method":"tools/list","id":"cleararch-health"}\n')
            elif self.discover and message.get("id") == _message(self.discover).get("id"):
                if not message.get("result"):
                    self._failure("replacement MCP discovery failed")
                    return
                self.ready = True

    def _switch(self):
        if not self.ready or self.pending or (self.initialize and not self.initialized):
            return
        if self.candidate.poll() is not None:
            raise updates.UpdateError("replacement MCP server exited")
        updates.activate(self.home, self.target)
        previous, self.active = self.active, self.candidate
        self.version, self.candidate, self.ready = self.target, None, False
        self.next_check = time.monotonic() + updates.THROTTLE_SECONDS
        self.note = ""
        self.announcement = f"cleararch MCP automatically restarted on {self.version}."
        threading.Thread(target=_close, args=(previous,), daemon=True).start()

    def run(self) -> int:
        self.active = _start(self.home, self.version, self.events)
        # A private duplicate lets the reader stop on EOF without owning Python's stdin lock.
        threading.Thread(target=_read, args=(os.fdopen(os.dup(0), "rb"), "host", self.events),
                         daemon=True).start()
        try:
            while True:
                try:
                    self._tick()
                    owner, data = self.events.get(timeout=1)
                except queue.Empty:
                    continue
                except (OSError, updates.UpdateError) as exc:
                    self._failure(exc)
                    continue
                if owner == "host":
                    if data is None:
                        return 0
                    self._request(data)
                elif owner is self.active:
                    if data is None:
                        return self.active.wait() or 1
                    self._reply(data)
                try:
                    if owner == "check":
                        self._checked(data)
                    elif owner is self.candidate:
                        self._candidate_reply(data)
                    self._switch()
                except (OSError, updates.UpdateError) as exc:
                    self._failure(exc)
        finally:
            _close(self.candidate)
            _close(self.active)
