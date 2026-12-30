"""C and C++ analysis shared by the ``c`` and ``cpp`` plugins. Standard library only.

Dependencies come from ``#include`` lines. Quoted includes are looked up next to the
including file, then in the include directories; angle includes only in the include
directories. Include directories are taken from ``compile_commands.json`` when present
(``-I``, ``-iquote``, ``-isystem``), otherwise every directory named ``include`` plus the
project root and ``src``. Without configured search paths, unmatched quoted headers are
also matched by unique path suffix. Ambiguous matches are reported without guessing.
Directories outside the project are ignored, so system and
third-party headers become external references, matched against forbidden lists.

Backslashes in include paths are treated as ``/``. External header names are reported
lower-cased, because Windows and macOS headers are matched case-insensitively
(``<Windows.h>`` and ``<windows.h>`` are the same file there).

``uses`` report ``new X`` and base classes whose type is declared in a directly
included project header, for DEP-04. ``#include MACRO`` lines cannot be resolved and
are reported as notes.

Known limits: no preprocessing (``#if`` branches are all read, except ``#if 0`` blocks),
macros used as include targets are skipped, and class templates are counted like classes.
"""
from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import _common as C

INCLUDE = re.compile(r'^[ \t]*#[ \t]*(?:include|include_next|import)[ \t]*([<"])([^>"\n]+)[>"]', re.M)
TYPE_DEF = re.compile(
    r"(?<![\w:])(class|struct|union)\s+"
    r"(?:(?:\[\[[^\]]*\]\]|alignas\s*\([^)]*\)|[A-Z_][A-Z0-9_]*)\s+(?!final\b|:|\{))*"
    r"([A-Za-z_]\w*)\s*(?:final\s*)?(?::[^;{}()]*)?\{")
TYPEDEF_ANON = re.compile(r"\btypedef\s+(?:struct|union)\s*\{")
ACCESS = re.compile(r"\b(?:public|protected|private)\s*:(?!:)")
NEUTRAL = re.compile(r"^(?:using|typedef|friend|static_assert|enum|struct|class|union|template)\b")
FUNC_PTR = re.compile(r"\(\s*\*\s*\w+\s*\)\s*\(")
PURE = re.compile(r"=\s*0\s*$")
DELETED = re.compile(r"=\s*(?:delete|default)\s*$")
CONDITIONAL = re.compile(r"^[ \t]*#[ \t]*(?:if|ifdef|ifndef|elif|elifdef|elifndef)\b(.*)$", re.M)
PLATFORM_MACRO = re.compile(
    r"\b(_WIN32|_WIN64|WIN32|_WINDOWS|__WINDOWS__|__APPLE__|__MACH__|__linux__|linux|__ANDROID__|ANDROID"
    r"|__unix__|__FreeBSD__|__QNX__|__ZEPHYR__|_POSIX_VERSION|__EMSCRIPTEN__|ARDUINO|ESP_PLATFORM|ESP32"
    r"|STM32\w*|_MSC_VER|__GNUC__|__clang__|__arm__|__aarch64__|__x86_64__|__i386__|_M_X64|_M_IX86|_M_ARM64"
    r"|TARGET_OS_\w+|TARGET_IPHONE_\w*|PLATFORM_\w+|BOARD_\w+|CC_TARGET_PLATFORM)\b")
MACRO_INCLUDE = re.compile(r'^[ \t]*#[ \t]*include[ \t]+([A-Za-z_]\w*)', re.M)
NEW = re.compile(r"\bnew\s+(?:\(\s*\w+\s*\)\s*)?((?:\w+::)*\w+)")
BASES = re.compile(r"(?<![\w:])(?:class|struct)\s+\w+\s*(?:final\s*)?:([^;{()]*)\{")
CHIP_EXT = re.compile(r"\b(__attribute__\s*\(\(\s*(?:section|interrupt|isr|naked|packed)\b[^)]*\)\)|__interrupt\b|"
                      r"__irq\b|__far\b|__near\b|__xdata\b|__code\b|__sfr\b|__asm\b|asm\s*volatile\b|__packed\b|"
                      r"#\s*pragma\s+(?:vector|interrupt|location|section))")
