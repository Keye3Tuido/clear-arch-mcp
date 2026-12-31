"""Python plugin: imports via the standard ``ast`` module.

A module name resolves to a project file when ``<source root>/<a/b>.py`` or
``<source root>/<a/b>/__init__.py`` exists. Source roots are the project root, ``src``
and ``lib``, then the script directory outside the importer's package hierarchy.
Relative imports resolve against the importing file's package. Anything
else is external and reported by its top-level name (``requests`` for ``requests.adapters``)
as well as its full dotted name, so forbidden patterns can use either.

A class counts as abstract when it derives from ``Protocol`` or ``ABC``, uses
``metaclass=ABCMeta``, or has an ``@abstractmethod``. Python interfaces are often
implicit, so abstractness is only a hint (see the rules document).

``uses`` report class bases, decorators and calls of imported capitalised names
(``Repo()``, taken as construction) for DEP-04 and DEP-10. ``importlib.import_module``
and ``__import__`` with a string literal count as imports; with any other argument the
file gets a note, because the target cannot be known from the source.
"""
import ast
from hashlib import sha256
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _common as C  # noqa: E402

ROOTS = ("", "src", "lib")
ABSTRACT_BASES = {"Protocol", "ABC", "typing.Protocol", "abc.ABC", "typing_extensions.Protocol"}


def _name(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_name(node.value)}.{node.attr}"
    if isinstance(node, ast.Subscript):
        return _name(node.value)
    return ""


def _abstract(cls: ast.ClassDef) -> bool:
    if any(_name(b) in ABSTRACT_BASES for b in cls.bases):
        return True
    if any(k.arg == "metaclass" and _name(k.value).endswith("ABCMeta") for k in cls.keywords):
        return True
    for item in cls.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if any(_name(d).endswith("abstractmethod") for d in item.decorator_list):
                return True
    return False


def _source_roots(root: Path, src: str) -> tuple[str, ...]:
    """A nested script can import siblings and packages beside it without a project-wide path."""
    directory = Path(src).parent
    while directory != directory.parent and C.rel(root, root / directory / "__init__.py"):
        directory = directory.parent
    base = directory.as_posix()
    return ROOTS if base == "." or base in ROOTS else (*ROOTS, base)


def _insertions(src: str, tree: ast.Module, notes: list[dict]) -> list[tuple[int, str]]:
    """Only unconditional, project-local paths. Never evaluate the script."""
    roots = []
    for stmt in tree.body:
        if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
            continue
        call = stmt.value
        if _name(call.func) != "sys.path.insert":
            continue
        if len(call.args) == 2 and not call.keywords and ast.unparse(call.args[0]) == "0":
            path = ast.unparse(call.args[1])
            for depth, parent in enumerate(Path(src).parents, 1):
                if path == "str(Path(__file__).resolve()" + ".parent" * depth + ")":
                    roots.insert(0, (stmt.lineno, parent.as_posix()))
                    break
            else:
                notes.append({"file": src, "line": stmt.lineno,
                              "message": "computed sys.path entry; import resolution may be incomplete"})
    return roots


def _resolve(root: Path, dotted: str, bases: tuple[str, ...]) -> str | None:
    parts = dotted.split(".")
    for base in bases:
        d = root / base if base else root
        for cand in (d.joinpath(*parts).with_suffix(".py"), d.joinpath(*parts).with_suffix(".pyi"),
                     d.joinpath(*parts, "__init__.py")):
            r = C.rel(root, cand)
            if r:
                return r
    return None


def _package_of(rel: str) -> list[str]:
    return rel.split("/")[:-1]


def _strip_root(parts: list[str]) -> list[str]:
    return parts[1:] if parts[:1] in (["src"], ["lib"]) else parts


def _annotation_names(node) -> list[str]:
    names = []
    for n in ast.walk(node) if node is not None else []:
        if isinstance(n, ast.Name):
            names.append(n.id)
        elif isinstance(n, ast.Attribute):
            names.append(_name(n))
    return names


