"""JavaScript and TypeScript analysis shared by the ``javascript`` and ``typescript`` plugins.

Dependencies come from static ``import``/``export ... from``, side-effect ``import 'x'``,
``require('x')`` and ``import('x')`` with a string literal. Relative specifiers resolve
against the importing file, trying the usual extensions and ``index`` files; a ``.js``
specifier also matches the ``.ts`` source next to it (TypeScript ESM style). Aliases come
from ``compilerOptions.baseUrl`` and ``paths`` in ``tsconfig.json`` or ``jsconfig.json``
at the project root. Anything unresolved is external, reported by package name
(``react``, ``@scope/pkg``, ``node:fs``) and by full specifier.

A type counts as abstract when it is a TypeScript ``interface`` or ``abstract class``.
Plain JavaScript has no declared interfaces, so its abstractness is only a hint.

``uses`` report ``new X()``, ``class A extends X`` and decorators ``@X``, mapped through
the file's import and require bindings, for DEP-04 and DEP-10. ``/// <reference path>``
lines count as dependencies.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import _common as C

EXTS = (".ts", ".tsx", ".mts", ".cts", ".d.ts", ".js", ".jsx", ".mjs", ".cjs")
SPEC = r"""(['"])([^'"\n]+)\1"""
PATTERNS = [
    re.compile(r"(?<![.\w$])import\s+(?:type\s+)?[\w$*{}\s,]+?\s+from\s*" + SPEC),
    re.compile(r"(?<![.\w$])export\s+(?:type\s+)?(?:\*(?:\s+as\s+[\w$]+)?|\{[^}]*\})\s*from\s*" + SPEC),
    re.compile(r"(?<![.\w$])import\s*" + SPEC),
    re.compile(r"(?<![.\w$])require\s*\(\s*" + SPEC + r"\s*\)"),
    re.compile(r"(?<![.\w$])import\s*\(\s*" + SPEC + r"\s*\)"),
]
NSPEC = r"""(?P<q>['"])(?P<spec>[^'"\n]+)(?P=q)"""
IMPORT_BINDINGS = re.compile(r"(?<![.\w$])import\s+(?:type\s+)?([\w$]+)?\s*,?\s*(?:\{([^}]*)\}|\*\s*as\s+([\w$]+))?"
                             r"\s*from\s*" + NSPEC)
REQUIRE_BINDINGS = re.compile(r"(?<![.\w$])(?:const|let|var)\s+(?:([\w$]+)|\{([^}]*)\})\s*=\s*require\s*\(\s*" + NSPEC + r"\s*\)")
NEW = re.compile(r"(?<![\w$.])new\s+([A-Za-z_$][\w$]*)(?:\s*\.\s*([A-Za-z_$][\w$]*))?")
EXTENDS = re.compile(r"\bclass\s+[\w$]*\s*(?:<[^>{]*>)?\s*extends\s+([A-Za-z_$][\w$]*)(?:\s*\.\s*([A-Za-z_$][\w$]*))?")
DECORATOR = re.compile(r"(?<![\w$.@])@([A-Za-z_$][\w$]*)(?:\s*\.\s*([A-Za-z_$][\w$]*))?")
REFERENCE = re.compile(r"^[ \t]*///[ \t]*<reference[ \t]+path[ \t]*=[ \t]*(['\"])([^'\"]+)\1", re.M)
TYPE = re.compile(r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(abstract\s+)?(class|interface)\s+([A-Za-z_$][\w$]*)", re.M)
EXPORTED_FN = re.compile(r"^[ \t]*export\s+(?:async\s+)?(?:function\s+(\w+)\s*(?:<[^>]*>)?\s*\(([^)]*)\)\s*(?::\s*([^{=]+))?"
                         r"|const\s+(\w+)\s*=\s*(?:async\s*)?\(([^)]*)\)\s*(?::\s*([^=]+))?=>)", re.M)
MUTABLE_TOP = re.compile(r"^(?:export\s+)?let\s+(\w+)|^(?:export\s+)?(?:const|var)\s+(\w+)\s*(?::[^=]+)?=\s*(?:\[|\{|new\s+Map|new\s+Set)", re.M)
INSTANCEOF = re.compile(r"\binstanceof\s+([A-Z][\w$]*)")


def _json_with_comments(text: str) -> dict:
    code = C.strip_c_like(text, keep_strings=True, char_literals=False)
    code = re.sub(r",(\s*[}\]])", r"\1", code)
    try:
        data = json.loads(code)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _load_tsconfig(path: Path, seen: set[Path]) -> dict:
    """compilerOptions with relative ``extends`` chains followed; baseUrl made absolute."""
    path = path.resolve()
    if path in seen or not path.is_file():
        return {}
    seen.add(path)
    data = _json_with_comments(C.read_text(path))
    opts: dict = {}
    ext = data.get("extends")
    for e in ext if isinstance(ext, list) else [ext] if isinstance(ext, str) else []:
        if e.startswith("."):
            cand = path.parent / e
            opts.update(_load_tsconfig(cand if cand.suffix == ".json" else cand.with_name(cand.name + ".json"), seen))
    own = data.get("compilerOptions") or {}
    if isinstance(own.get("baseUrl"), str):
        own = {**own, "baseUrl": str(path.parent / own["baseUrl"])}
    if "paths" in own and "baseUrl" not in own and "baseUrl" not in opts:
        own = {**own, "baseUrl": str(path.parent)}
    opts.update(own)
    return opts


def aliases(root: Path) -> tuple[Path | None, list[tuple[str, list[str]]]]:
    for name in ("tsconfig.json", "jsconfig.json"):
        p = root / name
        if p.is_file():
            opts = _load_tsconfig(p, set())
            base = Path(opts["baseUrl"]) if isinstance(opts.get("baseUrl"), str) else None
            paths = opts.get("paths") or {}
            pairs = [(k, [t for t in v if isinstance(t, str)]) for k, v in paths.items() if isinstance(v, list)]
            # Longest prefix first, as the compiler does.
            pairs.sort(key=lambda kv: -len(kv[0].split("*")[0]))
            return base, pairs
    return None, []


def _try(root: Path, base: Path) -> str | None:
    cands = [base]
    s = str(base)
    for js, ts in ((".js", (".ts", ".tsx")), (".jsx", (".tsx",)), (".mjs", (".mts",)), (".cjs", (".cts",))):
        if s.endswith(js):
            cands += [Path(s[: -len(js)] + t) for t in ts]
    cands += [Path(s + e) for e in EXTS]
    cands += [base / ("index" + e) for e in EXTS]
    for c in cands:
        r = C.rel(root, c)
        if r:
            return r
    return None


def resolve(root: Path, src: str, spec: str, base_url: Path | None, paths) -> str | None:
    if spec.startswith("/"):
        return _try(root, root / C.norm(spec.lstrip("/")))
    if spec.startswith("."):
        return _try(root, root / C.norm(str(Path(src).parent / spec)))
    for pattern, targets in paths:
        prefix, star, suffix = pattern.partition("*")
        if star:
            if not (spec.startswith(prefix) and spec.endswith(suffix)) or len(spec) < len(prefix) + len(suffix):
                continue
            middle = spec[len(prefix): len(spec) - len(suffix)]
        elif spec != pattern:
            continue
        else:
            middle = ""
        for t in targets:
            hit = _try(root, (base_url or root) / t.replace("*", middle))
            if hit:
                return hit
    if base_url:
        return _try(root, base_url / spec)
    return None


def package_name(spec: str) -> str:
    if spec.startswith("/"):
        return spec  # An unresolved web-root import has no package prefix.
    if spec.startswith("@"):
        return "/".join(spec.split("/")[:2])
    return spec.split("/")[0]


def _binding_names(named: str) -> list[str]:
    out = []
    for part in named.split(","):
        part = re.sub(r"^\s*type\s+", "", part).strip()
        if not part:
            continue
        local = re.split(r"\s+as\s+|\s*:\s*", part)[-1].strip()
        if re.fullmatch(r"[\w$]+", local):
            out.append(local)
    return out


def _bindings(root: Path, f: str, code: str, base_url, paths) -> dict[str, dict]:
    """Local name -> {"to": file} or {"external": [names]} for imported and required bindings."""
    out: dict[str, dict] = {}

    def target(spec: str) -> dict:
        hit = resolve(root, f, spec, base_url, paths)
        return {"to": hit} if hit else {"external": sorted({package_name(spec), spec})}

    for m in IMPORT_BINDINGS.finditer(code):
        tgt = target(m.group("spec"))
        for local in [m.group(1), m.group(3), *_binding_names(m.group(2) or "")]:
            if local:
                out[local] = tgt
    for m in REQUIRE_BINDINGS.finditer(code):
        tgt = target(m.group("spec"))
        for local in [m.group(1), *_binding_names(m.group(2) or "")]:
            if local:
                out[local] = tgt
    return out


def extract(root: Path, files: list[str], _req: dict) -> dict:
    base_url, paths = aliases(root)
    out: dict = {"files": [], "deps": [], "symbols": [], "external": [], "uses": []}
    for f in files:
        text = C.read_text(root / f, notes=out.setdefault("notes", []))
        out["files"].append({"path": f})
        code = C.strip_c_like(text, keep_strings=True, extra_quotes="`", regex_literals=True, blank_quotes="`")
        bare = C.strip_c_like(text, keep_strings=False, extra_quotes="`", regex_literals=True)
        seen = set()
        for pat in PATTERNS:
            for m in pat.finditer(code):
                # Skip matches that start inside a string literal ("import x from 'y'" as text).
                if bare[m.start()] != code[m.start()]:
                    continue
                spec, line = m.group(2), C.line_of(code, m.start())
                if (spec, line) in seen:
                    continue
                seen.add((spec, line))
                target = resolve(root, f, spec, base_url, paths)
                if target and target != f:
                    out["deps"].append({"from": f, "to": target, "line": line, "kind": "import"})
                elif not target:
                    pkg = package_name(spec)
                    out["external"].append({"from": f, "name": pkg, "line": line})
                    if pkg != spec:
                        out["external"].append({"from": f, "name": spec, "line": line})
        for m in REFERENCE.finditer(text):
            hit = _try(root, root / C.norm(str(Path(f).parent / m.group(2))))
            if hit and hit != f:
                out["deps"].append({"from": f, "to": hit, "line": C.line_of(text, m.start()), "kind": "reference"})
        binds = _bindings(root, f, code, base_url, paths)
        for kind, pat in (("new", NEW), ("extends", EXTENDS), ("annotation", DECORATOR)):
            for m in pat.finditer(bare):
                tgt = binds.get(m.group(1))
                if not tgt or tgt.get("to") == f:
                    continue
                name = m.group(2) or m.group(1)
                out["uses"].append({"from": f, "line": C.line_of(bare, m.start()), "kind": kind, "name": name, **tgt})
        for m in TYPE.finditer(bare):
            brace = bare.find("{", m.end())
            body = bare[brace:C.matching_brace(bare, brace)] if brace >= 0 else ""
            methods = len(re.findall(r"^\s*(?:public\s+|private\s+|protected\s+|static\s+|async\s+|abstract\s+|readonly\s+)*"
                                     r"\w+\s*\??\s*\([^)]*\)", body, re.M))
            out["symbols"].append({"file": f, "name": m.group(3), "line": C.line_of(bare, m.start()),
                                   "abstract": m.group(2) == "interface" or bool(m.group(1)), "methods": methods})
        facts = out.setdefault("facts", [])
        for m in EXPORTED_FN.finditer(bare):
            name = m.group(1) or m.group(4)
            types = re.findall(r"\b[A-Z]\w*", " ".join(x or "" for x in (m.group(2), m.group(3), m.group(5), m.group(6))))
            if types:
                facts.append({"file": f, "line": C.line_of(bare, m.start()), "kind": "signature",
                              "detail": {"name": name, "types": sorted(set(types))}})
        for m in MUTABLE_TOP.finditer(bare):
            name = m.group(1) or m.group(2)
            line_end = bare.find("\n", m.end())
            stmt = bare[m.start(): line_end if line_end >= 0 else len(bare)]
            if m.group(2) and (name.isupper() or "as const" in stmt or "Object.freeze" in stmt):
                continue  # constant by convention or frozen
            facts.append({"file": f, "line": C.line_of(bare, m.start()), "kind": "mutable_state",
                          "detail": f"module variable {name}"})
        facts += C.generic_facts(f, bare, code)
    return out


def resolve_specs(root: Path, src: str, specs: list[str]) -> list[dict]:
    base_url, paths = aliases(root)
    out = []
    for spec in specs:
        s = spec.strip().strip("'\"")
        target = resolve(root, src, s, base_url, paths)
        out.append({"spec": spec, "file": target} if target else
                   {"spec": spec, "external": sorted({package_name(s), s})})
    return out


def checks(root: Path, files: list[str], req: dict) -> list:
    out = []
    for f in C.inner_layer_files(req, files):
        code = C.strip_c_like(C.read_text(root / f), keep_strings=False, extra_quotes="`", regex_literals=True)
        for m in INSTANCEOF.finditer(code):
            out.append({"rule": "CLS-02", "file": f, "line": C.line_of(code, m.start()), "subject": m.group(1),
                        "severity": "warning", "message": f"instanceof {m.group(1)} in an inner layer",
                        "fix": "Use polymorphism on the interface instead of checking the concrete type."})
    return out
