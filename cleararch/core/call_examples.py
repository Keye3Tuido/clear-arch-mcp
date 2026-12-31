"""Compare selected Python constructor calls without importing project or example code."""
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
