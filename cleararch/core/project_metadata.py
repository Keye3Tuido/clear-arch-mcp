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


def version_edit(before, after):
    """Only a literal, top-level release increment is strong enough to use."""
    pattern = r"""__version__\s*=\s*(['"])([0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8})\1\s*"""
    old, new = re.fullmatch(pattern, before), re.fullmatch(pattern, after)
    if old and new and tuple(map(int, old[2].split("."))) < tuple(map(int, new[2].split("."))):
        return old[2], new[2]


def release_fragments(root, sources, dirty, public, limits):
    """Only report explicit project conventions. The rendered log is not a naming template."""
    packages = {p.removeprefix("src/").partition("/")[0] for p in sources
                if p.endswith(".py") and "/" in p.removeprefix("src/")}
    if not packages:
        return
    raw = ports.storage().source(root, Path(_FILE), 65536)
    if b"towncrier" not in raw:
        return
    if not tomllib:
        limits.add("fragment_config_unverified")
        return
    try:
        tool = tomllib.loads(raw.decode("utf-8-sig")).get("tool")
    except (ValueError, RecursionError):
        limits.add("fragment_config_unverified")
        return
    cfg = tool.get("towncrier") if isinstance(tool, dict) else None
    if not isinstance(cfg, dict) or not isinstance(cfg.get("package"), str) or cfg["package"] not in packages:
        return
    folder, types = cfg.get("directory"), cfg.get("type", [])
    if (not isinstance(folder, str) or len(folder) > 120 or not all(_NAME.fullmatch(k) for k in folder.split("/"))
            or not public(folder) or not isinstance(types, list) or "section" in cfg):
        return
    keys = [entry.get("directory") for entry in types if isinstance(entry, dict)]
    if (len(keys) != len(types) or len(keys) > 16 or not all(isinstance(k, str) and _NAME.fullmatch(k) for k in keys)
            or len(set(keys)) != len(keys)):
        limits.add("fragment_config_unverified")
        return
    result = {"config": _FILE, "directory": folder, "package": cfg["package"], "types": keys}
    changed = []
    for path in dirty:
        parent, _, name = path.rpartition("/")
        if parent != folder or not re.fullmatch(r"\+?[\w-]{1,80}\.[\w-]{1,64}\.(?:md|rst)", name):
            continue
        if not public(path):
            limits.add("fragment_path_unverified")
        else:
            changed.append(path)
    if changed:
        result["changed_paths"] = sorted(changed)[:4]
        if len(changed) > 4:
            limits.add("fragment_budget")
    # Point to the project's own instructions, including guides outside the Markdown index.
    reference = re.compile(rb"(?<![\w./-])(?:\./)?" + re.escape(folder.encode()) + rb"/")
    for path in ("CONTRIBUTING.md", "CONTRIBUTING.rst", "docs/contributing.md", "docs/contributing.rst"):
        body = ports.storage().source(root, Path(path), 65536)
        for at, row in enumerate(body.splitlines(), 1):
            if reference.search(row):
                result["guide"] = {"file": path, "line": at}
                return result
    return result


def _changed_cases(root, path, added, definitions, limits):
    # Parameter data can change far above the function that exercises it.
    raw = ports.storage().source(root, Path(path), 65536)
    try:
        if not raw:
            raise ValueError
        tree = ast.parse(raw.decode("utf-8-sig"))
    except (SyntaxError, ValueError, RecursionError):
        limits.add("fragment_tests_unverified")
        return []
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or (path, node.lineno) not in definitions:
            continue
        for decorator in node.decorator_list:
            if (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
                    and decorator.func.attr == "parametrize" and decorator.end_lineno
                    and (matches := added.intersection(range(decorator.lineno, decorator.end_lineno + 1)))):
                hits.append(min(matches))
    return sorted(set(hits))


def fragment_tests(root, base, paths, facts, limits):
    """Keep only changed test locations, never inputs, names or assertion text."""
    names = sorted(paths)
    if not names or not base or base.startswith("-"):
        return []
    if len(names) > 4 or sum(map(len, names)) > 1024:
        limits.add("fragment_budget")
        return []
    definitions = {(f["file"], f["line"]) for f in facts if f["kind"] == "declaration" and f["file"] in names
                   and isinstance(f["detail"], dict) and str(f["detail"].get("name")).split(".")[-1].startswith("test_")}
    if not definitions:
        return []
    locations, additions = {}, {}
    for page, at, text in test_additions(root, base, names, limits, "fragment"):
        if text.strip() and not text.lstrip().startswith("#"):
            additions.setdefault(page, set()).add(at)
        if (page, at) in definitions and re.match(r"\s*(?:async\s+)?def\s+test_\w+\s*\(", text[:255]):
            locations.setdefault(page, []).append(at)
    for path in sorted(additions.keys() - locations.keys()):
        first = min(additions[path])
        if any(p == path and first < n for p, n in definitions):
            locations[path] = _changed_cases(root, path, additions[path], definitions, limits)
    # Show one case per file before additional cases from the same suite.
    rows = sorted((i, p, n) for p, lines in locations.items() for i, n in enumerate(lines))
    if len(rows) > 4:
        limits.add("fragment_budget")
    return [{"file": p, "line": n} for _, p, n in rows[:4]]


