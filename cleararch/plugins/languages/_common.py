"""Helpers shared by the bundled language plugins. Standard library only.

Plugins are separate programs: they read one JSON request on stdin and print one JSON
document on stdout (see docs/plugins.md). They never import the cleararch core; a plugin
script adds this directory to ``sys.path`` and imports this module explicitly.
"""
from __future__ import annotations

import fnmatch
import json
import os
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable

API = 1
SKIP_DIRS = {"node_modules", "venv", "__pycache__", "build", "dist", "target", "out", "bin", "obj"}


def read_request() -> dict:
    req = json.load(sys.stdin)
    if req.get("api") != API:
        fail(f"unsupported api version {req.get('api')!r}")
    return req


def fail(message: str) -> None:
    print(message, file=sys.stderr)
    sys.exit(1)


def emit(data: Any) -> None:
    # Isolated plugin interpreters may have a different stdio code page than the host.
    json.dump(data, sys.stdout, ensure_ascii=True)
    sys.stdout.write("\n")


def read_text(path: Path, *, notes: list[dict] | None = None) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        if notes is not None:
            notes.append({"file": str(path), "line": 0,
                          "message": f"could not read source ({exc.strerror}). Its dependencies were not checked."})
        return ""


def walk(root: Path, patterns: Iterable[str]) -> list[str]:
    """Project files matching ``patterns``, skipping hidden and dependency/build folders."""
    pats = tuple(patterns)
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS)
        base = Path(dirpath).relative_to(root)
        for f in filenames:
            if any(fnmatch.fnmatchcase(f, p) for p in pats):
                out.append((base / f).as_posix())
    return sorted(out)


def rel(root: Path, path: Path) -> str | None:
    """Project-relative POSIX path of an existing file, or None when outside the project.

    On case-insensitive file systems (macOS, Windows) ``Order.py`` would match
    ``order.py``; every path component is compared with the real directory entry, so only
    the exact spelling resolves.
    """
    try:
        resolved = path.resolve()
        if not resolved.is_file():
            return None
        relpath = resolved.relative_to(root)
    except (OSError, ValueError):
        return None
    cur = root
    for part in relpath.parts:
        if part not in _entries(cur):
            return None
        cur = cur / part
    return relpath.as_posix()


_ENTRY_CACHE: dict[Path, set[str]] = {}


def _entries(d: Path) -> set[str]:
    if d not in _ENTRY_CACHE:
        try:
            _ENTRY_CACHE[d] = set(os.listdir(d))
        except OSError:
            _ENTRY_CACHE[d] = set()
    return _ENTRY_CACHE[d]


def norm(path: str) -> str:
    """Collapse ``a/./b/../c`` without touching the file system."""
    parts: list[str] = []
    for part in PurePosixPath(path).parts:
        if part == "..":
            if parts:
                parts.pop()
        elif part != ".":
            parts.append(part)
    return "/".join(parts)


