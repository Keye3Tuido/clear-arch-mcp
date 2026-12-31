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
    guidance: Callable[[], Path] | None = None  # user-level instructions file the agent always reads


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
           (("type", "stdio"),), lambda: _home() / ".claude" / "CLAUDE.md"),
    Client("codex", "Codex", lambda: _home() / ".codex" / "config.toml", lambda: _home() / ".codex", "toml",
           (), lambda: _home() / ".codex" / "AGENTS.md"),
    Client("gemini", "Gemini CLI", lambda: _home() / ".gemini" / "settings.json", lambda: _home() / ".gemini", "json",
           (), lambda: _home() / ".gemini" / "GEMINI.md"),
    Client("cursor", "Cursor", lambda: _home() / ".cursor" / "mcp.json", lambda: _home() / ".cursor", "json"),
    Client("kiro", "Kiro", lambda: _home() / ".kiro" / "settings" / "mcp.json", lambda: _home() / ".kiro", "json",
           (), lambda: _home() / ".kiro" / "steering" / "cleararch.md"),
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


def unregister_json(path: Path) -> str:
    if not path.exists():
        return "absent"
    data = _load_json(path)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or not _ours(servers.get(NAME), ""):
        return "absent"
    _backup(path)
    del servers[NAME]
    _write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return "removed"


# ---------------------------------------------------------------- TOML clients (Codex)

_HEADER = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")


def _split_toml(text: str) -> tuple[list[str], list[str]]:
    """(lines outside our tables, lines of our [mcp_servers.cleararch*] tables)."""
    keep: list[str] = []
    ours: list[str] = []
    inside = False
    for line in text.splitlines(keepends=True):
        m = _HEADER.match(line)
        if m:
            table = m.group(1).replace('"', "")
            inside = table == f"mcp_servers.{NAME}" or table.startswith(f"mcp_servers.{NAME}.")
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


def unregister_toml(path: Path) -> str:
    if not path.exists():
        return "absent"
    keep, ours = _split_toml(path.read_text(encoding="utf-8"))
    if not ours or "cleararch-launcher.py" not in "".join(ours):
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



# ---------------------------------------------------------------- user-level guidance

BEGIN, END = "<!-- cleararch:begin -->", "<!-- cleararch:end -->"
GUIDANCE = Path(__file__).resolve().parent.parent / "templates" / "global-guidance.md"


def write_guidance(path: Path, *, expected: str | None = None) -> str:
    """Add or replace the marked cleararch section; the rest of the file is kept."""
    section = GUIDANCE.read_text(encoding="utf-8").strip()
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if text.count(BEGIN) != text.count(END) or text.count(BEGIN) > 1:
        raise ClientError(f"{path} has broken cleararch markers; not changed")
    if expected is not None and expected not in text:
        return "unchanged"
    if BEGIN in text:
        a, b = text.index(BEGIN), text.index(END) + len(END)
        new = text[:a] + section + text[b:]
    else:
        new = (text.rstrip("\n") + "\n\n" if text.strip() else "") + section + "\n"
    if new == text:
        return "unchanged"
    _backup(path)
    _write(path, new)
    return "updated" if BEGIN in text else "added"


def remove_guidance(path: Path) -> str:
    if not path.exists():
        return "absent"
    text = path.read_text(encoding="utf-8")
    if BEGIN not in text or END not in text:
        return "absent"
    a, b = text.index(BEGIN), text.index(END) + len(END)
    rest = (text[:a].rstrip("\n") + "\n\n" + text[b:].lstrip("\n")).strip("\n")
    _backup(path)
    if not rest.strip():
        path.unlink()  # the file held only our section
        return "removed file"
    _write(path, rest + "\n")
    return "removed"


def _registered_launcher(client: Client, config: Path, launcher: str) -> bool:
    if client.fmt == "toml":
        _, section = _split_toml(config.read_text(encoding="utf-8"))
        args = f'args = [{_toml_str(launcher)}, "mcp"]'
        return any(line.strip() == args for line in section)
    servers = _load_json(config).get("mcpServers")
    entry = servers.get(NAME) if isinstance(servers, dict) else None
    return isinstance(entry, dict) and entry.get("args") == [launcher, "mcp"]


def refresh_managed_guidance(home: Path) -> list[str]:
    """Upgrade only a stock section belonging to this install. Never recreate an opt-out."""
    launcher = str(home / "cleararch-launcher.py")
    current = GUIDANCE.read_text(encoding="utf-8").strip()
    previous = set()
    for template in (home / "versions").glob("*/cleararch/templates/global-guidance.md"):
        if not template.parent.parent.parent.name.startswith("."):
            previous.add(template.read_text(encoding="utf-8").strip())
    previous.discard(current)
    notes = []
    if not previous:
        return notes
    for client in detected():
        if not client.guidance:
            continue
        path = client.guidance()
        config = client.config()
        if not path.is_file() or path.is_symlink() or not config.is_file():
            continue
        try:
            if not _registered_launcher(client, config, launcher):
                continue
            text = path.read_text(encoding="utf-8")
            if text.count(BEGIN) != 1 or text.count(END) != 1:
                continue
            section = text[text.index(BEGIN):text.index(END) + len(END)]
            if section in previous and write_guidance(path, expected=section) == "updated":
                notes.append(f"{client.title} ClearArch guidance updated. Start a new session to load it.")
        except (ClientError, OSError, UnicodeError) as exc:
            notes.append(f"{client.title} guidance not updated: {exc}")
    return notes
