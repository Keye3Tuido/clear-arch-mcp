"""Check example references, highlights and constructor calls without executing examples."""
import ast
import re


_FORWARD = re.compile(r"""(\w+)\s*=\s*[\w.]+\[\s*["']\1["']\s*\]""")


def observe(rows, path, line, text, limits):
    if len(text) <= 1024 and "[" in text and _FORWARD.search(text):
        if (path not in rows and len(rows) >= 4) or len(rows.get(path, ())) >= 64:
            limits.add("constructor_budget")
        else:
            rows.setdefault(path, set()).add(line)


def _parse(source):
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        return None


_ASSIGN = re.compile(r"\s*([a-zA-Z_]\w{0,63})\.([a-zA-Z_]\w{1,63})\s*=\s*function\s*\("
                     r"(?:this:\s*([\w.]+))?(?:,?\s*([a-zA-Z_]\w{0,63})\?:\s*[\w.]+)?\)\s*\{")
_RENAME = re.compile(r"\buse\s+`([a-zA-Z_]\w{0,63})`\s+instead of\s+`([a-zA-Z_]\w{0,63})`", re.I)
_OWNER = re.compile(r"([a-zA-Z_]\w{0,63})\.([a-zA-Z_]\w{1,63})\(\)")
_KEYWORD = re.compile(r"([a-zA-Z_]\w{0,63})\s*=(?!=)")


