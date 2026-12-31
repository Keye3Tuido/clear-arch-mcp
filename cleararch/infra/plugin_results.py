"""Validate plugin response data at the subprocess boundary before building core objects."""
from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from cleararch.core.graph import Dep, External, Graph, Symbol, Use
from cleararch.core.ports import PluginError, Resolution
from cleararch.domain.model import Violation

API_VERSION = 1


def _rel(root: Path, path: Any, what: str) -> str:
    if not isinstance(path, str) or not path or "\0" in path:
        raise PluginError(f"plugin output: {what} must be a non-empty file path")
    p = PurePosixPath(path.replace("\\", "/"))
    if p.is_absolute() or PureWindowsPath(path).drive:
        try:
            native = Path(str(p))
            if not native.is_absolute():
                raise ValueError
            p = PurePosixPath(native.resolve().relative_to(root.resolve()).as_posix())
        except (OSError, RuntimeError, ValueError) as e:
            raise PluginError(f"plugin output: {what} {path!r} is outside the project") from e
    if ".." in p.parts or not p.parts:
        raise PluginError(f"plugin output: {what} {path!r} escapes the project or names its root")
    return str(p)


def _array(value: Any, field: str) -> list:
    if not isinstance(value, list):
        raise PluginError(f"{field} must be a JSON array")
    return value


def _rows(data: dict, field: str):
    for row in _array(data.get(field, []), field):
        if not isinstance(row, dict):
            raise PluginError(f"{field} entries must be objects")
        yield row


def _text(row: dict, key: str, default: str | None = None) -> str:
    value = row.get(key, default)
    if not isinstance(value, str) or (default is None and not value):
        raise PluginError(f"invalid plugin text field: {key}")
    return value


def _names(value: Any, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
        raise PluginError(f"{field} must be a list of names")
    return tuple(value)


def _flag(row: dict, key: str) -> bool:
    value = row.get(key, False)
    if not isinstance(value, bool):
        raise PluginError(f"{key} must be a boolean")
    return value


def _count(row: dict, key: str = "line") -> int:
    value = row.get(key, 0)
    if isinstance(value, str) and value.isdecimal():
        try:
            return int(value)
        except ValueError:
            pass
    if type(value) is not int or value < 0:
        raise PluginError(f"{key} must be a non-negative integer")
    return value


def _fact(root: Path, row: dict) -> dict:
    kind = _text(row, "kind")
    detail = row.get("detail")
    if kind == "branches":
        detail = _count(row, "detail")
    elif kind == "signature":
        if not isinstance(detail, dict):
            raise PluginError("signature detail must be an object")
        _text(detail, "name")
        _names(detail.get("types"), "signature types")
    return {"file": _rel(root, row.get("file"), "facts[].file"), "line": _count(row),
            "kind": kind, "detail": detail}


def parse_graph(root: Path, data: Any) -> Graph:
    """Convert a single extract response into validated project facts."""
    if not isinstance(data, dict) or type(data.get("api")) is not int or data["api"] != API_VERSION:
        raise PluginError(f"plugin output must be an object with api {API_VERSION}")
    g = Graph()
    for f in _array(data.get("files", []), "files"):
        g.files.add(_rel(root, f.get("path") if isinstance(f, dict) else f, "files[].path"))
    for d in _rows(data, "deps"):
        g.deps.append(Dep(_rel(root, d.get("from"), "deps[].from"), _rel(root, d.get("to"), "deps[].to"),
                          _count(d), _text(d, "kind", "import")))
    for s in _rows(data, "symbols"):
        g.symbols.append(Symbol(_rel(root, s.get("file"), "symbols[].file"), _text(s, "name"),
                                _flag(s, "abstract"), _count(s, "methods"), _count(s)))
    g.facts.extend(_fact(root, row) for row in _rows(data, "facts"))
    for u in _rows(data, "uses"):
        dst = _rel(root, u["to"], "uses[].to") if u.get("to") is not None else None
        g.uses.append(Use(_rel(root, u.get("from"), "uses[].from"), _count(u), _text(u, "kind"),
                          _text(u, "name"), dst, _names(u.get("external", []), "uses[].external")))
    for n in _rows(data, "notes"):
        note = {"file": _rel(root, n.get("file"), "notes[].file"), "line": _count(n),
                "message": _text(n, "message")}
        if _flag(n, "ambiguous_include"):
            note["ambiguous_include"] = True
        g.notes.append(note)
    for e in _rows(data, "external"):
        g.external.append(External(_rel(root, e.get("from"), "external[].from"), _text(e, "name"), _count(e)))
    return g


def parse_checks(root: Path, data: Any) -> list[Violation]:
    out = []
    for v in _rows({"checks": data}, "checks"):
        sev = v.get("severity", "blocking")
        if sev not in ("blocking", "warning"):
            raise PluginError(f"checks item severity must be blocking or warning: {sev!r}")
        message = _text(v, "message")
        out.append(Violation(_text(v, "rule"), _rel(root, v.get("file"), "checks[].file"), _count(v),
                             _text(v, "subject", message), message, _text(v, "fix", ""), sev))
    return out


def parse_resolutions(root: Path, data: Any) -> dict[str, Resolution]:
    if not isinstance(data, dict) or "results" not in data:
        raise PluginError("resolve output must be an object with a results list")
    out = {}
    for item in _rows(data, "results"):
        spec = _text(item, "spec")
        if "unresolved" in item:
            if any(key in item for key in ("file", "ambiguous", "external")):
                raise PluginError("unresolved result must not also specify targets")
            out[spec] = Resolution(unresolved=_text(item, "unresolved"))
        elif item.get("file") is not None:
            out[spec] = Resolution(file=_rel(root, item["file"], "resolve[].file"),
                                   inferred=_flag(item, "inferred"))
        elif "ambiguous" in item:
            paths = item["ambiguous"]
            external = _flag(item, "external_variant")
            if not isinstance(paths, list) or len(paths) < (1 if external else 2):
                raise PluginError("ambiguous resolution needs at least two paths")
            candidates = tuple(_rel(root, p, "resolve[].ambiguous") for p in paths)
            if external:
                candidates += ("<external or unresolved>",)
            out[spec] = Resolution(candidates=candidates)
        else:
            out[spec] = Resolution(libraries=_names(item.get("external", []), "resolve external"))
    return out
