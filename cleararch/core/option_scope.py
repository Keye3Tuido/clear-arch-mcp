"""Locate manuals and tests that constrain a newly declared command option."""
import ast
import re


_FLAG = re.compile(r"--[a-z][a-z0-9]{1,32}(?:-[a-z0-9]+)+")
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def _field(cls, key):
    values = []
    for node in cls.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == key for t in targets):
                values.append(node.value)
    return values[0] if len(values) == 1 else None


def _token(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(r"[a-z][\w-]{0,47}", node.value):
        return node.value


def _command(cls):
    node = _field(cls, "name")
    if (isinstance(node, ast.Constant) and isinstance(node.value, str)
            and re.fullmatch(r"[a-z][\w-]{0,31}(?: [a-z][\w-]{0,31}){0,2}", node.value)):
        return node.value


def _declared(cls):
    rows = _field(cls, "options")
    result = {}
    if isinstance(rows, (ast.List, ast.Tuple)):
        for call in rows.elts:
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "option"
                    and call.args and (key := _token(call.args[0]))):
                if key in result or any(k.arg in (None, "hidden") for k in call.keywords):
                    return {}
                result[key] = call.lineno
    return result


def _checked(test):
    if (isinstance(test, ast.Call) and isinstance(test.func, ast.Attribute) and test.func.attr == "option"
            and isinstance(test.func.value, ast.Name) and test.func.value.id == "self" and len(test.args) == 1):
        return _token(test.args[0])


def _guards(cls, key):
    checks = []
    for method in cls.body:
        if not isinstance(method, _FUNCTION) or method.name != "handle":
            continue
        for guard in method.body:
            if isinstance(guard, ast.If) and _checked(guard.test) == key:
                for node in guard.body:
                    if isinstance(node, ast.If) and (other := _checked(node.test)) and other != key:
                        last = node.body[-1]
                        if (isinstance(last, ast.Return) and isinstance(last.value, ast.Constant)
                                and type(last.value.value) is int and last.value.value == 1):
                            checks.append(("--" + other, node.lineno))
                            if len(checks) > 4:
                                break
                last = guard.body[-1]
                early = isinstance(last, ast.Return) and not guard.orelse and guard is not method.body[-1]
                return tuple(checks), last.lineno if early else None
    return (), None


def command_additions(path, old, new):
    for name, cls in new.items():
        if not isinstance(cls, ast.ClassDef) or not isinstance(old.get(name), ast.ClassDef):
            continue
        command = _command(cls)
        if not command or command != _command(old[name]):
            continue
        before, after = _declared(old[name]), _declared(cls)
        peers = frozenset("--" + key for key in before.keys() & after.keys())
        if len(peers) < 2:
            continue
        for key in sorted(after.keys() - before.keys()):
            yield path, name, command, "--" + key, after[key], peers, _guards(cls, key)


def _forwarded(expr, base):
    """Accept only direct reuse or a comprehension with explicit name exclusions."""
    excluded = set()
    if isinstance(expr, ast.ListComp) and len(expr.generators) == 1:
        gen = expr.generators[0]
        if not isinstance(gen.target, ast.Name) or not isinstance(expr.elt, ast.Name) or gen.target.id != expr.elt.id:
            return
        for condition in gen.ifs:
            if (not isinstance(condition, ast.Compare) or len(condition.ops) != 1
                    or not isinstance(condition.ops[0], ast.NotEq)
                    or not isinstance(condition.left, ast.Attribute) or condition.left.attr != "name"
                    or not isinstance(condition.left.value, ast.Name) or condition.left.value.id != gen.target.id
                    or not (key := _token(condition.comparators[0]))):
                return
            excluded.add("--" + key)
        expr = gen.iter
    if (isinstance(expr, ast.Attribute) and expr.attr == "options"
            and isinstance(expr.value, ast.Name) and expr.value.id == base):
        return excluded


