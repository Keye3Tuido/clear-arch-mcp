"""Register the cleararch MCP server in the user-level config of known agent clients.

This is the only client-specific code in the project, and it only edits config files:
the core and the MCP server do not depend on any client. Each entry below says where a
client keeps its MCP servers and in which format. Clients not listed here (or whose
config location changes) can be registered with ``cleararch install --config <file>``
in JSON ``mcpServers`` or Codex-style TOML format, or by hand (see docs/clients.md).

Every edit makes a timestamped backup first, writes atomically, and only replaces an
``cleararch`` entry that points at an cleararch launcher.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

NAME = "cleararch"


@dataclass(frozen=True)
class Client:
    key: str
    title: str
    config: Callable[[], Path]   # config file
    detect: Callable[[], Path]   # exists when the client is installed for this user
    fmt: str                     # "json" (mcpServers) or "toml" (mcp_servers tables)
    extra: tuple[tuple[str, str], ...] = ()


def _home() -> Path:
    return Path(os.environ.get("HOME") or Path.home())


def _appdata() -> Path:
    if sys.platform == "darwin":
        return _home() / "Library" / "Application Support"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", _home() / "AppData" / "Roaming"))
    return Path(os.environ.get("XDG_CONFIG_HOME", _home() / ".config"))


CLIENTS = [
    Client("claude-code", "Claude Code", lambda: _home() / ".claude.json", lambda: _home() / ".claude", "json",
           (("type", "stdio"),)),
    Client("codex", "Codex", lambda: _home() / ".codex" / "config.toml", lambda: _home() / ".codex", "toml"),
    Client("gemini", "Gemini CLI", lambda: _home() / ".gemini" / "settings.json", lambda: _home() / ".gemini", "json"),
    Client("cursor", "Cursor", lambda: _home() / ".cursor" / "mcp.json", lambda: _home() / ".cursor", "json"),
    Client("kiro", "Kiro", lambda: _home() / ".kiro" / "settings" / "mcp.json", lambda: _home() / ".kiro", "json"),
    Client("windsurf", "Windsurf", lambda: _home() / ".codeium" / "windsurf" / "mcp_config.json",
           lambda: _home() / ".codeium" / "windsurf", "json"),
    Client("claude-desktop", "Claude Desktop", lambda: _appdata() / "Claude" / "claude_desktop_config.json",
           lambda: _appdata() / "Claude", "json"),
]


class ClientError(RuntimeError):
    pass


def by_key(key: str) -> Client:
    for c in CLIENTS:
        if c.key == key:
            return c
    raise ClientError(f"unknown client {key!r}; known: {', '.join(c.key for c in CLIENTS)}")


def detected() -> list[Client]:
    return [c for c in CLIENTS if c.detect().exists()]


def _backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = path.with_name(f"{path.name}.cleararch-backup-{stamp}")
    shutil.copy2(path, dest)
    return dest


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _ours(entry: object, launcher: str) -> bool:
    if not isinstance(entry, dict):
        return False
    args = entry.get("args") or []
    return any(isinstance(a, str) and (a == launcher or a.endswith("cleararch-launcher.py")) for a in args)


# ---------------------------------------------------------------- JSON clients

def _load_json(path: Path) -> dict:
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ClientError(f"{path} is not valid JSON ({e}); not changed") from e
    if not isinstance(data, dict):
        raise ClientError(f"{path} does not hold a JSON object; not changed")
    return data


def register_json(path: Path, command: str, args: list[str], extra: dict | None = None) -> str:
    data = _load_json(path)
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ClientError(f"{path}: mcpServers is not an object; not changed")
    entry = {**(extra or {}), "command": command, "args": args}
    old = servers.get(NAME)
    if old == entry:
        return "unchanged"
    if old is not None and not _ours(old, args[-2] if len(args) >= 2 else ""):
        raise ClientError(f"{path} already has an {NAME!r} server that cleararch did not write; not changed")
    _backup(path)
    servers[NAME] = entry
    _write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return "updated" if old is not None else "added"


def unregister_json(path: Path, name: str = NAME, marker: str = "cleararch-launcher.py") -> str:
    if not path.exists():
        return "absent"
    data = _load_json(path)
    servers = data.get("mcpServers")
    entry = servers.get(name) if isinstance(servers, dict) else None
    if not (isinstance(entry, dict) and any(isinstance(a, str) and a.endswith(marker) for a in entry.get("args") or [])):
        return "absent"
    _backup(path)
    del servers[name]
    _write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return "removed"


# ---------------------------------------------------------------- TOML clients (Codex)

_HEADER = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")


def _split_toml(text: str, name: str = NAME) -> tuple[list[str], list[str]]:
    """(lines outside our tables, lines of our [mcp_servers.cleararch*] tables)."""
    keep, ours, inside = [], [], False
    for line in text.splitlines(keepends=True):
        m = _HEADER.match(line)
        if m:
            table = m.group(1).replace('"', "")
            inside = table == f"mcp_servers.{name}" or table.startswith(f"mcp_servers.{name}.")
        (ours if inside else keep).append(line)
    return keep, ours


def _toml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def register_toml(path: Path, command: str, args: list[str]) -> str:
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    keep, ours = _split_toml(text)
    block = (f"[mcp_servers.{NAME}]\ncommand = {_toml_str(command)}\n"
             f"args = [{', '.join(_toml_str(a) for a in args)}]\n")
    if ours and "cleararch-launcher.py" not in "".join(ours):
        raise ClientError(f"{path} already has [mcp_servers.{NAME}] that cleararch did not write; not changed")
    if "".join(ours).strip() == block.strip():
        return "unchanged"
    body = "".join(keep).rstrip("\n")
    new = (body + "\n\n" if body else "") + block
    _backup(path)
    _write(path, new)
    return "updated" if ours else "added"


def unregister_toml(path: Path, name: str = NAME, marker: str = "cleararch-launcher.py") -> str:
    if not path.exists():
        return "absent"
    keep, ours = _split_toml(path.read_text(encoding="utf-8"), name)
    if not ours or marker not in "".join(ours):
        return "absent"
    _backup(path)
    _write(path, "".join(keep).rstrip("\n") + "\n")
    return "removed"


# ---------------------------------------------------------------- dispatch

def register(client: Client, command: str, args: list[str]) -> str:
    if client.fmt == "toml":
        return register_toml(client.config(), command, args)
    return register_json(client.config(), command, args, dict(client.extra))


def unregister(client: Client) -> str:
    return unregister_toml(client.config()) if client.fmt == "toml" else unregister_json(client.config())


def register_file(path: Path, command: str, args: list[str]) -> str:
    return register_toml(path, command, args) if path.suffix == ".toml" else register_json(path, command, args)


# 0.1.0 registered the server as "archcheck" with archcheck-launcher.py; that name clashes
# with an unrelated PyPI project, so installs now remove those entries.
LEGACY = ("archcheck", "archcheck-launcher.py")


def remove_legacy(client: Client) -> str:
    name, marker = LEGACY
    if client.fmt == "toml":
        return unregister_toml(client.config(), name, marker)
    return unregister_json(client.config(), name, marker)
