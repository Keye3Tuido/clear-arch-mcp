"""Locate manuals and tests that constrain a newly declared command option."""
import ast
import re


_FLAG = re.compile(r"--[a-z][a-z0-9]{1,32}(?:-[a-z0-9]+)+")
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def _flags(node):
    if not isinstance(node, _FUNCTION):
        return {}
    calls = [d for d in node.decorator_list if isinstance(d, ast.Call)
             and isinstance(d.func, ast.Attribute) and isinstance(d.func.value, ast.Name)]
    commands = [d for d in calls if d.func.attr == "command"]
    if len(commands) != 1 or any(k.arg in ("hidden", None) for k in commands[0].keywords):
        return {}
    result = {}
    for call in calls:
        if call.func.attr != "option" or call.func.value.id != commands[0].func.value.id:
            continue
        ambiguous = (any(k.arg in ("hidden", "expose_value", None) for k in call.keywords)
                     or any(not isinstance(a, ast.Constant) or not isinstance(a.value, str)
                            or not a.value.startswith("-") for a in call.args)
                     or sum(isinstance(a, ast.Constant) and str(a.value).startswith("--")
                            for a in call.args) != 1)
        for arg in call.args:
            if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
                continue
            if len(arg.value) <= 64 and _FLAG.fullmatch(arg.value):
                result[arg.value] = None if ambiguous or arg.value in result else arg.lineno
    return result


def added(path, old, new):
    for name in sorted(old.keys() & new.keys()):
        flags = _flags(new[name])
        if len(flags) < 3:
            continue
        prior = _flags(old[name])
        shared = {key for key in prior.keys() & flags.keys() if prior[key] and flags[key]}
        groups = {}
        for key in shared:
            groups.setdefault(key.split("-", 3)[2], set()).add(key)
        groups = {k: frozenset(v) for k, v in groups.items()}
        for flag in sorted(flags.keys() - prior.keys()):
            peers = groups.get(flag.split("-", 3)[2], ())
            if flags[flag] and len(peers) >= 2:
                yield flag, path, flags[flag], peers


def _arguments(node):
    pending = list(node.body)
    while pending:
        child = pending.pop()
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(child, ast.keyword):
            yield child
        pending.extend(ast.iter_child_nodes(child))


def _cases(paths, read, names, limits):
    """Test locations are review aids. Never publish inputs or assertion contents."""
    result = {}
    for i, path in enumerate(sorted(paths)):
        if i >= 4:
            limits.add("option_case_budget")
            break
        raw = read(path)
        try:
            if not raw:
                raise ValueError
            tree = ast.parse(raw.decode("utf-8-sig"))
        except (SyntaxError, ValueError, RecursionError):
            limits.add("option_case_unverified")
            continue
        for node in tree.body:
            if not isinstance(node, _FUNCTION) or not node.name.startswith("test_"):
                continue
            if not any(isinstance(stmt, ast.Assert) for stmt in node.body):
                continue
            for arg in _arguments(node):
                if arg.arg not in names or not isinstance(arg.value, ast.Constant):
                    continue
                flag = names[arg.arg]
                if not isinstance(arg.value.value, (int, float, bool, type(None))):
                    continue
                zero = arg.value.value == 0
                cases = result.setdefault(flag, {})
                # Show a boundary example from each file before other values.
                rank = not zero, node.lineno
                cases[path] = min(cases.get(path, rank), rank)
    return result


def review(changes, facts, paths, read, public, limits):
    if not changes:
        return
    names = {flag[2:].replace("-", "_"): flag for flag, *_ in changes}
    cases = _cases(paths, read, names, limits)
    if not cases:
        return
    sections = {}
    items = {(f["file"], f["line"]): f["detail"]["section"] for f in facts
             if f["kind"] == "doc.unit" and f["detail"]["type"] == "item"
             and not f["detail"].get("section_role")}
    for f in facts:
        if f["kind"] != "doc.mention":
            continue
        key = f["file"], f["line"]
        token = f["detail"]["name"].split(" ", 1)[0]
        if key in items and _FLAG.fullmatch(token) and public(f["file"]):
            sections.setdefault((f["file"], items[key]), {}).setdefault(token, f["line"])
    count = 0
    for flag, path, line, peers in changes:
        if flag not in cases or sum(c[0] == flag for c in changes) != 1:
            continue
        examples = [{"file": p, "line": n} for p, (_, n) in cases[flag].items()]
        for (page, _), rows in sections.items():
            if "/" in page and not page.startswith(("docs/", "doc/")):
                parent = page.split("/docs/")[0] if "/docs/" in page else page.rsplit("/", 1)[0]
                if not path.startswith(parent + "/"):
                    continue
            known = [rows[p] for p in peers if p in rows]
            if len(set(known)) < 2:
                continue
            if count >= 8:
                limits.add("option_case_budget")
                return
            count += 1
            yield dict(file=page, line=rows.get(flag, max(known)), action="review_option_scope",
                       edited_name=flag, target=path, target_line=line, test_cases=examples,
                       already_listed=flag in rows)