def _python_defaults(text):
    if not re.match(r"(?:async +)?def [a-zA-Z]\w*\(", text) or not text.rstrip().endswith(":"):
        return {}
    tree = _parse(text.rstrip() + " pass")
    if not tree or len(tree.body) != 1 or not isinstance(tree.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
        return {}
    fn = tree.body[0]
    args = fn.args
    params = [*args.posonlyargs, *args.args]
    pairs = list(zip(reversed(params), reversed(args.defaults))) + list(zip(args.kwonlyargs, args.kw_defaults))
    return {(fn.name, p.arg): str(v.value) for p, v in pairs if isinstance(v, ast.Constant)
            and type(v.value) in (int, bool) and len(str(v.value)) <= 12}


_GET_DEFAULT = re.compile(
    r"""(\s*(?:return\s+|[a-zA-Z_]\w*\s*=\s*)[a-zA-Z_][\w.]*\.get\(\s*(['"])"""
    r"""([a-zA-Z][\w-]{0,62}(?:\.[a-zA-Z][\w-]{0,62}){1,3})\2\s*,\s*)(True|False|\d{1,12})\s*\)\s*""")


def default_change(rows, path, line, before, after, limits):
    if max(len(before), len(after)) > 512:
        return
    if ".get(" in after:
        a, b = _GET_DEFAULT.fullmatch(before), _GET_DEFAULT.fullmatch(after)
        if a and b and a[1] == b[1] and a[4] != b[4]:
            if len(rows) >= 16:
                limits.add("default_budget")
                return
            rows.append((tuple(a[3].rsplit(".", 1)), a[4], b[4], path, line, "fallback"))
        return
    old, new = _python_defaults(before), _python_defaults(after)
    for key in sorted(old.keys() & new.keys()):
        if old[key] != new[key]:
            if len(rows) >= 16:
                limits.add("default_budget")
                return
            rows.append((key, old[key], new[key], path, line, "signature"))


def signature_change(rows, path, line, before, after, limits):
    """Keep a paired source change or an explicit migration statement for later binding."""
    if len(after) > 512:
        return
    if path.endswith((".ts", ".tsx")) and before and len(before) <= 512:
        old, new = _ASSIGN.fullmatch(before), _ASSIGN.fullmatch(after)
        if not (old and new and old.groups()[:3] == new.groups()[:3] and not old[4] and new[4]):
            return
        change = new[1], new[2], "", new[4]
    elif path.endswith(".py") and (match := _RENAME.search(after)):
        change = "", "", match[2], match[1]
    else:
        return
    if len(rows) >= 16:
        limits.add("call_form_budget")
        return
    rows.append((path, line, change))


def _renamed(tree, line, old, new):
    if tree:
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name.startswith("_"):
                continue
            names = {a.arg for a in node.args.args + node.args.kwonlyargs}
            if not {old, new} <= names:
                continue
            for tag in node.decorator_list:
                if (isinstance(tag, ast.Call) and isinstance(tag.func, ast.Name) and tag.func.id == "deprecated"
                        and tag.args and isinstance(tag.args[0], ast.Constant) and isinstance(tag.args[0].value, str)
                        and tag.args[0].lineno <= line <= tag.args[0].end_lineno
                        and (match := _RENAME.search(tag.args[0].value)) and match.groups() == (new, old)):
                    return node.name


def form_reviews(rows, facts, public, read, files, limits):
    if not rows:
        return
    forms, trees = {}, {}
    for path, line, (owner, member, old, new) in rows:
        if old:
            if path not in files:
                if len(files) >= 4:
                    limits.add("call_form_budget")
                    continue
                files[path] = read(path).decode("utf-8-sig", "replace").splitlines()
            if path not in trees:
                trees[path] = _parse("\n".join(files[path]))
                if not files[path] or trees[path] is None:
                    limits.add("call_form_unverified")
            member = _renamed(trees[path], line, old, new)
            if not member:
                continue
        key = member, old
        value = path, line, owner, new
        if key in forms and forms[key] != value:
            forms[key] = None
        else:
            forms[key] = value
    if not any(forms.values()):
        return
    calls, seen, runtime = {}, set(), set()
    members = {member for member, old in forms if old}
    old_names = {old for _, old in forms if old}
    keywords = old_names | {v[3] for v in forms.values() if v}
    # Consider every receiver on a candidate line. A keyword next to two calls
    # cannot be assigned to one of them from proximity alone.
    if members:
        for f in facts:
            if f["kind"] == "doc.mention" and (key := _KEYWORD.match(f["detail"]["name"])) and key[1] in old_names:
                if public(f["file"]):
                    calls[f["file"], f["line"], ""] = set(), set()
                    if len(calls) > 256:
                        limits.add("call_form_budget")
                        return
    ignored, sections, previous = set(), {}, {}
    for f in facts:
        page, at, d = f["file"], f["line"], f["detail"]
        if f["kind"] == "doc.unit" and d["type"] == "heading":
            if d.get("section_role"):
                ignored.add(page)
            else:
                ignored.discard(page)
            previous[page] = sections.get(page)
            sections[page] = d["section"], d["level"]
        if page in ignored:
            continue
        if f["kind"] == "doc.unit" and d.get("call_forms"):
            for receiver, member, arg, delta in d["call_forms"]:
                if (member, "") in forms:
                    if arg:
                        runtime.add((page, receiver, member, arg, d["section"]))
                        if d["type"] == "heading" and (prior := previous.get(page)) and prior[1] == d["level"]:
                            runtime.add((page, receiver, member, arg, prior[0]))
                    else:
                        calls.setdefault((page, at + delta, d["section"]), (set(), {""}))[0].add((receiver, member))
        if members and f["kind"] == "doc.mention" and (pair := calls.get((page, at, ""))):
            if call := _OWNER.fullmatch(d["name"]):
                pair[0].add(call.groups())
            elif (key := _KEYWORD.match(d["name"])) and key[1] in keywords:
                pair[1].add(key[1])
        if len(calls) + len(runtime) > 256:
            limits.add("call_form_budget")
            return
    for (page, at, section), (subjects, names) in calls.items():
        if len(subjects) != 1 or not public(page):
            continue
        (receiver, member), = subjects
        for old in sorted(names):
            if not (change := forms.get((member, old))):
                continue
            path, line, owner, new = change
            if old:
                if receiver not in path.removesuffix(".py").split("/") or new in names:
                    continue
            elif (receiver and receiver != owner) or (page, receiver, member, new, section) in runtime:
                continue
            if page.startswith(("packages/", "libs/", "apps/")) and not path.startswith(
                    "/".join(page.split("/")[:2]) + "/"):
                continue
            if (page, member, old) in seen:
                continue
            if len(seen) >= 8:
                limits.add("call_form_budget")
                return
            seen.add((page, member, old))
            yield dict(file=page, line=at, action="review_call_form", target=path, target_line=line,
                       edited_name=member, previous_parameter=old, parameter=new, status="candidate")


def series_reviews(facts, changed, public, limits):
    """A changed numbered sibling is a lead only. Require two distinct examples and a unique owner."""
    series = re.compile(r"(.+/[\w-]*[^\d/])\d{1,8}(\.\w{1,12})")
    pending = {}
    for name in changed:
        if (match := series.fullmatch(name)) and public(name):
            if len(pending) >= 128:
                limits.add("example_series_budget")
                return
            pending[name] = match.groups()
    if not pending:
        return
    owners = {key: {} for key in pending.values()}
    for f in facts:
        d = f["detail"]
        if f["kind"] != "doc.link" or d.get("syntax") != "include" or d.get("status") != "resolved":
            continue
        path = d["target"]
        pending.pop(path, None)
        match = series.fullmatch(path)
        if match and match.groups() in owners and public(f["file"]):
            owners[match.groups()].setdefault(f["file"], {})[path] = f["line"]
    unique = {}
    for group, pages in owners.items():
        groups = [(page, refs) for page, refs in pages.items() if len(refs) >= 2]
        if len(groups) == 1:
            (page, examples), = groups
            unique[group] = page, max(examples.values())
    for path, group in sorted(pending.items()):
        if group in unique:
            page, line = unique[group]
            yield dict(file=page, line=line, action="review_example_series", target=path)


def _parameter_sites(lines):
    """Only a decorator or a bare signature opener warrants checking the next parameter."""
    tree = _parse("\n".join(lines))
    sites = {}
    if tree is None:
        return sites
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
        annotated = sorted({arg.lineno for arg in args if arg.annotation is not None})
        if not annotated:
            continue
        for decorator in node.decorator_list:
            sites[decorator.lineno] = annotated[:8]
        if lines[node.lineno - 1].rstrip().endswith("("):
            sites[node.lineno] = annotated[:8]
    return sites


def _selection_change(selectors, spans, length):
    """Map intact Git base lines only. For an insertion, old is the line before the gap."""
    original = length - sum(size - count for _, count, size in spans)
    shifted = {}
    moved = False
    for part, ranges in selectors.items():
        mapped = []
        for bounds in ranges:
            start, end = bounds[0], bounds[-1]
            if not 1 <= start <= end <= original:
                return {}
            offset = 0
            for old, count, size in spans:
                if old + max(0, count - 1) < start:
                    offset += size - count
                elif old < end or (count and old == end):
                    return {"selection_change": "overlap"}
                else:
                    break
            moved |= offset != 0
            mapped.append(":".join(str(n + offset) for n in bounds))
        shifted[part] = ",".join(mapped)
    if moved:
        return {"selection_change": "shifted", "mapped_selection": shifted}
    return {"selection_change": "outside"}


def highlight_checks(facts, dirty, edited, public, read, limits, example_hunks, all_dirty):
    """Read only changed examples or edited selectors, once per file within a shared byte cap."""
    cache, checks = {}, {}
    budget = 256 * 1024
    comparisons = 8192
    for f in facts:
        d = f["detail"]
        if (f["kind"] != "doc.link" or d.get("syntax") != "include" or d.get("status") != "resolved"
                or not (d.get("highlight") or d.get("selected_lines") not in (None, "0"))):
            continue
        key, path = (f["file"], f["line"]), d["target"]
        if (path not in dirty and key not in edited) or not public(path) or not public(f["file"]):
            continue
        if path not in cache:
            if len(cache) >= 32 or budget <= 0:
                limits.add("highlight_budget")
                continue
            size = min(budget, 65536)
            raw = read(path, size)
            budget -= len(raw)
            cache[path] = None
            if len(raw) > size or not raw or b"\0" in raw:
                limits.add("highlight_unverified")
                continue
            try:
                lines = raw.decode("utf-8-sig").splitlines()
            except UnicodeDecodeError:
                limits.add("highlight_unverified")
                continue
            cache[path] = len(lines), _parameter_sites(lines) if path.endswith(".py") else {}
        if cache[path] is None:
            continue
        length, sites = cache[path]
        selectors = {}
        for part in ("selected_lines", "highlight"):
            selector = d.get(part)
            if not selector or (part == "selected_lines" and selector == "0"):
                continue
            if not isinstance(selector, str) or len(selector) > 512 or not re.fullmatch(
                    r"[1-9]\d{0,6}(?::[1-9]\d{0,6})?(?:,[1-9]\d{0,6}(?::[1-9]\d{0,6})?){0,31}", selector):
                limits.add("highlight_unverified")
                break
            ranges = [tuple(map(int, span.split(":"))) for span in selector.split(",")]
            selectors[part] = ranges
            if any(not 1 <= span[0] <= span[-1] <= length for span in ranges):
                checks[key] = {"example_lines": length}
                continue
            if part == "highlight" and len(ranges) == 1 and len(ranges[0]) == 1 and (params := sites.get(ranges[0][0])):
                checks.setdefault(key, {})["parameter_lines"] = params
        else:
            spans = example_hunks.get(path)
            if spans and "selected_lines" in selectors and f["file"] not in all_dirty:
                cost = len(spans) * sum(map(len, selectors.values()))
                if len(spans) > 128 or cost > comparisons:
                    limits.add("highlight_budget")
                    continue
                comparisons -= cost
                change = _selection_change(selectors, spans, length)
                if change and (key not in checks or change["selection_change"] != "outside"):
                    if key in checks:
                        checks[key].pop("parameter_lines", None)
                    checks.setdefault(key, {}).update(change)
    return checks


def _bindings(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            yield node
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and node.id == name:
            yield node
        elif isinstance(node, ast.arg) and node.arg == name:
            yield node
        elif isinstance(node, ast.alias) and (node.asname or node.name.split(".")[0]) == name:
            yield node


def _signature(tree, name):
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name]
    if len(classes) != 1 or list(_bindings(tree, name)) != classes:
        return
    cls = classes[0]
    if cls.bases or cls.keywords or cls.decorator_list:
        return
    init = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "__init__"]
    if len(init) != 1 or list(_bindings(cls, "__init__")) != init or any(_bindings(cls, "__new__")):
        return
    args = init[0].args
    count = len(args.posonlyargs) + len(args.args)
    if count and not args.vararg and not init[0].decorator_list:
        return init[0].lineno, count - 1, {a.arg for a in args.kwonlyargs}


