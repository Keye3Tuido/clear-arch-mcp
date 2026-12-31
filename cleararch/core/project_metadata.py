"""Bounded evidence from tracked project declarations. Never run packaging code."""
import ast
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
    if not all(_NAME.fullmatch(k) and isinstance(v, list) and v for k, v in after.items()):
        return {}
    return _expanded_groups(name, before, after)


def _expanded_groups(name, before, after):
    # A pure expansion is distinguishable from a rename or a migration.
    if len(before) < 2 or not set(before) < set(after) or len(after) - len(before) > 4:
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


_RUNNERS = (("uv",), ("uv", "run"), ("poetry", "run"), ("pdm", "run"), ("pipenv", "run"),
            ("pnpm", "exec"), ("npm", "exec", "--"), ("npx",), ("yarn", "run"))


def _recipes(body):
    """Only static, single-line invocations under unambiguous Make targets."""
    recipes, repeated = {}, set()
    target = None
    continued = False
    for at, line in enumerate(body.splitlines(), 1):
        skip, continued = continued, line.endswith("\\")
        if skip or continued:
            target = None
        elif line.startswith("\t"):
            text = line.strip().lstrip("@")
            if target and len(text) <= 256 and re.fullmatch(r"[a-zA-Z][\w./ =:-]*", text):
                recipes[target][tuple(text.split())] = at
        elif line.strip() and not line.lstrip().startswith("#"):
            target = None
            if match := re.fullmatch(r"([a-zA-Z][\w.-]{0,63}):[\w .-]*", line):
                target = match[1]
                if target in recipes:
                    repeated.add(target)
                recipes[target] = {}
    return {k: rows for k, rows in recipes.items() if k not in repeated}


def _tools(body):
    return {m[1] for line in body.splitlines()
            if (m := re.fullmatch(r"([a-zA-Z][\w.-]{0,63})(?:[<>=!~][\w.,<>=!~+-]*)?", line.strip()))}


def recipe_changes(root, base, dirty, limits):
    """Look for a new runner or a tool replacement corroborated by changed dependencies."""
    if "Makefile" not in dirty:
        return {}
    pair = manifest_pair(root, base, "Makefile", _recipes, limits, 65536)
    if not pair:
        return {}
    old, new = pair
    live = {cmd for rows in new.values() for cmd in rows}
    removed, added = set(), set()
    if "requirements.txt" in dirty:
        tools = manifest_pair(root, base, "requirements.txt", _tools, limits, 65536)
        if tools:
            removed, added = tools[0] - tools[1], tools[1] - tools[0]
    changes = {}
    for target, rows in new.items():
        before = old.get(target, {})
        replacements = [line for cmd, line in rows.items() if cmd[0] in added and cmd not in before]
        for cmd, line in rows.items():
            if cmd in before:
                continue
            for prefix in _RUNNERS:
                prior = cmd[len(prefix):]
                if cmd[:len(prefix)] == prefix and prior in before and prior not in live:
                    changes.setdefault(prior, set()).add(line)
        if len(replacements) == 1:
            for cmd in before:
                if cmd[0] in removed and cmd not in live:
                    changes.setdefault(cmd, set()).add(replacements[0])
    if len(changes) > 16:
        limits.add("manifest_recipe_budget")
        return {}
    return {cmd: next(iter(lines)) for cmd, lines in changes.items() if len(lines) == 1}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate manifest key")
    return obj


def _setup_groups(body):
    """Read just literal project and extra names from a direct setuptools call."""
    try:
        tree = ast.parse(body)
    except SyntaxError as exc:
        raise ValueError("invalid setup script") from exc
    calls = []
    imports = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and not stmt.level and stmt.module == "setuptools":
            imports.update(item.asname or "setup" for item in stmt.names if item.name == "setup")
        elif isinstance(stmt, ast.Import):
            imports.update((item.asname or "setuptools") + ".setup"
                           for item in stmt.names if item.name == "setuptools")
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            call = stmt.value
            if isinstance(call.func, (ast.Name, ast.Attribute)) and ast.unparse(call.func) in imports:
                calls.append(call)
    if len(calls) != 1 or calls[0].args:
        raise ValueError("ambiguous setup call")
    fields = _unique([(kw.arg, kw.value) for kw in calls[0].keywords])
    name, groups = fields.get("name"), fields.get("extras_require")
    if None in fields or not isinstance(name, ast.Constant) or not isinstance(name.value, str):
        raise ValueError("dynamic package name")
    if groups is None:
        return name.value, ()
    if not isinstance(groups, ast.Dict) or len(groups.keys) > 64:
        raise ValueError("dynamic optional groups")
    result = []
    for key, value in zip(groups.keys, groups.values):
        if (not isinstance(key, ast.Constant) or not isinstance(key.value, str)
                or not _NAME.fullmatch(key.value) or key.value in result):
            raise ValueError("invalid optional group")
        entries = value.elts if isinstance(value, (ast.List, ast.Tuple)) else [value]
        if not entries or not all(isinstance(e, ast.Constant) and isinstance(e.value, str) and e.value
                                  for e in entries):
            raise ValueError("dynamic requirements")
        result.append(key.value)
    return name.value, result


def _setup_extras(root, base, limits):
    pair = manifest_pair(root, base, "setup.py", _setup_groups, limits)
    if pair:
        (name, old), (current, new) = pair
        if name == current and _NAME.fullmatch(name):
            return _expanded_groups(name, old, new)
    return {}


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


def changes(root, base, limits, extras, dirty):
    """Compare public requirements and collect optional group names without storing their values."""
    empty = {}, set()
    pair = manifest_pair(root, base, _FILE, _project, limits) if _FILE in dirty else None
    if "setup.py" in dirty:
        # Tool-only TOML edits can accompany a change to setuptools metadata.
        if _FILE not in dirty or (tomllib and pair and not any(pair)):
            extras.update(_setup_extras(root, base, limits))
        else:
            limits.add("setup_comparison_skipped")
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
