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


def highlight_checks(facts, dirty, edited, public, read, limits):
    """Read only changed examples or edited selectors, once per file within a shared byte cap."""
    cache, checks = {}, {}
    budget = 256 * 1024
    for f in facts:
        d = f["detail"]
        if (f["kind"] != "doc.link" or d.get("syntax") != "include" or d.get("status") != "resolved"
                or not d.get("highlight")):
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
        selector = d["highlight"]
        if not isinstance(selector, str) or len(selector) > 512 or not re.fullmatch(
                r"[1-9]\d{0,6}(?::[1-9]\d{0,6})?(?:,[1-9]\d{0,6}(?::[1-9]\d{0,6})?){0,31}", selector):
            limits.add("highlight_unverified")
            continue
        ranges = [tuple(map(int, span.split(":"))) for span in selector.split(",")]
        if any(not 1 <= span[0] <= span[-1] <= length for span in ranges):
            checks[key] = {"example_lines": length}
        elif len(ranges) == 1 and len(ranges[0]) == 1 and (params := sites.get(ranges[0][0])):
            checks[key] = {"parameter_lines": params}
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
