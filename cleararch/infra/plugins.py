"""Discover language plugins and run them as subprocesses over a JSON protocol.

A plugin is a directory holding ``plugin.yml``. The core never imports plugin code: it
runs the declared ``extract`` (and optional ``checks``) command with the request on stdin
and reads one JSON document from stdout. See docs/plugins.md for the protocol.
"""
from __future__ import annotations

import fnmatch
import json
import shlex
import subprocess
import sys
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Any

from cleararch.core.graph import Graph
from cleararch.core.ports import PluginError, Resolution
from cleararch.core.yamlsubset import YamlError, loads
from cleararch.domain.model import Violation

from . import storage
from .plugin_paths import (BUNDLED, PLUGIN_PATH_ENV as PLUGIN_PATH_ENV,
                           project_notes as project_notes, search_path as search_path)
from .plugin_results import API_VERSION, parse_checks, parse_graph, parse_resolutions

DEFAULT_TIMEOUT = 60


@dataclass(frozen=True)
class Plugin:
    name: str
    version: str
    directory: Path
    files: tuple[str, ...]
    detect: tuple[str, ...]
    extract: tuple[str, ...]
    checks: tuple[str, ...] | None
    resolve: tuple[str, ...] | None = None
    priority: int = 0  # higher claims shared file patterns (such as *.h) first

    def handles(self, path: str) -> bool:
        name = PurePosixPath(path).name
        return any(fnmatch.fnmatchcase(name, pat) for pat in self.files)

    def detected_in(self, root: Path, files: list[str]) -> bool:
        return any(self.handles(f) for f in files) or any(any(root.glob(p)) for p in self.detect)