def _forwarded(tree, edited):
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
            continue
        for kw in call.keywords:
            if kw.lineno in edited and isinstance(kw.value, ast.Subscript):
                key = kw.value.slice
                if isinstance(key, ast.Constant) and key.value == kw.arg:
                    yield call.func.id, kw.arg, kw.lineno


def bind(rows, files, read, limits):
    def parse(path):
        if path not in files:
            if len(files) >= 4:
                limits.add("constructor_budget")
                return
            files[path] = read(path).decode("utf-8-sig", "replace").split("\n")
        tree = _parse("\n".join(files[path]))
        if not tree or not tree.body:
            limits.add("constructor_unverified")
            return
        return tree

    result = {}
    for path, edited in rows.items():
        module = path.removeprefix("src/").removesuffix(".py").split("/")
        if len(module) > 2 or not all(s.isidentifier() for s in module):
            continue
        tree = parse(path)
        if not tree:
            continue
        exports = None
        signatures = {}
        for name, key, at in _forwarded(tree, edited):
            if name not in signatures:
                if len(signatures) >= 8:
                    limits.add("constructor_budget")
                    break
                signatures[name] = _signature(tree, name)
            signature = signatures[name]
            if not signature or key not in signature[2]:
                continue
            if len(module) == 2 and module[-1] != "__init__":
                if exports is None:
                    exports = parse(path.rpartition("/")[0] + "/__init__.py")
                if not exports:
                    break
                aliases = [a for n in exports.body if isinstance(n, ast.ImportFrom)
                           and n.level == 1 and n.module == module[-1] for a in n.names
                           if a.name == name and not a.asname]
                if len(aliases) != 1 or list(_bindings(exports, name)) != aliases:
                    continue
            label = module[0], name
            previous = result.setdefault(label, (path, at, *signature[:2]))
            if previous and previous[0] != path:
                result[label] = None
                limits.add("constructor_unverified")
    return {k: v for k, v in result.items() if v}