def _public_names(f, tree):
    """Supply interface names and literal numeric defaults, never evaluate values or export strings."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            yield {"file": f, "line": node.lineno, "kind": "declaration", "detail": {"name": node.name}}
            args = node.args
            positional = [*args.posonlyargs, *args.args]
            defaults = list(zip(reversed(positional), reversed(args.defaults)))
            defaults.extend(zip(args.kwonlyargs, args.kw_defaults))
            for arg, value in defaults:
                if value is not None:
                    detail = {"name": node.name + "." + arg.arg, "aspect": "default"}
                    if isinstance(value, ast.Constant) and type(value.value) in (int, float, bool):
                        detail["value"] = str(value.value).lower()
                    yield {"file": f, "line": arg.lineno, "kind": "declaration", "detail": detail}
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id.isupper() and not target.id.startswith("_"):
                    detail = {"name": target.id, "aspect": "definition"}
                    if isinstance(node.value, ast.Constant) and type(node.value.value) in (int, float, bool):
                        detail["value"] = str(node.value.value).lower()
                    yield {"file": f, "line": target.lineno, "kind": "declaration", "detail": detail}


def _facts(f: str, tree, text: str) -> list[dict]:
    """Signatures of public functions (DEP-07), module-level mutable state (CLS-04),
    branch count and SQL text (BND-01, BND-03, BND-04)."""
    out = list(_public_names(f, tree))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            types = []
            for a in [*node.args.args, *node.args.kwonlyargs]:
                types += _annotation_names(a.annotation)
            types += _annotation_names(node.returns)
            if types:
                out.append({"file": f, "line": node.lineno, "kind": "signature",
                            "detail": {"name": node.name, "types": sorted(set(types))}})
        if isinstance(node, ast.Global):
            out.append({"file": f, "line": node.lineno, "kind": "mutable_state", "detail": "global " + ", ".join(node.names)})
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            value = node.value
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            name = target.id if isinstance(target, ast.Name) else ""
            if name and not name.isupper() and not name.startswith("__") and isinstance(value, (ast.List, ast.Dict, ast.Set, ast.Call)) \
                    and not (isinstance(value, ast.Call) and _name(value.func) in ("re.compile", "compile",
                             "frozenset", "tuple", "namedtuple", "TypeVar", "Path", "dataclass", "field")):
                out.append({"file": f, "line": node.lineno, "kind": "mutable_state", "detail": f"module variable {name}"})
    out += C.generic_facts(f, _strip_py(text), text)
    return out


def _strip_py(text: str) -> str:
    import io
    import tokenize
    keep = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type not in (tokenize.COMMENT, tokenize.STRING):
                keep.append(tok.string)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return text
    return " ".join(keep)


# Reading process configuration and touching files are I/O details (DEP-05).
ENV_READS = {"os.environ", "os.getenv", "os.environb", "os.getenvb"}
PATH_IO = {"read_text", "write_text", "read_bytes", "write_bytes"}


def _dynamic(node) -> tuple[str | None, bool]:
    """(module, is_dynamic_import) for importlib.import_module(...) / __import__(...)."""
    if not isinstance(node, ast.Call):
        return None, False
    fn = _name(node.func)
    if fn not in ("importlib.import_module", "import_module", "__import__"):
        return None, False
    arg = node.args[0] if node.args else None
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value, True
    return None, True


def _extract(sources) -> dict:
    out: dict[str, list[dict]] = {"files": [], "deps": [], "symbols": [], "external": [], "uses": [], "notes": []}
    for f, text, lookup in sources:
        out["files"].append({"path": f})
        try:
            tree = ast.parse(text, filename=f)
        except SyntaxError as e:
            out["notes"].append({"file": f, "line": e.lineno or 0,
                                 "message": f"could not parse this file ({e.msg}); its imports were not checked"})
            continue
        insertions = _insertions(f, tree, out["notes"])

        def resolve(name, line):
            return lookup(name, tuple(base for start, base in insertions if start < line))

        pkg = _strip_root(_package_of(f))
        refs: list[tuple[str, int]] = []
        bound: dict[str, str] = {}  # local name -> dotted origin ("shop.web.views.View")
        for node in ast.walk(tree):
            mod, dyn = _dynamic(node)
            if dyn and isinstance(node, ast.Call):
                if mod and not mod.startswith("."):
                    refs.append((mod, node.lineno))
                else:
                    out["notes"].append({"file": f, "line": node.lineno,
                                         "message": "dynamic import with a computed name; its target is not checked"})
            if isinstance(node, ast.Import):
                refs += [(a.name, node.lineno) for a in node.names]
                for a in node.names:
                    bound[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = pkg[: len(pkg) - (node.level - 1)] if node.level > 1 else pkg
                    mod = ".".join([*base, *(node.module.split(".") if node.module else [])])
                else:
                    mod = node.module or ""
                # "from pkg import mod" may name a submodule; prefer it when it exists.
                for a in node.names:
                    sub = f"{mod}.{a.name}" if mod else a.name
                    refs.append((sub if resolve(sub, node.lineno) else mod, node.lineno))
                    bound[a.asname or a.name] = sub
            elif isinstance(node, ast.ClassDef):
                methods = [n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
                out["symbols"].append({"file": f, "name": node.name, "abstract": _abstract(node),
                                       "methods": len(methods), "line": node.lineno})
        out.setdefault("facts", []).extend(_facts(f, tree, text))

        def origin(expr) -> str | None:
            name = _name(expr)
            if not name:
                return None
            head, _, rest = name.partition(".")
            if head not in bound:
                return None
            return bound[head] + ("." + rest if rest else "")

        def add_use(kind: str, expr, line: int) -> None:
            dotted = origin(expr)
            if not dotted:
                return
            parts = dotted.split(".")
            hit = next((h for i in range(len(parts), 0, -1) if (h := resolve(".".join(parts[:i]), line))), None)
            item = {"from": f, "line": line, "kind": kind, "name": parts[-1]}
            if hit:
                if hit == f:
                    return
                item["to"] = hit
            else:
                item["external"] = sorted({parts[0], ".".join(parts[:-1]) or parts[0], dotted})
            out["uses"].append(item)

        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for b in node.bases:
                    add_use("extends", b, node.lineno)
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in node.decorator_list:
                    add_use("annotation", d.func if isinstance(d, ast.Call) else d, d.lineno)
            if isinstance(node, ast.Call) and _name(node.func).split(".")[-1][:1].isupper():
                add_use("new", node.func, node.lineno)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open" \
                    and "open" not in bound:
                out["external"].append({"from": f, "name": "builtins.open", "line": node.lineno})
            if isinstance(node, (ast.Attribute, ast.Name)) and origin(node) in ENV_READS \
                    and not isinstance(getattr(node, "ctx", None), ast.Store):
                out["external"].append({"from": f, "name": origin(node), "line": node.lineno})
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in PATH_IO:
                out.setdefault("facts", []).append({"file": f, "line": node.lineno, "kind": "file_io",
                                                    "detail": f".{node.func.attr}()"})

        seen = set()
        lines_seen = set()
        for mod, line in refs:
            if not mod or (mod, line) in seen:
                continue
            seen.add((mod, line))
            target = resolve(mod, line)
            if target and target != f:
                out["deps"].append({"from": f, "to": target, "line": line, "kind": "import"})
            elif not target:
                top = mod.split(".")[0]
                out["external"].append({"from": f, "name": top, "line": line})
                if top != mod:
                    out["external"].append({"from": f, "name": mod, "line": line})
                lines_seen.add(line)
    return out


def extract(root: Path, files: list[str], request: dict) -> dict:
    cached = request.get("python_cache")
    # Memoize probe results within this invocation as import names often recur.
    resolved = {}

    def resolver_for(src):
        bases = _source_roots(root, src)

        def resolve(name, extra):
            key = extra + bases, name
            if key not in resolved:
                resolved[key] = _resolve(root, name, key[0])
            return resolved[key]

        return resolve

    if cached is None:
        notes: list[dict] = []
        graph = _extract((f, C.read_text(root / f, notes=notes), resolver_for(f)) for f in files)
        graph["notes"].extend(notes)
        return graph

    result: dict[str, list[object]] = {}
    for f in dict.fromkeys(files):
        notes = []
        source = C.read_text(root / f, notes=notes)
        if notes:
            # A read failure must never match a cached empty file, in either direction.
            result[f] = [None, {}, {"files": [{"path": f}], "notes": notes}]
            continue
        digest = sha256(source.encode("utf-8")).hexdigest()
        resolve = resolver_for(f)
        previous = cached.get(f)
        if previous and digest == previous[0] and all(
            resolve(name, tuple(extra)) == target for name, extra, target in previous[1]
        ):
            continue

        probes = {}

        def record(name, extra):
            probes[name, extra] = resolve(name, extra)
            return probes[name, extra]

        graph = _extract([(f, source, record)])
        result[f] = [digest, [(name, extra, dst) for (name, extra), dst in probes.items()], graph]
    return {"python_cache_updates": result}


def resolve_specs(root: Path, src: str, specs: list[str]) -> list[dict]:
    """Dotted module names (``shop.db``) or relative ones (``..db``), as written in an import."""
    pkg = _strip_root(_package_of(src))
    bases = _source_roots(root, src)
    if C.rel(root, root / src):
        try:
            tree = ast.parse(C.read_text(root / src))
            bases = tuple(base for _, base in _insertions(src, tree, [])) + bases
        except SyntaxError:
            pass
    out = []
    for spec in specs:
        s = spec.strip()
        if s.startswith("."):
            level = len(s) - len(s.lstrip("."))
            base = pkg[: len(pkg) - (level - 1)] if level > 1 else pkg
            s = ".".join([*base, *[p for p in s.lstrip(".").split(".") if p]])
        target = _resolve(root, s, bases) if s else None
        out.append({"spec": spec, "file": target} if target else
                   {"spec": spec, "external": sorted({s.split(".")[0], s})})
    return out


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "resolve":
        C.run_resolve(resolve_specs)
    else:
        C.run_plugin(extract)