def test_additions(root, base, names, limits, kind, *, replacements=None, new_suites=(), compare_cases=None):
    """Share a bounded test diff between added cases and single-line replacements."""
    if not names or not base or base.startswith("-"):
        return
    if len(names) > 4 or sum(map(len, names)) > 1024:
        limits.add(kind + "_budget")
        return
    try:
        diff = ports.vcs().run(root, "-c", "core.quotePath=false", "--literal-pathspecs", "diff",
                               "--relative", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
                               "--diff-filter=AM", "--dst-prefix=b/", "-U0", base, "--", *names)
    except (ports.VcsError, OSError):
        limits.add(kind + "_tests_unverified")
        return
    if len(diff) > 131072:
        limits.add(kind + "_budget")
        return
    unseen = set(new_suites).intersection(names)
    before = []
    page = at = previous = None
    for row in diff.split("\n"):
        if row.startswith("diff --git "):
            page = at = None
        elif page is None and row.startswith("+++ b/"):
            page = row[6:].rstrip("\t")
            unseen.discard(page)
        elif page in names and row.startswith("@@ -"):
            at = int(row.split(" ", 3)[2][1:].partition(",")[0])
            previous = "" if re.match(r"@@ -\d+(?:,1)? \+\d+(?:,1)? @@", row) else None
            before = []
            pair = compare_cases and re.match(r"@@ -\d+,([2-9]) \+\d+,\1 @@", row)
            start = at
        elif at and row.startswith("-"):
            if previous is not None:
                previous = row[1:]
            if pair:
                before.append(row[1:])
        elif at and row.startswith("+"):
            if before and at - start < len(before):
                compare_cases(page, at, before[at - start], row[1:])
            if previous and replacements:
                replacements(page, at, previous, row[1:])
            previous = None
            yield page, at, row[1:]
            at += 1
    if not unseen:
        return
    # A new working-tree test can be absent from git diff until staged.
    try:
        existing = ports.vcs().run(root, "-c", "core.quotePath=false", "--literal-pathspecs",
                                   "ls-tree", "--name-only", "-z", base, "--", *sorted(unseen))
    except (ports.VcsError, OSError):
        limits.add(kind + "_tests_unverified")
        return
    remaining = 131072 - len(diff.encode("utf-8", "surrogateescape"))
    for path in sorted(unseen.difference(existing.split("\0"))):
        raw = ports.storage().source(root, Path(path), remaining) if remaining > 0 else b""
        if not raw or len(raw) > remaining or b"\0" in raw:
            limits.add(kind + "_budget")
            continue
        remaining -= len(raw)
        for at, row in enumerate(raw.decode("utf-8", "surrogateescape").split("\n"), 1):
            yield path, at, row.rstrip("\r")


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


_RANGE = re.compile(r"\s*([a-zA-Z0-9][a-zA-Z0-9._-]{0,63})\s*>=\s*(\d{1,4}(?:\.\d{1,4}){1,2})"
                    r"(?:\s*,\s*<\s*(\d{1,4}(?:\.\d{1,4}){1,2}))?\s*")


def _setup_bounds(fields):
    versions = {}
    python = fields.get("python_requires")
    if isinstance(python, ast.Constant) and (match := _FLOOR.fullmatch(str(python.value))):
        versions["python"] = (match[1], None, python.lineno)
    deps = fields.get("install_requires")
    if deps is None:
        return versions, True
    if not isinstance(deps, (ast.List, ast.Tuple)) or len(deps.elts) > 128:
        return versions, False
    dependencies = {}
    for node in deps.elts:
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            return versions, False
        match = _RANGE.fullmatch(node.value)
        if not match or match[1].lower() in dependencies or match[1].lower() == "python":
            return versions, False
        dependencies[match[1].lower()] = (match[2], match[3], node.lineno)
    versions.update(dependencies)
    return versions, True


def _static_ranges(project):
    """A conditional or repeated name cannot establish one unconditional minimum."""
    result = {}
    for entry in project.get("dependencies", []):
        key = re.sub(r"[-_.]+", "-", _NAME.match(entry.strip())[0].lower())
        match = _RANGE.fullmatch(entry)
        if key in result or not match or key == "python":
            result[key] = None
        else:
            result[key] = match[2], match[3]
    return result


def _project_ranges(old, new, body, bounds):
    if old.get("dependencies") == new.get("dependencies"):
        return
    prior, current = _static_ranges(old), _static_ranges(new)
    changes = {k for k, v in current.items() if v and prior.get(k) and prior[k] != v}
    if not changes:
        return
    # tomllib has no offsets. Omit coordinates when a literal occurs more than once.
    locations = {}
    if "\\" not in body and '"""' not in body and "'''" not in body:
        for at, line in enumerate(body.split("\n"), 1):
            for token in re.finditer(r"""(['"])([^'"]+)\1""", line):
                value = token[2]
                if _RANGE.fullmatch(value):
                    locations[value] = None if value in locations else at
    for entry in new["dependencies"]:
        match = _RANGE.fullmatch(entry)
        if match and (key := re.sub(r"[-_.]+", "-", match[1].lower())) in changes:
            bounds[key] = prior[key][0], *current[key], locations.get(entry), _FILE