def evidence(lines, start, end, signatures, options, limits):
    if not 0 < start < end <= len(lines):
        return
    if not re.fullmatch(r"\s*(`{3,}|~{3,})\s*(?:py|python|python3)\s*", lines[start - 1], re.I):
        return
    if not re.fullmatch(r"\s*(?:`{3,}|~{3,})\s*", lines[end - 1]):
        return
    names = {f"{pkg}.{cls}" for pkg, cls in signatures} | options.keys()

    def incomplete(reason):
        if any(name in block for name in options):
            limits.add("public_option_" + reason)
        if any(f"{pkg}.{cls}" in block for pkg, cls in signatures):
            limits.add("constructor_" + reason)

    block = "\n".join(lines[start:end - 1])
    if not any(name in block for name in names):
        return
    if len(block) > 16384:
        incomplete("budget")
        return
    # Preserve transcript coordinates but never interpret printed representations as calls.
    if block.lstrip("\n").startswith(">>> "):
        block = "\n".join(row[4:] if row.startswith((">>> ", "... ")) else ""
                          for row in block.split("\n"))
        if not any(name in block for name in names):
            return
    tree = _parse(block)
    if not tree:
        incomplete("unverified")
        return
    imports = {a for n in tree.body if isinstance(n, ast.Import) for a in n.names if not a.asname}
    shadowed = {pkg for pkg in {name.partition(".")[0] for name in names}
                if any(n not in imports for n in _bindings(tree, pkg))}
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        obj = call.func.value
        if not isinstance(obj, ast.Name) or obj.id in shadowed:
            continue
        if info := options.get(f"{obj.id}.{call.func.attr}"):
            yield start + call.lineno, info, "public_option"
        signature = signatures.get((obj.id, call.func.attr))
        if (signature and len(call.args) > signature[3] and all(k.arg for k in call.keywords)
                and not any(isinstance(a, ast.Starred) for a in call.args)):
            yield start + call.lineno, (*signature, f"{obj.id}.{call.func.attr}", len(call.args)), "constructor_arity"
