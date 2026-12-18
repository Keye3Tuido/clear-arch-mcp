"""Find compact, project-relative pointers for a symbol or command lookup."""
from __future__ import annotations

import re
import stat
from pathlib import Path

from .ports import files

_SOURCE_SUFFIXES = frozenset("""
    .py .pyi .js .jsx .mjs .cjs .ts .tsx .c .h .cc .cpp .hpp .m .mm
    .swift .java .kt .go .rs .rb .cs .php .lua .sh
""".split())
_SKIP_PARTS = frozenset("""
    node_modules vendor vendored third_party build dist target out coverage
    venv __pycache__ site-packages fixtures secrets credentials
""".split())
_PRIVATE_NAME = re.compile(r"(?:^|[-_.])(?:secrets?|credentials?|passwords?|config|settings)(?:$|[-_.])")
_TERM = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
_FILE_LIMIT = 256 * 1024
_SCAN_LIMIT = 16 * 1024 * 1024
_RESULT_LIMIT = 1200
_DEFINITION = re.compile(
    r"\b(?:def|function|class|func|fn|struct|interface|enum|trait|type|const|let|var)\s+$"
)


def _candidate(relative: Path) -> str | None:
    if relative.is_absolute() or any(
        part.startswith(".") or part.lower() in _SKIP_PARTS for part in relative.parts
    ):
        return None
    name = relative.name.lower()
    if not name or any(ord(char) < 32 for char in str(relative)):
        return None
    if any(_PRIVATE_NAME.search(part.lower()) for part in relative.parts):
        return None
    if relative.suffix.lower() in {".md", ".rst"} and (
        relative.stem.lower().split(".")[0] == "readme" or relative.parts[0] in {"doc", "docs"}
    ):
        return "docs"
    if relative.suffix.lower() in _SOURCE_SUFFIXES:
        if (
            any(part.lower() in {"test", "tests", "__tests__", "spec"} for part in relative.parts[:-1])
            or name.startswith(("test_", "test-"))
            or relative.stem.endswith(("_test", ".test", ".spec"))
        ):
            return "test"
        return "use"
    return None


def _read_source(root: Path, relative: Path) -> bytes:
    """Read a small regular file, rejecting symlinks in its relative path."""
    path = root
    try:
        for part in relative.parts[:-1]:
            path /= part
            if not stat.S_ISDIR(path.lstat().st_mode):
                return b""
        path /= relative.name
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > _FILE_LIMIT:
            return b""
        with path.open("rb") as source:
            return source.read(_FILE_LIMIT + 1)
    except OSError:
        return b""


def _pattern(term: str, tests: bool = False) -> re.Pattern[str]:
    symbol = re.sub(r"[-_]", "[-_]", term)
    if tests:
        return re.compile(rf"(?<![\w-])test[-_]{symbol}(?:[-_][\w-]+)?(?![\w-])")
    return re.compile(rf"(?<![\w-]){symbol}(?![\w-])")


def _pointer(relative: Path, number: int, line: str, offset: int) -> str:
    start = max(0, offset - 38)
    snippet = " ".join(line[start:start + 102].split())
    leading = "…" if start else ""
    trailing = "…" if len(line) > start + 102 else ""
    return f"{relative.as_posix()}:{number}  {leading}{snippet}{trailing}"


def locate(root: Path, query: str) -> list[str]:
    """Return bounded definition, usage, test and documentation locations."""
    terms = list(dict.fromkeys(
        word.replace("-", "_") for word in query.split() if _TERM.fullmatch(word)
    ))[:8]
    if not terms:
        return []
    patterns = [(term, _pattern(term), _pattern(term, tests=True)) for term in terms]
    ranked: dict[tuple[str, str], dict[Path, tuple[int, str]]] = {}
    seen: set[tuple[str, bytes]] = set()
    consumed = 0
    paths = {Path(path) for path in files().list_files(root)}
    for relative in sorted(paths, key=lambda path: (len(path.parts), len(str(path)), path.as_posix())):
        kind = _candidate(relative)
        if not kind:
            continue
        data = _read_source(root, relative)
        consumed += len(data)
        if consumed > _SCAN_LIMIT:
            break
        if not data or len(data) > _FILE_LIMIT or b"\0" in data or (kind, data) in seen:
            continue
        seen.add((kind, data))
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(content.splitlines(), 1):
            for term, pattern, test_pattern in patterns:
                exact = pattern.search(line)
                match = exact or (test_pattern.search(line) if kind == "test" else None)
                if match is None:
                    continue
                prefix = line[:match.start()]
                category = kind
                priority = 0
                if kind == "use":
                    if _DEFINITION.search(prefix) or re.match(r"\s*=(?!=)", line[match.end():]):
                        category = "definition"
                    elif re.match(r"\s*\(", line[match.end():]) and not prefix.lstrip().startswith(("#", "//")):
                        priority = 0
                    else:
                        priority = 1
                elif kind == "docs":
                    priority = int(not line.lstrip().startswith(("#", "|")))
                else:
                    priority = int(exact is None)
                choices = ranked.setdefault((term, category), {})
                if relative not in choices or priority < choices[relative][0]:
                    choices[relative] = priority, _pointer(relative, number, line, match.start())

    result: list[str] = []
    remaining = _RESULT_LIMIT
    for index in range(2):
        for term in terms:
            for category in ("definition", "use", "test", "docs"):
                choices = sorted(ranked.get((term, category), {}).values())
                if index >= len(choices):
                    continue
                _, pointer = choices[index]
                if pointer not in result and len(pointer) + 1 <= remaining:
                    result.append(pointer)
                    remaining -= len(pointer) + 1
    return result
