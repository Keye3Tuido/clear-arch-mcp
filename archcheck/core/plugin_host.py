"""Discover language plugins and run them as subprocesses over a JSON protocol.

A plugin is a directory holding ``plugin.yml``. The core never imports plugin code: it
runs the declared ``extract`` (and optional ``checks``) command with the request on stdin
and reads one JSON document from stdout. See docs/plugins.md for the protocol.
"""
from __future__ import annotations

import fnmatch
import json
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from .model import Dep, External, Graph, Symbol, Violation
from .yamlsubset import YamlError, loads

API_VERSION = 1
DEFAULT_TIMEOUT = 60
PLUGIN_PATH_ENV = "ARCHCHECK_PLUGIN_PATH"


class PluginError(RuntimeError):
    pass


@dataclass(frozen=True)
class Plugin:
    name: str
    version: str
    directory: Path
    files: tuple[str, ...]
    detect: tuple[str, ...]
    extract: tuple[str, ...]
    checks: tuple[str, ...] | None

    def handles(self, path: str) -> bool:
        name = PurePosixPath(path).name
        return any(fnmatch.fnmatchcase(name, pat) for pat in self.files)

    def detected_in(self, root: Path) -> bool:
        return any(any(root.glob(pat)) for pat in self.detect)


def _command(raw: Any, directory: Path, what: str) -> tuple[str, ...]:
    if isinstance(raw, str):
        parts = shlex.split(raw)
    elif isinstance(raw, list) and raw and all(isinstance(x, str) for x in raw):
        parts = list(raw)
    else:
        raise PluginError(f"{directory}/plugin.yml: {what} must be a command string or list")
    first = parts[0]
    if first.startswith("./") or first.startswith("../"):
        target = (directory / first).resolve()
        if directory.resolve() not in target.parents:
            raise PluginError(f"{directory}/plugin.yml: {what} must stay inside the plugin directory")
        if target.suffix == ".py":
            parts = [sys.executable, "-I", str(target), *parts[1:]]
        else:
            parts[0] = str(target)
    return tuple(parts)