STATIC_MUTABLE = re.compile(r"^[ \t]*static\s+(?!const\b|constexpr\b|inline\b|void\b|\w+\s*\()(?:[\w:<>*& ]+?)\s+(\w+)\s*(?:\[[^\]]*\])?\s*(?:=[^;(]*)?;", re.M)
IF0 = re.compile(r"^[ \t]*#[ \t]*if[ \t]+0\b.*?^[ \t]*#[ \t]*(?:else|elif|endif)\b", re.M | re.S)
DYNAMIC_CAST = re.compile(r"\bdynamic_cast\s*<\s*([\w:]+)")


# ---------------------------------------------------------------- include directories

def _compile_db(root: Path) -> Path | None:
    for cand in (root / "compile_commands.json", root / "build" / "compile_commands.json"):
        if cand.is_file():
            return cand
    return None


def _flags_dirs(args: list[str], cwd: Path) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    quote, normal, system = [], [], []
    i = 0
    while i < len(args):
        a = args[i]
        for flag in ("-I", "-iquote", "-isystem", "/I"):
            if a == flag and i + 1 < len(args):
                value = args[i + 1]
                i += 1
            elif a.startswith(flag) and len(a) > len(flag):
                value = a[len(flag):]
            else:
                continue
            bucket = quote if flag == "-iquote" else system if flag == "-isystem" else normal
            bucket.append(cwd / value)
            break
        i += 1
    return tuple(quote + normal + system), tuple(normal + system)


