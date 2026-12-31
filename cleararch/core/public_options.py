"""Locate public subclasses when their base gains an exported configuration type."""
import ast
import re


def _imports(tree, path):
    parts = path.removesuffix(".py").split("/")
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom) or not node.module or not 0 < node.level < len(parts):
            continue
        module = "/".join(parts[:-node.level] + node.module.split(".")) + ".py"
        for alias in node.names:
            if not alias.asname:
                yield alias.name, module


def _unique_imports(tree, path):
    imports = {}
    for name, module in _imports(tree, path):
        imports[name] = module if name not in imports else None
    return imports


def _exports(tree, path, lines):
    names = [n.value for n in tree.body if isinstance(n, ast.Assign) and len(n.targets) == 1
             and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "__all__"]
    if len(names) != 1 or not isinstance(names[0], (ast.List, ast.Tuple)):
        return {}, {}
    public = {n.value: n.lineno for n in names[0].elts
              if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    origins = {name: mod for name, mod in _unique_imports(tree, path).items() if mod and name in public}
    return origins, {name: mod for name, mod in origins.items() if (path, public[name]) in lines}


def _under(source, module):
    return module and (source == module or source.startswith(module.removesuffix(".py") + "/"))


def _parameters(tree, path, base, lines, types):
    imported = {name for name, mod in _unique_imports(tree, path).items() if mod and types.get(name) == mod}
    for cls in tree.body:
        if not isinstance(cls, ast.ClassDef) or cls.name != base:
            continue
        for method in cls.body:
            if not isinstance(method, ast.FunctionDef) or method.name != "__init__":
                continue
            for arg in method.args.args[1:] + method.args.kwonlyargs:
                if (path, arg.lineno) not in lines:
                    continue
                hint = arg.annotation
                if isinstance(hint, ast.BinOp) and isinstance(hint.op, ast.BitOr) and (
                        isinstance(hint.right, ast.Constant) and hint.right.value is None):
                    hint = hint.left
                if isinstance(hint, ast.Name) and hint.id in imported:
                    yield arg.lineno, arg.arg, hint.id


def bind(graph, lines, code, files, read, limits):
    """Use resolved inheritance edges and the existing four-file contract budget."""
    parsed = {}

    def parse(path):
        if path in parsed:
            return parsed[path]
        parsed[path] = None
        if path not in files:
            if len(files) >= 4:
                limits.add("public_option_budget")
                return
            files[path] = read(path).decode("utf-8-sig", "replace").split("\n")
        try:
            if files[path] and any(files[path]):
                parsed[path] = ast.parse("\n".join(files[path]))
                return parsed[path]
        except (SyntaxError, ValueError, RecursionError, OverflowError):
            pass
        limits.add("public_option_unverified")

    result = {}
    changed_paths = {p for p, _ in lines}
    for path in sorted(code & changed_paths):
        match = re.fullmatch(r"(?:src/)?([a-zA-Z]\w*)/__init__\.py", path)
        if not match:
            continue
        prefix = path.removesuffix("__init__.py")
        symbols = {(s.file, s.line): s.name for s in graph.symbols
                   if s.file.startswith(prefix) and s.file.endswith(".py")}
        edited = {(p, name) for (p, n), name in symbols.items() if p in code and (p, n) in lines}
        if not edited:
            continue
        bases = {}
        for use in graph.uses:
            if (use.kind == "extends" and use.dst in code and use.dst in changed_paths and use.dst.startswith(prefix)
                    and (child := symbols.get((use.src, use.line)))):
                bases.setdefault((use.dst, use.name), set()).add((child, use.src))
        if not bases or not (tree := parse(path)):
            continue
        public, changed = _exports(tree, path, lines)
        types = {name: p for name, p in changed.items() if (p, name) in edited}
        if not types:
            continue
        package = match[1] + "."
        for (source, base), children in sorted(bases.items()):
            related = {child for child, src in children if _under(src, public.get(child))}
            if not related or not _under(source, public.get(base)) or not (tree := parse(source)):
                continue
            for at, parameter, name in _parameters(tree, source, base, lines, types):
                for child in sorted(related):
                    if len(result) >= 16:
                        limits.add("public_option_budget")
                        return {label: info for label, info in result.items() if info}
                    label = package + child
                    item = (source, at, label, package + base, parameter, package + name)
                    if result.setdefault(label, item) != item:
                        result[label] = None
                        limits.add("public_option_unverified")
    return {label: info for label, info in result.items() if info}


def locations(facts, options, current):
    """Locate API headings and list entries without reopening the manuals."""
    items, headings, ignored = set(), {}, set()
    for f in facts:
        if f["kind"] != "doc.unit":
            continue
        path, line, d = f["file"], f["line"], f["detail"]
        if d.get("section_role"):
            ignored.add((path, d["section"]))
        if (path, d["section"]) in ignored:
            continue
        if d["type"] == "item":
            items.add((path, line))
        elif d["type"] == "heading" and (label := d["title"].strip("`")) in options and current(path):
            headings[path, line] = options[label]
    for f in facts:
        if f["kind"] == "doc.mention" and (label := f["detail"]["name"]) in options:
            key = f["file"], f["line"]
            if key in items and current(key[0]):
                headings[key] = options[label]
    return headings