def _command(raw: Any, directory: Path, what: str) -> tuple[str, ...]:
    if isinstance(raw, str):
        try:
            parts = shlex.split(raw)
        except ValueError as exc:
            raise PluginError(f"{directory}/plugin.yml: invalid {what}: {exc}") from exc
    elif isinstance(raw, list) and raw and all(isinstance(x, str) for x in raw):
        parts = list(raw)
    else:
        raise PluginError(f"{directory}/plugin.yml: {what} must be a command string or list")
    if not parts or not parts[0]:
        raise PluginError(f"{directory}/plugin.yml: empty {what} command")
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
    except (OSError, UnicodeError, YamlError) as e:
        raise PluginError(f"{manifest}: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        raise PluginError(f"{manifest}: name is required")
    if data.get("api") != API_VERSION:
        raise PluginError(f"{manifest}: api {data.get('api')!r} is not supported (core speaks {API_VERSION})")
    files = data.get("files") or []
    if not isinstance(files, list) or not files:
        raise PluginError(f"{manifest}: files must list at least one pattern")
    try:
        priority = int(data.get("priority", 0))
    except (TypeError, ValueError) as exc:
        raise PluginError(f"{manifest}: priority must be an integer") from exc
    return Plugin(
        name=data["name"], version=str(data.get("version", "0")), directory=directory,
        files=tuple(map(str, files)), detect=tuple(map(str, data.get("detect") or [])),
        extract=_command(data.get("extract"), directory, "extract"),
        checks=_command(data["checks"], directory, "checks") if data.get("checks") else None,
        resolve=_command(data["resolve"], directory, "resolve") if data.get("resolve") else None,
        priority=priority)


def discover(paths: list[Path] | None = None, *, root: Path | None = None) -> dict[str, Plugin]:
    found: dict[str, Plugin] = {}
    for base in paths if paths is not None else search_path(root):
        if not base.is_dir():
            continue
        try:
            directories = sorted(p for p in base.iterdir() if (p / "plugin.yml").is_file())
        except OSError as exc:
            raise PluginError(f"cannot list plugins at {base}: {exc}") from exc
        for d in directories:
            plugin = load_plugin(d)
            found.setdefault(plugin.name, plugin)  # earlier search path entries win
    return found


# Recognize source families conservatively. Unknown file types, data and docs are
# not evidence of a missing adapter. Installed plugins always take precedence.
_SOURCE_LANGUAGES = {
    ".py": "Python", ".pyi": "Python", ".java": "Java", ".cpp": "C++", ".c": "C",
    ".h": "C / C++", ".hpp": "C++", ".mm": "Objective-C++", ".cc": "C++",
    ".js": "JavaScript", ".ts": "TypeScript", ".jsx": "JavaScript", ".tsx": "TypeScript",
    ".go": "Go", ".rs": "Rust", ".kt": "Kotlin", ".kts": "Kotlin", ".cs": "C#",
    ".fs": "F#", ".fsx": "F#", ".vb": "Visual Basic", ".scala": "Scala", ".groovy": "Groovy",
    ".m": "Objective-C / MATLAB", ".swift": "Swift", ".dart": "Dart", ".lua": "Lua",
    ".rb": "Ruby", ".php": "PHP", ".pl": "Perl", ".r": "R", ".jl": "Julia",
    ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell", ".ps1": "PowerShell",
    ".zig": "Zig", ".hs": "Haskell", ".clj": "Clojure", ".ex": "Elixir", ".exs": "Elixir",
    ".erl": "Erlang", ".vue": "Vue", ".svelte": "Svelte", ".gd": "GDScript",
    ".sol": "Solidity", ".sql": "SQL", ".d": "D", ".nim": "Nim", ".cr": "Crystal",
    ".f90": "Fortran", ".f95": "Fortran", ".pas": "Pascal", ".ml": "OCaml",
}


def source_language(root: Path, path: str) -> str | None:
    """Name a missing adapter only for recognized source types."""
    suffix = PurePosixPath(path).suffix.lower()
    if suffix == ".m":
        content = storage.source(root, Path(path), 256 * 1024)
        if any(line.lstrip().startswith((b"#import ", b"@interface ", b"@implementation "))
               for line in content.splitlines()):
            return "Objective-C"
    return _SOURCE_LANGUAGES.get(suffix)


def select(available: dict[str, Plugin], root: Path, languages: list[str], files: list[str]) -> list[Plugin]:
    """Plugins to run, in the order they claim files: priority first, then config or name order."""
    if languages:
        missing = [n for n in languages if n not in available]
        if missing:
            raise PluginError(f"no plugin installed for: {', '.join(missing)}")
        chosen = [available[n] for n in languages]
    else:
        chosen = [p for _, p in sorted(available.items()) if p.detected_in(root, files)]
    return sorted(chosen, key=lambda p: -p.priority)


def partition(plugins: list[Plugin], files: list[str]) -> dict[str, list[str]]:
    """Give each file to the first plugin that handles it, so no file is analysed twice."""
    parts: dict[str, list[str]] = {p.name: [] for p in plugins}
    for f in files:
        owner = next((p for p in plugins if p.handles(f)), None)
        if owner:
            parts[owner.name].append(f)
    return parts


def _run(cmd: tuple[str, ...], request: dict, timeout: int) -> Any:
    try:
        proc = subprocess.run(list(cmd), input=json.dumps(request), capture_output=True,
                              text=True, timeout=timeout, check=False)
    except (OSError, UnicodeError) as e:
        raise PluginError(f"cannot run {cmd[0]}: {e}") from e
    except subprocess.TimeoutExpired as e:
        raise PluginError(f"{cmd[0]} timed out after {timeout}s") from e
    if proc.returncode != 0:
        raise PluginError(f"{cmd[0]} exited with {proc.returncode}: {proc.stderr.strip()[:500]}")
    try:
        return json.loads(proc.stdout)
    except (ValueError, RecursionError) as e:
        raise PluginError(f"{cmd[0]} printed invalid JSON: {e}") from e


BUNDLED_PYTHON = BUNDLED / "python"
PYTHON_CACHE_MAX_FILES = 8192
PYTHON_CACHE_MAX_BYTES = 16 * 1024 * 1024


class _PythonCache:
    """Process-local LRU of encoded fragments, bounded by entries and payload bytes."""

    def __init__(self):
        self._lock = Lock()
        self._entries = OrderedDict()
        self._size = 0

    def snapshot(self, namespace: tuple, files: list[str]) -> dict:
        with self._lock:
            result = {}
            for f in dict.fromkeys(files):
                key = (*namespace, f)
                if key in self._entries:
                    self._entries.move_to_end(key)
                    result[f] = self._entries[key]
        return {f: json.loads(entry) for f, entry in result.items()}

    def update(self, namespace: tuple, fragments: dict) -> None:
        encoded = {f: json.dumps(entry, separators=(",", ":")).encode()
                   for f, entry in fragments.items()}
        with self._lock:
            for f, entry in encoded.items():
                key = (*namespace, f)
                self._size -= len(self._entries.pop(key, b""))
                if len(entry) <= PYTHON_CACHE_MAX_BYTES:
                    self._entries[key] = entry
                    self._size += len(entry)
                while self._size > PYTHON_CACHE_MAX_BYTES or len(self._entries) > PYTHON_CACHE_MAX_FILES:
                    _, evicted = self._entries.popitem(last=False)
                    self._size -= len(evicted)


_PYTHON_CACHE = _PythonCache()


def _python_cache_namespace(plugin: Plugin, root: str) -> tuple | None:
    script = BUNDLED_PYTHON / "extract.py"
    if plugin.directory != BUNDLED_PYTHON or plugin.extract != (sys.executable, "-I", str(script)):
        return None
    try:
        sources = tuple(sha256(p.read_bytes()).digest() for p in (script, script.parent.parent / "_common.py"))
        interpreter = Path(sys.executable).stat()
    except OSError:
        return None
    return root, plugin, sources, interpreter.st_mtime_ns, interpreter.st_ctime_ns


def _valid_probe(probe: Any) -> bool:
    return (isinstance(probe, list) and len(probe) == 3 and isinstance(probe[0], str)
            and isinstance(probe[1], list) and all(isinstance(x, str) for x in probe[1])
            and (probe[2] is None or isinstance(probe[2], str)))


def _cache_fragment(file: str, entry: Any) -> dict:
    if not isinstance(entry, list) or len(entry) != 3 or not isinstance(entry[2], dict):
        raise PluginError(f"missing or malformed Python cache entry for {file}")
    digest, probes, fragment = entry
    # Unreadable sources have no digest and cannot match a future cache lookup.
    if not (digest is None and probes == {}) and not (
            isinstance(digest, str) and isinstance(probes, list) and all(map(_valid_probe, probes))):
        raise PluginError(f"invalid Python cache signature for {file}")
    return fragment


def extract(plugin: Plugin, root: Path, files: list[str], timeout: int = DEFAULT_TIMEOUT) -> Graph:
    if not files:
        return Graph()
    request: dict = {"api": API_VERSION, "root": str(root.resolve()), "files": files}
    namespace = _python_cache_namespace(plugin, request["root"])
    if namespace is None:
        return parse_graph(root, _run(plugin.extract, request, timeout))

    cached = _PYTHON_CACHE.snapshot(namespace, files)
    # Send just the signatures needed to decide which files need parsing.
    request["python_cache"] = {f: entry[:2] for f, entry in cached.items()}
    data = _run(plugin.extract, request, timeout)
    if not isinstance(data, dict) or "python_cache_updates" not in data:
        return parse_graph(root, data)
    updates = data["python_cache_updates"]
    if not isinstance(updates, dict) or updates.keys() - set(files):
        raise PluginError("invalid Python cache update set")
    graph = Graph()
    for f in files:
        entry = updates.get(f, cached.get(f))
        data = _cache_fragment(f, entry)
        fragment = parse_graph(root, {"api": API_VERSION, **data})
        if fragment.files != {f}:
            raise PluginError(f"wrong file in Python cache entry for {f}")
        graph.merge(fragment)
    _PYTHON_CACHE.update(namespace, updates)
    return graph


def checks(plugin: Plugin, root: Path, files: list[str], config: dict,
           timeout: int = DEFAULT_TIMEOUT) -> list[Violation]:
    if plugin.checks is None or not files:
        return []
    request = {"api": API_VERSION, "root": str(root.resolve()), "config": config, "files": files}
    return parse_checks(root, _run(plugin.checks, request, timeout))


def resolve(plugin: Plugin, root: Path, src: str, specs: list[str],
            timeout: int = DEFAULT_TIMEOUT) -> dict[str, Resolution]:
    """Ask the plugin what each specifier, written in ``src``, refers to.

    Convert the wire format into the use case's resolution contract here.
    An ambiguous result lists candidate paths. Plugins without ``resolve`` return an empty mapping.
    """
    if plugin.resolve is None or not specs:
        return {}
    data = _run(plugin.resolve, {"api": API_VERSION, "root": str(root.resolve()), "from": src,
                                 "specs": specs}, timeout)
    return parse_resolutions(root, data)