def include_dirs(root: Path):
    """Keep compiler search orders separate, sharing normalized directories and command variants."""
    commands = {}
    dirs: list[Path] = []
    angle_dirs: set[Path] = set()
    db = _compile_db(root)
    if db:
        try:
            entries = json.loads(db.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            entries = []
        for e in entries if isinstance(entries, list) else []:
            if not isinstance(e, dict):
                continue
            try:
                args = e.get("arguments") or shlex.split(e.get("command") or "")
                if isinstance(args, list) and all(isinstance(arg, str) for arg in args):
                    cwd = root / (e.get("directory") or ".")
                    quoted, angled = _flags_dirs(args, cwd)
                    dirs.extend(quoted)
                    angle_dirs.update(angled)
                    if e.get("file"):
                        unit = (cwd / e["file"]).resolve().relative_to(root).as_posix()
                        commands.setdefault((unit, True), set()).add(quoted)
                        commands.setdefault((unit, False), set()).add(angled)
            except (TypeError, ValueError, OSError, RuntimeError):
                continue
    valid = {}
    for d in dict.fromkeys(dirs):
        try:
            r = d.resolve()
            if r.is_dir():
                valid[d] = r
        except (OSError, ValueError):
            continue
    out = [d for d in dict.fromkeys(valid.values()) if d.is_relative_to(root)]
    orders = {order: tuple(dict.fromkeys(valid[d] for d in order if d in valid))
              for order in {order for group in commands.values() for order in group}}
    per_file = {f: tuple(sorted({orders[order] for order in group})) for f, group in commands.items()}
    configured = bool(out)
    # A directory used exclusively with -iquote cannot resolve <...>, even
    # when we have no command for this particular header.
    angled = {valid[d] for d in angle_dirs if d in valid}
    defaults = [d for d in (root / "src", root) if d.is_dir() and d not in out]
    search = {True: out + defaults, False: [d for d in out if d in angled] + defaults}
    inferred = sorted(p for p in root.rglob("include") if p.is_dir() and not _hidden(root, p) and p not in out)
    return search, inferred, configured, per_file


def _hidden(root: Path, p: Path) -> bool:
    return any(part.startswith(".") or part in C.SKIP_DIRS for part in p.relative_to(root).parts)


# ---------------------------------------------------------------- types

def _members(body: str) -> list[tuple[str, bool]]:
    """Top-level statements of a class body: (text, ended_with_a_braced_body)."""
    stmts: list[tuple[str, bool]] = []
    cur: list[str] = []
    depth = 0
    for ch in body:
        if ch == "{":
            depth += 1
            continue
        if ch == "}":
            depth -= 1
            if depth == 0:
                stmts.append(("".join(cur).strip(), True))
                cur = []
            continue
        if depth:
            continue
        if ch == ";":
            stmts.append(("".join(cur).strip(), False))
            cur = []
        else:
            cur.append(ch)
    return [(s, b) for s, b in stmts if s]


def is_abstract(body: str) -> bool:
    """Interface-like: only pure virtual functions (plus destructor, deleted or defaulted
    members and nested types), or a C struct made only of function pointers."""
    members = _members(ACCESS.sub(" ", body))
    pure = fptr = 0
    for text, has_body in members:
        if NEUTRAL.match(text):
            continue
        if "(" in text:
            head = text.split("(", 1)[0]
            if "~" in head or DELETED.search(text):
                continue
            if not has_body and PURE.search(text):
                pure += 1
                continue
            if not has_body and FUNC_PTR.search(text) and not text.startswith("virtual"):
                fptr += 1
                continue
        return False
    return pure > 0 or (fptr > 0 and fptr == len([m for m in members if not NEUTRAL.match(m[0])]))


def symbols(rel: str, code: str) -> list[dict]:
    out = []
    for m in TYPE_DEF.finditer(code):
        before = code[max(0, m.start() - 12):m.start()]
        if re.search(r"\benum\s*$", before):
            continue
        brace = m.end() - 1
        end = C.matching_brace(code, brace)
        body = code[brace + 1:end - 1]
        out.append({"file": rel, "name": m.group(2), "abstract": is_abstract(body), "line": C.line_of(code, m.start()),
                    "methods": sum(1 for s, _ in _members(ACCESS.sub(" ", body)) if "(" in s and not NEUTRAL.match(s))})
    for m in TYPEDEF_ANON.finditer(code):
        brace = m.end() - 1
        end = C.matching_brace(code, brace)
        name = re.match(r"\s*(\w+)\s*;", code[end:])
        if name:
            out.append({"file": rel, "name": name.group(1), "abstract": is_abstract(code[brace + 1:end - 1])})
    return out


# ---------------------------------------------------------------- extract / checks

def _blank_if0(code: str) -> str:
    """Blank ``#if 0`` blocks (keeping newlines), up to the matching #else/#elif/#endif line."""
    return IF0.sub(lambda m: "".join("\n" if c == "\n" else " " for c in m.group(0)[:m.group(0).rfind("#")])
                   + m.group(0)[m.group(0).rfind("#"):], code)


# Internal marker only. Do not expose external paths as project files.
_EXTERNAL = "<external or unresolved>"

class HeaderSearch:
    """Use the same search order for extraction and preflight, even for a single changed file."""

    def __init__(self, root: Path):
        self.root = root
        self.dirs, self.inferred_dirs, self.configured, self.units = include_dirs(root)
        self.headers: dict[str, list[str]] | None = None
        self.cache: dict[tuple, tuple[list[str], bool]] = {}

        self.by_directory: dict[Path, list[str]] = {}
        self.inherited: dict[tuple[str, bool], set] = {}
        self.candidates: dict[tuple[bool, str], list[str]] = {}
        for src, quoted in self.units:
            if quoted:
                self.by_directory.setdefault(Path(src).parent, []).append(src)

    def _header_orders(self, src: str, quoted: bool):
        """Propagate only literal, direct sibling includes. Index each directory at most once."""
        folder = Path(src).parent
        for unit in self.by_directory.pop(folder, ()):
            path = self.root / unit
            if not C.rel(self.root, path):
                continue
            text = _blank_if0(C.strip_c_like(C.read_text(path), keep_strings=True))
            for match in INCLUDE.finditer(text):
                name = match.group(2).strip()
                if match.group(1) != '"' or "/" in name or "\\" in name:
                    continue
                header = (folder / name).as_posix()
                for style in (True, False):
                    self.inherited.setdefault((header, style), set()).update(self.units[unit, style])
        orders = self.inherited.get((src, quoted))
        return tuple(sorted(orders)) if orders else None

    def lookup(self, src: str, kind: str, name: str) -> tuple[list[str], bool]:
        name = name.replace("\\", "/")
        quoted = kind == '"'
        directory = (self.root / src).parent if quoted else None
        variants = self.units.get((src, quoted))
        if variants is None and self.units and Path(src).suffix.lower() in (".h", ".hpp", ".hh", ".hxx", ".inl", ".ipp"):
            variants = self._header_orders(src, quoted)
        key = (directory, name, variants)
        if key not in self.cache:
            self.cache[key] = self._resolve(directory, name, variants)
        return self.cache[key]

    def _resolve(self, directory: Path | None, name: str, variants) -> tuple[list[str], bool]:
        quoted = directory is not None
        if variants:
            # Different targets may compile the same file with different flags.
            # Keep conflicting hits ambiguous instead of letting database order decide.
            hits = set()
            for order in variants:
                for base in ((directory,) if directory else ()) + order:
                    path = base / name
                    if path.is_file():
                        hits.add(C.rel(self.root, path) or _EXTERNAL)
                        break
                else:
                    hits.add(_EXTERNAL)
            return ([] if hits == {_EXTERNAL} else sorted(hits)), False
        if directory and (hit := C.rel(self.root, directory / name)):
            return [hit], False
        # A header often has no command of its own. Other units' paths are
        # candidates only. Never select a test target just because it appears first.
        if self.units:
            key = (quoted, name)
            if key not in self.candidates:
                self.candidates[key] = sorted({hit for base in self.dirs[quoted] if (base / name).is_file()
                                                and (hit := C.rel(self.root, base / name))})
            if self.candidates[key]:
                return self.candidates[key], True
        else:
            for base in self.dirs[quoted]:
                if hit := C.rel(self.root, base / name):
                    return [hit], False
        candidates = {hit for directory in self.inferred_dirs if (hit := C.rel(self.root, directory / name))}
        if candidates:
            return sorted(candidates), True
        # Never reinterpret system headers, explicit relative paths or absolute paths.
        if self.configured or not quoted or name.startswith(("/", "./", "../")) or ".." in name.split("/"):
            return [], False
        if self.headers is None:
            self.headers = {}
            for path in C.walk(self.root, ("*.h", "*.hh", "*.hpp", "*.hxx", "*.h++", "*.ipp", "*.inl")):
                if any(part in {"third_party", "vendor", "generated"} for part in path.split("/")[:-1]):
                    continue
                self.headers.setdefault(path.rsplit("/", 1)[-1], []).append(path)
        matches = self.headers.get(name.rsplit("/", 1)[-1], [])
        return sorted({hit for path in matches if path.endswith("/" + name)
                       if (hit := C.rel(self.root, self.root / path))}), True


_DECLS: dict[str, set[str]] = {}


def _declared(root: Path, rel: str) -> set[str]:
    if rel not in _DECLS:
        code = _blank_if0(C.strip_c_like(C.read_text(root / rel), keep_strings=False))
        _DECLS[rel] = {s["name"] for s in symbols(rel, code)}
    return _DECLS[rel]


def extract(root: Path, files: list[str], _req: dict) -> dict:
    search = HeaderSearch(root)
    out: dict = {"files": [], "deps": [], "symbols": [], "external": [], "uses": [], "notes": [], "facts": []}
    for f in files:
        text = C.read_text(root / f, notes=out["notes"])
        out["files"].append({"path": f})
        with_strings = _blank_if0(C.strip_c_like(text, keep_strings=True))
        included = []
        for m in INCLUDE.finditer(with_strings):
            kind, name = m.group(1), m.group(2).strip()
            line = C.line_of(text, m.start())
            matches, inferred = search.lookup(f, kind, name)
            if len(matches) > 1:
                out["notes"].append({"file": f, "line": line,
                                     "ambiguous_include": True,
                                     "message": f"ambiguous include {name}: {', '.join(matches)}. "
                                                "Specify the include path in compile_commands.json."})
                continue
            target = matches[0] if matches else None
            if target and target != f:
                included.append(target)
                out["deps"].append({"from": f, "to": target, "line": line,
                                    "kind": "inferred_include" if inferred else "include"})
            elif not target:
                out["external"].append({"from": f, "name": name.replace("\\", "/").lower(), "line": line})
        bare = _blank_if0(C.strip_c_like(text, keep_strings=False))
        out["symbols"].extend(symbols(f, bare))
        out["facts"].extend(C.generic_facts(f, bare, with_strings))
        for m in CHIP_EXT.finditer(bare):
            out["facts"].append({"file": f, "line": C.line_of(bare, m.start()), "kind": "chip_extension",
                                 "detail": m.group(1)[:40]})
        for m in STATIC_MUTABLE.finditer(bare):
            out["facts"].append({"file": f, "line": C.line_of(bare, m.start()), "kind": "mutable_state",
                                 "detail": f"static or global variable {m.group(1)}"})
        for m in MACRO_INCLUDE.finditer(bare):
            out["notes"].append({"file": f, "line": C.line_of(bare, m.start()),
                                 "message": f"#include {m.group(1)} uses a macro; its target is not checked"})

        def use(kind: str, qname: str, line: int) -> None:
            name = qname.split("::")[-1]
            hit = next((h for h in included if name in _declared(root, h)), None)
            if hit:
                out["uses"].append({"from": f, "line": line, "kind": kind, "name": name, "to": hit})

        for m in NEW.finditer(bare):
            use("new", m.group(1), C.line_of(bare, m.start()))
        for m in BASES.finditer(bare):
            for part in m.group(1).split(","):
                words = re.sub(r"<.*", "", part).split()
                if words:
                    use("extends", words[-1], C.line_of(bare, m.start()))
    return out


def resolve(root: Path, src: str, specs: list[str]) -> list[dict]:
    """Specifiers as written in an include: ``<x.h>``, ``"x.h"`` or a bare ``x.h`` (quoted)."""
    search = HeaderSearch(root)
    out: list[dict] = []
    for spec in specs:
        s = spec.strip()
        kind, name = ('<', s[1:-1]) if s.startswith("<") and s.endswith(">") else \
                     ('"', s[1:-1]) if s.startswith('"') and s.endswith('"') else ('"', s)
        matches, inferred = search.lookup(src, kind, name.strip())
        if len(matches) > 1:
            out.append({"spec": spec, "ambiguous": [p for p in matches if p != _EXTERNAL],
                        "external_variant": _EXTERNAL in matches})
            continue
        target = matches[0] if matches else None
        out.append({"spec": spec, "file": target, "inferred": inferred} if target else
                   {"spec": spec, "external": [name.strip().replace("\\", "/").lower()]})
    return out


def checks(root: Path, files: list[str], req: dict) -> list:
    out = []
    for f in C.inner_layer_files(req, files):
        text = C.read_text(root / f)
        code = _blank_if0(C.strip_c_like(text, keep_strings=False))
        for m in CONDITIONAL.finditer(code):
            for macro in sorted(set(PLATFORM_MACRO.findall(m.group(1)))):
                out.append({"rule": "EMB-03", "file": f, "line": C.line_of(code, m.start()), "subject": macro,
                            "message": f"platform conditional on {macro} in an inner layer",
                            "fix": "Move the platform-specific branch behind a HAL/OSAL interface in an outer layer."})
        for m in DYNAMIC_CAST.finditer(code):
            out.append({"rule": "CLS-02", "file": f, "line": C.line_of(code, m.start()), "subject": m.group(1),
                        "severity": "warning",
                        "message": f"dynamic_cast to {m.group(1)} in an inner layer",
                        "fix": "Use a virtual function on the interface instead of checking the concrete type."})
    return out
