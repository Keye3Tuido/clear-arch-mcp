"""Java analysis: package and import declarations, top-level type declarations.

Imports resolve through an index of every ``.java`` file in the project keyed by its
declared package plus file name, so any source layout works (Maven, Gradle, flat).
``import static
a.b.C.m`` depends on ``a.b.C``. Unresolved imports are external, reported by full name
and by package prefix, so ``java.sql.*`` or ``org.springframework*`` patterns match.
Fully qualified references in code (``java.sql.Connection c``, ``new com.acme.db.Repo()``)
are found too: dotted names whose package is a project package or that start with a
well-known library root. Same-package classes are found by name without an import.
``import a.b.*`` counts only the classes of ``a.b`` the file actually names.

``uses`` report ``new X(...)``, ``extends``/``implements`` and annotations, mapped through
the imports, for DEP-04 and DEP-10.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _common as C  # noqa: E402

PACKAGE = re.compile(r"^[ \t]*package\s+([\w.]+)\s*;", re.M)
IMPORT = re.compile(r"^[ \t]*import\s+(static\s+)?([\w.]+)(\.\*)?\s*;", re.M)
TYPE = re.compile(r"((?:\b(?:public|protected|private|abstract|final|sealed|non-sealed|static|strictfp)\s+|@\w+(?:\([^)]*\))?\s+)*)"
                  r"\b(class|interface|enum|record|@interface)\s+([A-Za-z_]\w*)")
FQN = re.compile(r"(?<![\w.])((?:[a-z_][\w]*\.)+)([A-Z]\w*)")
LIB_ROOTS = ("java.", "javax.", "jakarta.", "org.", "com.", "io.", "net.", "android.", "kotlin.")
METHOD = re.compile(r"(?:public|protected)\s+(?:static\s+|final\s+|abstract\s+|synchronized\s+|default\s+)*"
                    r"(?:<[^>]*>\s*)?([\w.<>\[\],? ]+?)\s+(\w+)\s*\(([^)]*)\)")
MUTABLE_STATIC = re.compile(r"\bstatic\s+(?!final\b)(?:[\w.<>\[\],? ]+?)\s+(\w+)\s*[=;]")
INSTANCEOF = re.compile(r"\binstanceof\s+([A-Z]\w*)")


def _package(code: str) -> str:
    m = PACKAGE.search(code)
    return m.group(1) if m else ""


def index(root: Path) -> tuple[dict[str, str], dict[str, list[str]]]:
    by_name: dict[str, str] = {}
    by_pkg: dict[str, list[str]] = {}
    for f in C.walk(root, ["*.java"]):
        pkg = _package(C.strip_c_like(C.read_text(root / f), keep_strings=False))
        fq = f"{pkg}.{Path(f).stem}" if pkg else Path(f).stem
        by_name.setdefault(fq, f)
        by_pkg.setdefault(pkg, []).append(f)
    return by_name, by_pkg


IDENT = re.compile(r"(?<![\w.$])([A-Z][\w$]*)\b")
NEW = re.compile(r"\bnew\s+((?:[a-z_]\w*\.)*[A-Z][\w$]*)\s*(?:<[^>()]*>\s*)?\(")
HERITAGE = re.compile(r"\b(?:extends|implements)\s+([^{;]+?)\s*(?=\{|\bimplements\b)")
ANNOTATION = re.compile(r"(?<![\w$])@((?:[a-z_]\w*\.)*[A-Z][\w$]*)(?!\s*interface\b)")


def _strip_generics(s: str) -> str:
    prev = None
    while prev != s:
        prev, s = s, re.sub(r"<[^<>]*>", "", s)
    return s


def extract(root: Path, files: list[str], _req: dict) -> dict:
    by_name, by_pkg = index(root)
    out: dict[str, list[dict]] = {"files": [], "deps": [], "symbols": [], "external": [], "uses": []}
    for f in files:
        out["files"].append({"path": f})
        text = C.read_text(root / f, notes=out.setdefault("notes", []))
        code = C.strip_c_like(text, keep_strings=False)
        own_pkg = _package(code)
        pm = PACKAGE.search(code)
        skip_lines = {C.line_of(code, m.start()) for m in IMPORT.finditer(code)}
        if pm:
            skip_lines.add(C.line_of(code, pm.start()))
        tokens: dict[str, int] = {}
        for m in IDENT.finditer(code):
            line = C.line_of(code, m.start())
            if line not in skip_lines:
                tokens.setdefault(m.group(1), line)
        names: dict[str, tuple[str, str]] = {}  # simple name -> ("file", path) or ("ext", qualified name)

        def dep(to: str, line: int, kind: str) -> None:
            if to != f:
                out["deps"].append({"from": f, "to": to, "line": line, "kind": kind})

        for m in IMPORT.finditer(code):
            static, name, star = m.group(1), m.group(2), m.group(3)
            line = C.line_of(code, m.start())
            if star and not static:
                pkg_files = by_pkg.get(name, [])
                if not pkg_files:
                    out["external"].append({"from": f, "name": name + ".*", "line": line})
                # A wildcard depends only on the classes this file actually names.
                for t in pkg_files:
                    if Path(t).stem in tokens:
                        dep(t, line, "import")
                        names.setdefault(Path(t).stem, ("file", t))
                continue
            parts = name.split(".")
            cands = [".".join(parts[:i]) for i in range(len(parts), 0, -1)]  # nested and static members
            hit = next((by_name[c] for c in cands if c in by_name), None)
            if hit:
                dep(hit, line, "import")
            else:
                out["external"].append({"from": f, "name": name, "line": line})
            if not static:
                names[parts[-1]] = ("file", hit) if hit else ("ext", name)

        # Same-package classes need no import.
        for t in by_pkg.get(own_pkg, []):
            stem = Path(t).stem
            if t != f and stem in tokens:
                dep(t, tokens[stem], "same-package")
                names.setdefault(stem, ("file", t))

        seen_fq = set()
        for m in FQN.finditer(code):
            line = C.line_of(code, m.start())
            pkg, cls = m.group(1)[:-1], m.group(2)
            name = f"{pkg}.{cls}"
            if line in skip_lines or pkg == own_pkg or (name, line) in seen_fq:
                continue
            seen_fq.add((name, line))
            if name in by_name:
                dep(by_name[name], line, "qualified")
            elif pkg not in by_pkg and name.startswith(LIB_ROOTS):
                out["external"].append({"from": f, "name": name, "line": line})

        def use(kind: str, name: str, line: int) -> None:
            target: tuple[str, str] | None
            if "." in name:
                target = ("file", by_name[name]) if name in by_name else ("ext", name)
            else:
                target = names.get(name)
            if not target:
                return
            item = {"from": f, "line": line, "kind": kind, "name": name.split(".")[-1]}
            if target[0] == "file":
                if target[1] == f:
                    return
                item["to"] = target[1]
            else:
                item["external"] = [target[1]]
            out["uses"].append(item)

        for m in NEW.finditer(code):
            use("new", m.group(1), C.line_of(code, m.start()))
        for m in HERITAGE.finditer(code):
            for part in _strip_generics(m.group(1)).split(","):
                part = part.strip()
                if part:
                    use("extends", part, C.line_of(code, m.start()))
        for m in ANNOTATION.finditer(code):
            use("annotation", m.group(1), C.line_of(code, m.start()))

        depth_ok = _top_level_spans(code)
        for m in TYPE.finditer(code):
            if not depth_ok(m.start()):
                continue
            mods, kind, name = m.group(1), m.group(2), m.group(3)
            abstract = kind in ("interface", "@interface") or re.search(r"\babstract\b", mods) is not None
            brace = code.find("{", m.end())
            body = code[brace:C.matching_brace(code, brace)] if brace >= 0 else ""
            methods = len(re.findall(r"\w\s*\([^;{)]*\)\s*(?:throws[^;{]+)?[;{]", body)) if body else 0
            out["symbols"].append({"file": f, "name": name, "abstract": abstract, "methods": methods,
                                   "line": C.line_of(code, m.start())})
        facts = out.setdefault("facts", [])
        for m in METHOD.finditer(code):
            types = re.findall(r"\b[A-Z]\w*", m.group(1) + " " + m.group(3))
            if types:
                facts.append({"file": f, "line": C.line_of(code, m.start()), "kind": "signature",
                              "detail": {"name": m.group(2), "types": sorted(set(types))}})
        for m in MUTABLE_STATIC.finditer(code):
            facts.append({"file": f, "line": C.line_of(code, m.start()), "kind": "mutable_state",
                          "detail": f"static field {m.group(1)}"})
        facts += C.generic_facts(f, code, C.strip_c_like(text, keep_strings=True))
    return out


def _top_level_spans(code: str):
    """Predicate: is this offset at brace depth 0 (a top-level declaration)?"""
    depth_at = []
    d = 0
    for ch in code:
        depth_at.append(d)
        if ch == "{":
            d += 1
        elif ch == "}":
            d = max(0, d - 1)
    return lambda off: off < len(depth_at) and depth_at[off] == 0


def resolve_specs(root: Path, src: str, specs: list[str]) -> list[dict]:
    """Fully qualified names as written in an import (``com.acme.db.Repo`` or ``com.acme.db.*``)."""
    by_name, by_pkg = index(root)
    out = []
    for spec in specs:
        s = spec.strip()
        if s.endswith(".*"):
            files = by_pkg.get(s[:-2], [])
            out.append({"spec": spec, "file": files[0]} if files else {"spec": spec, "external": [s]})
            continue
        parts = s.split(".")
        hit = next((by_name[".".join(parts[:i])] for i in range(len(parts), 0, -1) if ".".join(parts[:i]) in by_name), None)
        out.append({"spec": spec, "file": hit} if hit else {"spec": spec, "external": [s]})
    return out


def checks(root: Path, files: list[str], req: dict) -> list:
    out = []
    for f in C.inner_layer_files(req, files):
        code = C.strip_c_like(C.read_text(root / f), keep_strings=False)
        for m in INSTANCEOF.finditer(code):
            out.append({"rule": "CLS-02", "file": f, "line": C.line_of(code, m.start()), "subject": m.group(1),
                        "severity": "warning", "message": f"instanceof {m.group(1)} in an inner layer",
                        "fix": "Use polymorphism on the interface instead of checking the concrete type."})
    return out
