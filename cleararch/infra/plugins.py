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
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Any

from cleararch.core.graph import Dep, External, Graph, Symbol, Use
from cleararch.core.ports import PluginError, Resolution
from cleararch.core.yamlsubset import YamlError, loads
from cleararch.domain.model import Violation

from . import storage
from .plugin_paths import (BUNDLED, PLUGIN_PATH_ENV as PLUGIN_PATH_ENV,
                           project_notes as project_notes, search_path as search_path)

API_VERSION = 1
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
    exclude: tuple[str, ...] = ()

    @cached_property
    def _suffixes(self) -> tuple[str, ...]:
        """Bundled patterns are simple suffixes. Custom globs keep fnmatch semantics."""
        if all(p.startswith("*.") and not any(ch in p[1:] for ch in "*?[") for p in self.files):
            return tuple(p[1:] for p in self.files)
        return ()

    def handles(self, path: str) -> bool:
        name = path.rstrip("/").rsplit("/", 1)[-1]
        matched = name.endswith(self._suffixes) if self._suffixes else any(
            fnmatch.fnmatchcase(name, pat) for pat in self.files)
        return matched and not any(
            fnmatch.fnmatchcase(path if "/" in pat else name, pat) for pat in self.exclude)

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
    exclude = data.get("exclude", [])
    if not isinstance(exclude, list) or not all(isinstance(p, str) and p for p in exclude):
        raise PluginError(f"{manifest}: exclude must list file or project path patterns")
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
        priority=priority, exclude=tuple(exclude))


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
    if p.is_absolute() or Path(path).is_absolute():
        try:
            p = PurePosixPath(Path(path).resolve().relative_to(root.resolve()).as_posix())
        except ValueError as e:
            raise PluginError(f"plugin output: {what} {path!r} is outside the project") from e
    if ".." in p.parts or (Path(path).drive and not Path(path).is_absolute()):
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
                                bool(s.get("abstract", False)), int(s.get("methods", 0) or 0),
                                int(s.get("line", 0) or 0)))
    for fct in data.get("facts", []):
        if isinstance(fct, dict) and fct.get("kind"):
            name = fct.get("file")
            if not isinstance(name, str) or name not in g.files:
                name = _rel(root, name, "facts[].file")
            g.facts.append({"file": name, "line": int(fct.get("line", 0)),
                            "kind": str(fct["kind"]), "detail": fct.get("detail")})
    for u in data.get("uses", []):
        ext = u.get("external") or []
        if not isinstance(ext, list):
            raise PluginError("uses[].external must be a list of names")
        g.uses.append(Use(_rel(root, u.get("from"), "uses[].from"), int(u.get("line", 0)), str(u.get("kind", "")),
                          str(u.get("name", "")), _rel(root, u["to"], "uses[].to") if u.get("to") else None,
                          tuple(map(str, ext))))
    for n in data.get("notes", []):
        if isinstance(n, dict) and n.get("message"):
            note = {"file": _rel(root, n.get("file"), "notes[].file"), "line": int(n.get("line", 0)),
                    "message": str(n["message"])}
            if n.get("ambiguous_include") is True:
                note["ambiguous_include"] = True
            g.notes.append(note)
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


BUNDLED_PYTHON = BUNDLED / "python"
FRAGMENT_CACHE_MAX_FILES = 8192
FRAGMENT_CACHE_MAX_BYTES = 16 * 1024 * 1024


class _FragmentCache:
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
        # Deserialize a private copy for graph binding. Keep work outside the LRU lock.
        return {f: json.loads(zlib.decompress(entry[1:]) if entry.startswith(b"\0") else entry)
                for f, entry in result.items()}

    @staticmethod
    def _encode(entry) -> bytes:
        data = json.dumps(entry, separators=(",", ":"), ensure_ascii=False).encode()
        # Long pages repeat field names and paths in every fact. Short fragments
        # are cheaper to keep as JSON. A NUL prefix cannot begin a JSON value.
        if len(data) >= 4096:
            packed = zlib.compress(data, level=1)
            if len(packed) + 1 < len(data):
                return b"\0" + packed
        return data

    def update(self, namespace: tuple, fragments: dict) -> None:
        encoded = {f: self._encode(entry) for f, entry in fragments.items()}
        with self._lock:
            for f, entry in encoded.items():
                key = (*namespace, f)
                self._size -= len(self._entries.pop(key, b""))
                if len(entry) <= FRAGMENT_CACHE_MAX_BYTES:
                    self._entries[key] = entry
                    self._size += len(entry)
                while self._size > FRAGMENT_CACHE_MAX_BYTES or len(self._entries) > FRAGMENT_CACHE_MAX_FILES:
                    _, evicted = self._entries.popitem(last=False)
                    self._size -= len(evicted)