def _commands(changes, graph, read, public, limits):
    parsed = {}
    for path, base, command, flag, at, peers, guards in changes:
        yield command, path, at, flag, peers, guards, None
        children = sorted({(u.src, u.line) for u in graph.uses
                           if u.kind == "extends" and u.dst == path and u.name == base and u.src.endswith(".py")
                           and public(u.src)})
        if len(children) > 16:
            limits.add("command_option_budget")
            continue
        for source, line in children:
            if source not in parsed:
                if len(parsed) >= 4:
                    limits.add("command_option_budget")
                    break
                parsed[source] = {}
                try:
                    raw = read(source)
                    if not raw:
                        raise ValueError
                    tree = ast.parse(raw.decode("utf-8-sig"))
                    parsed[source] = {n.lineno: n for n in tree.body if isinstance(n, ast.ClassDef)}
                except (ValueError, SyntaxError, RecursionError):
                    limits.add("command_option_unverified")
            cls = parsed[source].get(line)
            if not cls or len(cls.bases) != 1 or not (child := _command(cls)):
                continue
            expr = _field(cls, "options")
            excluded = _forwarded(expr, base)
            if excluded is not None and flag not in excluded and child != command:
                overrides = any(isinstance(m, _FUNCTION) and m.name == "handle" for m in cls.body)
                inherited = ((), None) if overrides else guards
                yield child, path, at, flag, peers - excluded, inherited, (source, expr.lineno)


def _option_sections(facts, wanted, public, limits):
    sections, mentions, headings = {}, {}, set()
    page = current = item = None
    for f in facts:
        d, line = f["detail"], f["line"]
        if page != f["file"]:
            page, current, item = f["file"], None, None
        if f["kind"] == "doc.unit":
            item = None
            if d["type"] == "heading":
                title = d["title"].strip("`")
                if current and d["level"] <= current[1]:
                    current = None
                if title in wanted and not d.get("section_role") and public(page):
                    if len(headings) >= 128:
                        limits.add("command_option_budget")
                        return {}, {}
                    key = page, title
                    if key in headings:
                        sections.pop(key, None)
                        current = None
                    else:
                        headings.add(key)
                        sections[key] = line, {}
                        current = title, d["level"]
            elif current and d["type"] == "item" and not d.get("section_role"):
                item = line
        elif item == line and f["kind"] in ("doc.definition", "doc.mention") and d["name"].startswith("--"):
            if f["kind"] == "doc.definition":
                entries = sections[page, current[0]][1]
                flag = re.sub(r" \(-[a-zA-Z0-9]\)$", "", d["name"])
                entries[flag] = line if flag not in entries else None
            else:
                mentions.setdefault((page, line), set()).add(d["name"])
    return sections, mentions


def command_reviews(changes, graph, facts, read, public, limits):
    commands = list(_commands(changes, graph, read, public, limits))
    sections, mentions = _option_sections(facts, {r[0] for r in commands}, public, limits)
    rows = []
    for name, path, at, flag, peers, (guards, early), via in commands:
        if sum(c[0] == name and c[3] == flag for c in commands) != 1:
            continue
        for (page, title), (heading, entries) in sections.items():
            if name != title or len({entries[key] for key in peers if entries.get(key)}) < 2:
                continue
            if "/" in page and not page.startswith(("docs/", "doc/")):
                parent = page.split("/docs/")[0] if "/docs/" in page else page.rsplit("/", 1)[0]
                if not path.startswith(parent + "/"):
                    continue
            listed = entries.get(flag)
            if flag in entries and not listed:
                continue
            missing = [(key, n) for key, n in guards if key not in mentions.get((page, listed), ())]
            if len(guards) > 4:
                limits.add("command_option_budget")
            if listed and not missing:
                continue
            row = dict(file=page, line=listed or heading, action="review_command_option", command=name,
                       edited_name=flag, target=path, target_line=at, already_listed=bool(listed))
            if via:
                row.update(inheritance_file=via[0], inheritance_line=via[1])
            if early:
                row["return_line"] = early
            if missing:
                row.update(check_conflicts=[key for key, _ in missing[:4]], guard_lines=[n for _, n in missing[:4]])
            rows.append(row)
    if len(rows) > 8:
        limits.add("command_option_budget")
    return sorted(rows, key=lambda row: row["already_listed"])[:8]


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