def line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def matching_brace(text: str, open_at: int) -> int:
    """Index just past the brace that closes ``text[open_at]``, or len(text)."""
    depth = 0
    for i in range(open_at, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
    return len(text)


def strip_c_like(text: str, *, keep_strings: bool, extra_quotes: str = "",
                 regex_literals: bool = False, char_literals: bool = True,
                 blank_quotes: str = "") -> str:
    """Blank out comments (and optionally string contents) while keeping offsets and newlines.

    Blanked characters become spaces, so line numbers and positions stay valid. With
    ``keep_strings`` the quotes and contents of strings are kept, which import parsers need.
    ``regex_literals`` treats ``/.../`` as a regular expression where JavaScript would.
    ``blank_quotes`` lists quote characters whose contents are blanked even with
    ``keep_strings`` (JavaScript template literals, whose text is not code).
    """
    out = list(text)
    n = len(text)
    i = 0
    quotes = ('"', "'") + tuple(extra_quotes) if char_literals else ('"',) + tuple(extra_quotes)
    last_sig = ""  # last significant (non-space) character outside comments

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            end = text.find("\n", i)
            end = n if end < 0 else end
            blank(i, end)
            i = end
            continue
        if ch == "/" and nxt == "*":
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            blank(i, end)
            i = end
            continue
        if regex_literals and ch == "/" and (last_sig == "" or last_sig in "(,=:[!&|?{};+-*%<>~^"):
            j = i + 1
            in_class = False
            while j < n and text[j] != "\n":
                c = text[j]
                if c == "\\":
                    j += 2
                    continue
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    break
                j += 1
            if j < n and text[j] == "/":
                blank(i + 1, j)
                i = j + 1
                last_sig = "/"
                continue
        if ch in quotes:
            j = i + 1
            while j < n:
                c = text[j]
                if c == "\\":
                    j += 2
                    continue
                if c == ch:
                    break
                if c == "\n" and ch != "`":
                    break
                j += 1
            if not keep_strings or ch in blank_quotes:
                blank(i + 1, j)
            i = j + 1
            last_sig = ch
            continue
        if not ch.isspace():
            last_sig = ch
        i += 1
    return "".join(out)


def run_plugin(extract: Callable[[Path, list[str], dict], dict]) -> None:
    """Standard main(): read the request, call ``extract(root, files, request)``, print output."""
    req = read_request()
    root = Path(req["root"]).resolve()
    files = req.get("files") or []
    result = extract(root, files, req)
    result.setdefault("api", API)
    emit(result)


def run_resolve(resolve: Callable[[Path, str, list[str]], list[dict]]) -> None:
    """Standard main() for ``resolve``: map specifiers written in ``from`` to files or externals.

    Each result is ``{"spec", "file"}`` for a project file, or ``{"spec", "external": [names]}``.
    """
    req = read_request()
    root = Path(req["root"]).resolve()
    emit({"api": API, "results": resolve(root, req["from"], list(req.get("specs") or []))})


def inner_layer_files(req: dict, files: list[str]) -> list[str]:
    """Files whose component is in a layer that has a forbidden-library list in arch.yml.

    Those layers are declared free of frameworks and platforms, so platform-specific
    checks (such as EMB-03) apply to them.
    """
    cfg = req.get("config") or {}
    inner = set((cfg.get("forbidden") or {}).keys())
    comps = sorted(cfg.get("components") or [], key=lambda c: -len(c["path"]))
    out = []
    for f in files:
        comp = next((c for c in comps if f == c["path"] or f.startswith(c["path"].rstrip("/") + "/")), None)
        if comp and comp["layer"] in inner:
            out.append(f)
    return out


# ---------------------------------------------------------------- facts shared by plugins

import re as _re

BRANCH = _re.compile(r"\b(?:if|elif|for|while|case|catch|except|switch)\b|\?\s*[^:?\s]")
# SQL keywords in upper case at the start of a string literal; prose such as
# "please select one from the menu" is not matched.
SQL = _re.compile(r"""(["'`])\s*(?:SELECT\s+(?:\*|DISTINCT\b|[\w.,\s]+?)\s+FROM\s+\w|INSERT\s+INTO\s+\w|"""
                  r"""UPDATE\s+\w+\s+SET\s+\w|DELETE\s+FROM\s+\w|CREATE\s+TABLE\s+\w)""")


def generic_facts(f: str, code_no_comments: str, code_with_strings: str) -> list[dict]:
    """Branch count (BND-01, BND-04) and SQL text (BND-03) for one file."""
    out = [{"file": f, "line": 0, "kind": "branches", "detail": len(BRANCH.findall(code_no_comments))}]
    for m in SQL.finditer(code_with_strings):
        out.append({"file": f, "line": line_of(code_with_strings, m.start()), "kind": "sql",
                    "detail": m.group(0)[:60]})
    return out