_FRAGMENTS = _FragmentCache()


def _cache_namespace(plugin: Plugin, root: str) -> tuple | None:
    # Only bundled extractors with a per-file invalidation protocol may skip parsing.
    if plugin.name not in ("python", "doclang") or plugin.directory != BUNDLED / plugin.name:
        return None
    script = plugin.directory / "extract.py"
    if plugin.extract != (sys.executable, "-I", str(script)):
        return None
    try:
        scripts = [*sorted(plugin.directory.glob("*.py")), BUNDLED / "_common.py"]
        sources = tuple(sha256(p.read_bytes()).digest() for p in scripts)
        interpreter = Path(sys.executable).stat()
    except OSError:
        return None
    return root, plugin, sources, interpreter.st_mtime_ns, interpreter.st_ctime_ns


def document_preview(root: Path, name: str, raw: bytes) -> Graph:
    """Check the proposed document using the bundled parser without a worktree or cache write."""
    plugin = discover(root=root).get("doclang")
    if not plugin or not plugin.handles(name) or _cache_namespace(plugin, str(root)) is None:
        raise PluginError("organizing requires the bundled DocLang plugin")
    request = {"api": API_VERSION, "root": str(root), "files": [name], "doclang_preview": raw.decode("utf-8")}
    return parse_graph(root, _run(plugin.extract, request, DEFAULT_TIMEOUT))


def _unchanged_document(root: Path, name: str, entry: list) -> bool:
    # A digest is required even when size and mtime are unchanged. Larger files and
    # failed reads are always checked by the isolated extractor.
    digest, size = entry[:2]
    if not digest or not 0 < size <= 4 * 1024 * 1024:
        return False
    raw = storage.source(root, Path(name), size)
    return len(raw) == size and sha256(raw).hexdigest() == digest


def extract(plugin: Plugin, root: Path, files: list[str], timeout: int = DEFAULT_TIMEOUT) -> Graph:
    if not files:
        return Graph()
    request: dict = {"api": API_VERSION, "root": str(root.resolve()), "files": files}
    namespace = _cache_namespace(plugin, request["root"])
    if namespace is None:
        return parse_graph(root, _run(plugin.extract, request, timeout))

    cached = _FRAGMENTS.snapshot(namespace, files)
    # Send just the signatures needed to decide which files need parsing.
    key = plugin.name + "_cache"
    independent = plugin.name == "doclang"
    if independent:
        # Only DocLang fragments are independent of all other files until graph merge.
        request["files"] = [f for f in files if f not in cached or not _unchanged_document(root, f, cached[f])]
    request[key] = {f: cached[f][:2] for f in request["files"] if f in cached}
    data = _run(plugin.extract, request, timeout) if request["files"] else {key + "_updates": {}}
    if not isinstance(data, dict) or key + "_updates" not in data:
        return parse_graph(root, data)
    updates = data[key + "_updates"]
    pending = {}
    graph = Graph()
    for f in files:
        entry = updates[f] if f in updates else cached[f]
        # A private list in the bundled DocLang cache contains validated facts, never
        # a plugin response. Snapshot decoding gives each graph its own mutable copy.
        if independent and f not in updates and isinstance(entry[2], list):
            graph.files.add(f)
            graph.facts.extend(entry[2])
            continue
        if not isinstance(entry[2], dict):
            raise PluginError("plugin cache update must contain a graph fragment")
        fragment = parse_graph(root, {"api": API_VERSION, **entry[2]})
        graph.merge(fragment)
        if f in updates:
            if independent and fragment.files == {f} and entry[2].keys() == {"files", "facts"}:
                pending[f] = [entry[0], entry[1], fragment.facts]
            else:
                pending[f] = entry
    if pending:
        _FRAGMENTS.update(namespace, pending)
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
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise PluginError("resolve output must be an object with a results list")
    out = {}
    for item in data["results"]:
        if not isinstance(item, dict) or not isinstance(item.get("spec"), str):
            raise PluginError("each resolve result needs spec")
        if item.get("file"):
            out[item["spec"]] = Resolution(file=_rel(root, item["file"], "resolve[].file"),
                                           inferred=item.get("inferred") is True)
        elif "ambiguous" in item:
            paths = item["ambiguous"]
            external = item.get("external_variant") is True
            if not isinstance(paths, list) or len(paths) < (1 if external else 2):
                raise PluginError("ambiguous resolution needs at least two paths")
            candidates = tuple(_rel(root, p, "resolve[].ambiguous") for p in paths)
            if external:
                candidates += ("<external or unresolved>",)
            out[item["spec"]] = Resolution(candidates=candidates)
        else:
            names = item.get("external") or []
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise PluginError("resolve external must be a list of names")
            out[item["spec"]] = Resolution(libraries=tuple(names))
    return out
