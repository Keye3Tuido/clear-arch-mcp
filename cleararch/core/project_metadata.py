"""Bounded evidence from tracked project declarations. Never run packaging code."""
import json
from pathlib import Path
import re

from . import ports

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None


_LIMIT = 256 * 1024
_FILE = "pyproject.toml"
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
_FLOOR = re.compile(r">=\s*(\d{1,2}\.\d{1,3})")


def _project(body):
    if tomllib:
        project = tomllib.loads(body).get("project")
        return project if isinstance(project, dict) else {}
    # Keep simple floor comparisons available without a third-party TOML reader.
    header = re.search(r"(?m)^[ \t]*\[project\][ \t]*\r?$", body)
    if not header or body.count("requires-python") != 1 or '"""' in body or "'" * 3 in body:
        return {}
    table = re.split(r"(?m)^[ \t]*\[", body[header.end():], maxsplit=1)[0]
    fields = re.findall(r"""(?m)^[ \t]*(name|requires-python)[ \t]*=[ \t]*(['"])([^'"\r\n]+)\2[ \t]*\r?$""", table)
    return {k: v for k, _, v in fields} if len(fields) == 2 else {}


def _dependencies(project):
    entries = project.get("dependencies", [])
    dynamic = project.get("dynamic", [])
    if not isinstance(dynamic, list) or "dependencies" in dynamic or not isinstance(entries, list) or len(entries) > 512:
        return None
    result = set()
    for entry in entries:
        if not isinstance(entry, str) or not (m := _NAME.match(entry.strip())):
            return None
        suffix = entry.strip()[m.end():].lstrip()
        if suffix and suffix[0] not in "[<>=!~;@(":
            return None
        result.add(re.sub(r"[-_.]+", "-", m[0].lower()))
    return result


def _extras(old, new, name):
    before, after = (p.get("optional-dependencies", {}) for p in (old, new))
    if not all(isinstance(d, dict) and len(d) <= 64 for d in (before, after)):
        return {}
    # A pure expansion is distinguishable from a rename or a migration.
    if len(before) < 2 or not before.keys() < after.keys() or len(after) - len(before) > 4:
        return {}
    if not all(_NAME.fullmatch(k) and isinstance(v, list) and v for k, v in after.items()):
        return {}
    return {f"{name}[{k}]": k not in before for k in after}


def manifest_pair(root, base, path, parse, limits, limit=_LIMIT):
    if not base or base.startswith("-"):
        return None
    try:
        run = ports.vcs().run
        entry = run(root, "--literal-pathspecs", "ls-tree", "-lz", base, "--", path)
        if not entry:
            return None
        mode, kind, oid, size = entry.partition("\t")[0].split()
        if kind != "blob" or mode == "120000" or int(size) > limit:
            limits.add("manifest_unverified")
            return None
        raw = ports.storage().source(root, Path(path), limit)
        if not raw:
            limits.add("manifest_unverified")
            return None
        return parse(run(root, "cat-file", "blob", oid)), parse(raw.decode("utf-8-sig"))
    except (ports.VcsError, OSError, ValueError, RecursionError):
        limits.add("manifest_unverified")
        return None


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate manifest key")
    return obj


def _package(text):
    obj = json.loads(text, object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError("expected package object")
    return obj


def _entry(obj):
    exports = obj.get("exports")
    if isinstance(exports, dict):
        return exports.get(".", exports)
    return exports


def _node_range(package):
    engines = package.get("engines")
    return engines.get("node") if isinstance(engines, dict) else None


def _node_floor(value):
    match = re.fullmatch(r">=\s*([1-9][0-9]{0,2})(?:\.0(?:\.0)?)?", value.strip()) if isinstance(value, str) else None
    return match[1] if match else None


def package_changes(root, base, limits, floors):
    """Read one manifest pair for both runtime requirements and module entry changes."""
    pair = manifest_pair(root, base, "package.json", _package, limits)
    if not pair:
        return None
    old, new = pair
    name = new.get("name")
    if (not isinstance(name, str) or name != old.get("name")
            or not re.fullmatch(r"(?:@[a-z0-9][a-z0-9._-]{0,63}/)?[a-z0-9][a-z0-9._-]{0,127}", name)):
        return None
    prior, current = _node_range(old), _node_range(new)
    if prior != current:
        before, after = _node_floor(prior), _node_floor(current)
        if not before or not after:
            limits.add("manifest_node_range")
        elif before != after:
            floors["Node.js", before] = name
    if old.get("type", "commonjs") != "commonjs" or new.get("type") != "module":
        return None
    before, after = _entry(old), _entry(new)
    if not isinstance(before, dict) or not before.get("require"):
        return None
    if isinstance(after, dict):
        if after.keys() - {"types", "import", "default"}:
            return None
        after = after.get("default")
    if isinstance(after, str) and after.startswith("./") and after.endswith((".js", ".mjs")):
        return name
    return None


def changes(root, base, limits, extras):
    """Compare public requirements and collect optional group names without storing their values."""
    empty = {}, set()
    pair = manifest_pair(root, base, _FILE, _project, limits)
    if not pair:
        return empty
    old, new = pair
    name = new.get("name")
    if not isinstance(name, str) or not _NAME.fullmatch(name) or name != old.get("name"):
        return empty
    floors = {}
    before, after = (_FLOOR.fullmatch(str(p.get("requires-python", ""))) for p in (old, new))
    if before and after and before[1] != after[1]:
        floors["Python", before[1]] = name.casefold()
    if not tomllib:
        limits.add("manifest_dependencies_unavailable")
        return floors, set()
    extras.update(_extras(old, new, name))
    prior, current = _dependencies(old), _dependencies(new)
    if prior is None or current is None:
        limits.add("manifest_dependencies_unavailable")
        return floors, set()
    return floors, prior - current