def _setup_groups(body):
    """Read literal requirements and extra names from a direct setuptools call."""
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
        return name.value, (), _setup_bounds(fields)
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
    return name.value, result, _setup_bounds(fields)


def _setup_extras(root, base, limits, bounds):
    pair = manifest_pair(root, base, "setup.py", _setup_groups, limits)
    if pair:
        (name, old, (prior, verified)), (current, new, (now, complete)) = pair
        if name == current and _NAME.fullmatch(name):
            if not verified or not complete:
                limits.add("manifest_dependencies_unavailable")
            for key in prior.keys() & now.keys():
                if prior[key][:2] != now[key][:2]:
                    bounds[key] = prior[key][0], *now[key], "setup.py"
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


def changes(root, base, limits, extras, dirty, bounds):
    """Compare public requirements and collect optional group names without storing their values."""
    empty = {}, set(), None
    parsed = manifest_pair(root, base, _FILE, lambda body: (_project(body), body), limits) if _FILE in dirty else None
    pair = (parsed[0][0], parsed[1][0]) if parsed else None
    if "setup.py" in dirty:
        # Tool-only TOML edits can accompany a change to setuptools metadata.
        if _FILE not in dirty or (tomllib and pair and not any(pair)):
            extras.update(_setup_extras(root, base, limits, bounds))
        else:
            limits.add("setup_comparison_skipped")
    if not pair:
        return empty
    old, new = pair
    name = new.get("name")
    if not isinstance(name, str) or not _NAME.fullmatch(name) or name != old.get("name"):
        return empty
    floors = {}
    raised = None
    before, after = (_FLOOR.fullmatch(str(p.get("requires-python", ""))) for p in (old, new))
    if before and after and before[1] != after[1]:
        floors["Python", before[1]] = name.casefold()
        if tuple(map(int, before[1].split("."))) < tuple(map(int, after[1].split("."))):
            raised = before[1], after[1]
    if not tomllib:
        limits.add("manifest_dependencies_unavailable")
        return floors, set(), raised
    extras.update(_extras(old, new, name))
    prior, current = _dependencies(old), _dependencies(new)
    if prior is None or current is None:
        limits.add("manifest_dependencies_unavailable")
        return floors, set(), raised
    _project_ranges(old, new, parsed[1][1], bounds)
    return floors, prior - current, raised


def runtime_examples(facts, raised, dirty, files, public, limits):
    """Identify material worth comparing, never authorize removal of an older variant."""
    old, new = raised
    suffix = old.replace(".", "")
    version = re.compile(r"(?i)(?:^|[-_])py" + suffix + "$")
    roots = set()
    for path in dirty:
        if path.endswith(".py") and path not in files and public(path):
            folder = path.rpartition("/")[0]
            if version.search(folder.split("/")[-1]):
                roots.add(folder)
    if roots:
        roots.difference_update(path.rpartition("/")[0] for path in files if path.endswith(".py"))
    hits = {}

    def record(page, line, role, peer=None):
        if (page not in hits and len(hits) >= 32) or len(hits.get(page, ())) >= 5:
            limits.add("runtime_example_budget")
        else:
            hits.setdefault(page, []).append((line, role, peer))

    for f in facts:
        page, d = f["file"], f["detail"]
        if not page.startswith(("docs/", "doc/", "docs_src/", "examples/")) and page.lower() != "readme.md":
            continue
        if roots and f["kind"] == "doc.file" and suffix in page and public(page):
            parts = page.split("/")
            for i, part in enumerate(parts[:-1]):
                if version.search(part) and "/".join(parts[:i + 1]) in roots:
                    parts[i] = part[:-len(suffix)] + new.replace(".", "")
                    peer = "/".join(parts)
                    if peer in files and public(peer):
                        record(page, 1, "paired_example", peer)
                    break
        if f["kind"] != "doc.unit" or not (entries := d.get("python_examples")):
            continue
        if len(entries) > 16:
            limits.add("runtime_example_budget")
        for line, floor, role in entries[:16]:
            if floor == old and public(page):
                record(page, line, role)
    pairs = {p for page, rows in hits.items() for _, _, peer in rows if peer for p in (page, peer)}
    hashes = {f["file"]: f["detail"]["hash"] for f in facts
              if f["kind"] == "doc.file" and f["file"] in pairs} if pairs else {}
    for page in sorted(hits):
        line, role, peer = hits[page][0]
        row = dict(action="review_runtime_example", file=page, line=line, target=_FILE,
                   previous_floor=old, current_floor=new, example_kind=role)
        if peer and peer in hashes:
            row["counterpart"] = peer
            row["same_content"] = hashes[page] == hashes[peer]
        if len(hits[page]) > 1:
            row["related_lines"] = [n for n, _, _ in hits[page][1:5]]
        yield row