def load_plugin(directory: Path) -> Plugin:
    manifest = directory / "plugin.yml"
    try:
        data = loads(manifest.read_text(encoding="utf-8"))
    except (OSError, YamlError) as e:
        raise PluginError(f"{manifest}: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        raise PluginError(f"{manifest}: name is required")
    if data.get("api") != API_VERSION:
        raise PluginError(f"{manifest}: api {data.get('api')!r} is not supported (core speaks {API_VERSION})")
    files = data.get("files") or []
    if not isinstance(files, list) or not files:
        raise PluginError(f"{manifest}: files must list at least one pattern")
    return Plugin(
        name=data["name"], version=str(data.get("version", "0")), directory=directory,
        files=tuple(map(str, files)), detect=tuple(map(str, data.get("detect") or [])),
        extract=_command(data.get("extract"), directory, "extract"),
        checks=_command(data["checks"], directory, "checks") if data.get("checks") else None)


def search_path() -> list[Path]:
    """Plugin directories: ARCHCHECK_PLUGIN_PATH entries first, then the bundled plugins."""
    paths = [Path(p) for p in os.environ.get(PLUGIN_PATH_ENV, "").split(os.pathsep) if p]
    bundled = Path(__file__).resolve().parent.parent / "plugins" / "languages"
    return [*paths, bundled]


def discover(paths: list[Path] | None = None) -> dict[str, Plugin]:
    found: dict[str, Plugin] = {}
    for base in paths if paths is not None else search_path():
        if not base.is_dir():
            continue
        for d in sorted(p for p in base.iterdir() if (p / "plugin.yml").is_file()):
            plugin = load_plugin(d)
            found.setdefault(plugin.name, plugin)  # earlier search path entries win
    return found


def select(available: dict[str, Plugin], root: Path, languages: list[str]) -> list[Plugin]:
    if languages:
        missing = [n for n in languages if n not in available]
        if missing:
            raise PluginError(f"no plugin installed for: {', '.join(missing)}")
        return [available[n] for n in languages]
    return [p for _, p in sorted(available.items()) if p.detected_in(root)]


def _run(cmd: tuple[str, ...], request: dict, timeout: int) -> Any:
    try:
        proc = subprocess.run(list(cmd), input=json.dumps(request), capture_output=True,
                              text=True, timeout=timeout, check=False)
    except FileNotFoundError as e:
        raise PluginError(f"cannot run {cmd[0]}: {e}") from e
    except subprocess.TimeoutExpired as e:
        raise PluginError(f"{cmd[0]} timed out after {timeout}s") from e
    if proc.returncode != 0:
        raise PluginError(f"{cmd[0]} exited with {proc.returncode}: {proc.stderr.strip()[:500]}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise PluginError(f"{cmd[0]} printed invalid JSON: {e}") from e


def _rel(root: Path, path: Any, what: str) -> str:
    if not isinstance(path, str) or not path:
        raise PluginError(f"plugin output: {what} must be a non-empty string")
    p = PurePosixPath(path.replace("\\", "/"))
    if p.is_absolute():
        try:
            p = PurePosixPath(Path(path).resolve().relative_to(root.resolve()).as_posix())
        except ValueError as e:
            raise PluginError(f"plugin output: {what} {path!r} is outside the project") from e
    if ".." in p.parts:
        raise PluginError(f"plugin output: {what} {path!r} escapes the project")
    return str(p)


def parse_graph(root: Path, data: Any) -> Graph:
    """Validate extract output and convert it to a Graph. Rejects anything malformed."""
    if not isinstance(data, dict) or data.get("api") != API_VERSION:
        raise PluginError(f"plugin output must be an object with api {API_VERSION}")
    g = Graph()
    for f in data.get("files", []):
        g.files.add(_rel(root, f.get("path") if isinstance(f, dict) else f, "files[].path"))
    for d in data.get("deps", []):
        g.deps.append(Dep(_rel(root, d.get("from"), "deps[].from"), _rel(root, d.get("to"), "deps[].to"),
                          int(d.get("line", 0)), str(d.get("kind", "import"))))
    for s in data.get("symbols", []):
        g.symbols.append(Symbol(_rel(root, s.get("file"), "symbols[].file"), str(s.get("name", "")),
                                bool(s.get("abstract", False))))
    for e in data.get("external", []):
        g.external.append(External(_rel(root, e.get("from"), "external[].from"), str(e.get("name", "")),
                                   int(e.get("line", 0))))
    return g


def parse_checks(root: Path, data: Any) -> list[Violation]:
    if not isinstance(data, list):
        raise PluginError("checks output must be a JSON array")
    out = []
    for v in data:
        if not isinstance(v, dict) or not isinstance(v.get("rule"), str) or not v.get("message"):
            raise PluginError("each checks item needs rule and message")
        sev = v.get("severity", "blocking")
        if sev not in ("blocking", "warning"):
            raise PluginError(f"checks item severity must be blocking or warning: {sev!r}")
        out.append(Violation(v["rule"], _rel(root, v.get("file"), "checks[].file"), int(v.get("line", 0)),
                             str(v.get("subject", v["message"])), str(v["message"]), str(v.get("fix", "")), sev))
    return out


def extract(plugin: Plugin, root: Path, files: list[str] | None, timeout: int = DEFAULT_TIMEOUT) -> Graph:
    request = {"api": API_VERSION, "root": str(root.resolve()),
               "files": None if files is None else [f for f in files if plugin.handles(f)]}
    if files is not None and not request["files"]:
        return Graph()
    return parse_graph(root, _run(plugin.extract, request, timeout))


def checks(plugin: Plugin, root: Path, files: list[str] | None, config: dict,
           timeout: int = DEFAULT_TIMEOUT) -> list[Violation]:
    if plugin.checks is None:
        return []
    request = {"api": API_VERSION, "root": str(root.resolve()), "config": config,
               "files": None if files is None else [f for f in files if plugin.handles(f)]}
    if files is not None and not request["files"]:
        return []
    return parse_checks(root, _run(plugin.checks, request, timeout))
