"""Find compact, project-relative pointers for a symbol or command lookup."""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from pathlib import Path

from .ports import files, storage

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


def _private(relative):
    return any(part.startswith(".") or part.lower() in _SKIP_PARTS or _PRIVATE_NAME.search(part.lower())
               for part in relative.parts)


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
        data = storage().source(root, relative, _FILE_LIMIT)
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
                ordered = sorted(ranked.get((term, category), {}).values())
                if index >= len(ordered):
                    continue
                _, pointer = ordered[index]
                if pointer not in result and len(pointer) + 1 <= remaining:
                    result.append(pointer)
                    remaining -= len(pointer) + 1
    return result


def _literal(term, *, wrapped=False):
    # Latin identifiers have word boundaries. Han text need not have spaces.
    start = r"(?<![a-z0-9_])" if term[0].isascii() and term[0].isalnum() else ""
    end = r"(?![a-z0-9_])" if term[-1].isascii() and term[-1].isalnum() else ""
    phrase = r"\s+".join(re.escape(token) for token in term.split()) if wrapped else re.escape(term)
    return re.compile(start + phrase + end, re.I)


def phrase_groups(groups):
    """Compile bounded literal alternatives supplied for one search, never project vocabulary."""
    if groups is None:
        return ()
    if (not isinstance(groups, list) or not 1 <= len(groups) <= 6
            or any(not isinstance(group, list) or not 1 <= len(group) <= 8 for group in groups)
            or sum(map(len, groups)) > 16
            or any(not isinstance(t, str) or not t.strip() or len(t) > 96 or not t.isprintable()
                   for group in groups for t in group)):
        raise ValueError("doc_terms needs 1–6 groups of 1–8 nonblank phrases, at most 16 phrases "
                         "in total and 96 printable characters per phrase")
    def compile_term(value):
        # Only an explicitly quoted identifier opts into exact inline-code matching.
        if match := re.fullmatch(r"`([^\W\d]\w*(?:\.[^\W\d]\w*)*)`", value):
            return match[1]
        return _literal(value, wrapped=True)

    return tuple(tuple(compile_term(t.strip()) for t in group) for group in groups)


_ADDRESS = re.compile(r"""\b(?:[a-z][a-z0-9+.-]*://|mailto:)[^\s<>\[\]`"'，。；！？\ufffc]+""", re.I)


def _prose(text, spans, *, captions, identifiers=None):
    """Apply parser offsets without letting a phrase bridge a literal or change line numbers."""
    cuts = []
    for span in spans:
        start, end = span[:2]
        if captions and len(span) == 4:
            cuts.extend(((start, span[2], ""), (span[3], end, "")))
        else:
            cuts.append((start, end, "\ufffc"))
    chunks, pos = [], 0
    for left, right, separator in sorted(cuts):
        if right <= pos:
            continue
        # Outer cuts already exclude link destinations, embedded media and attributes.
        if (identifiers is not None and left >= pos and separator and text.startswith("`", left)
                and (code := re.fullmatch(r"(`+) *([\w.]{1,94}) *\1", text[left:right]))):
            identifiers.setdefault(code[2], left)
        chunks.extend((text[pos:left], separator, "\n" * text.count("\n", max(left, pos), right)))
        pos = right
    if chunks:
        text = "".join(chunks) + text[pos:]
    # A caption can itself be an address, including an unfamiliar URI scheme.
    return _ADDRESS.sub("\ufffc", text) if ":" in text else text


def _group_hits(text, start, groups, source, identifiers):
    """Find one witness per group inside this unit, including across hard line wraps."""
    hits = []
    for group in groups:
        for k, term in enumerate(group):
            if isinstance(term, str):
                if term not in identifiers:
                    continue
                hits.append({"line": start + source.count("\n", 0, identifiers[term]),
                             "term_index": k, "kind": "inline_code"})
                break
            if m := term.search(text):
                hits.append({"line": start + text.count("\n", 0, m.start()), "term_index": k})
                break
        else:
            return None
    return hits


def _definition_lookup(facts, focus, query):
    """A selected definition supplies a search term, never authority over the other occurrences."""
    if len(focus) != 1 or not (m := re.fullmatch(r":(\d{1,9})", query.strip())):
        return None
    path, number = next(iter(focus)), int(m[1])
    term = next((f["detail"]["name"] for f in facts if f["kind"] == "doc.definition"
                 and f["file"] == path and f["line"] == number), None)
    if not term or not 2 <= len(term) <= 100:
        return None
    definitions = {(f["file"], f["line"]) for f in facts if f["kind"] == "doc.definition"
                   and f["detail"]["name"].casefold() == term.casefold()}
    return term, _literal(term), definitions


def _declarations(graph):
    for symbol in graph.symbols:
        yield symbol.file, symbol.line, symbol.name
    for fact in graph.facts:
        if fact["kind"] == "declaration" and isinstance(fact["detail"], dict):
            yield fact["file"], fact["line"], fact["detail"].get("name")


def _code_lookup(graph, focus, query):
    """Use only names supplied by language adapters at the requested location."""
    if graph is None or len(focus) != 1 or not (m := re.fullmatch(r":([1-9]\d{0,8})", query.strip())):
        return None
    location = next(iter(focus)), int(m[1])
    if not _candidate(Path(location[0])):
        return None
    names = {}
    truncated = False
    for path, line, term in _declarations(graph):
        if ((path, line) != location or not isinstance(term, str) or not 2 <= len(term) <= 94
                or not all(part.isidentifier() for part in term.split("."))):
            continue
        if len(names) == 8 and term not in names:
            truncated = True
            break
        names[term] = set()
    if not names:
        return None
    for path, line, term in _declarations(graph):
        if isinstance(term, str) and term in names:
            names[term].add((path, line))
    # Ordinary verbs like "read" need code markup. Never expand a parameter to its bare suffix.
    distinctive = [re.escape(t) for t in names if "." in t or "_" in t or any(c.isupper() for c in t)]
    pattern = (re.compile(r"(?<![a-zA-Z0-9_.])(?:" + "|".join(distinctive) + r")(?![a-zA-Z0-9_]|\.\w)")
               if distinctive else None)
    return {t: len(places) for t, places in names.items()}, pattern, truncated


def _code_hits(lookup, text, source, identifiers, start):
    counts, pattern, _ = lookup
    found = {term: ("inline_code", start + source.count("\n", 0, identifiers[term]))
             for term in counts if term in identifiers}
    # A manual can name the interface and its field separately. Keep this weaker
    # witness distinguishable from a literal qualified name.
    for term in counts:
        owner, dot, field = term.rpartition(".")
        if dot and owner in identifiers and field in identifiers and term not in found:
            found[term] = ("co_mention", start + source.count("\n", 0, identifiers[field]))
    if pattern:
        for match in pattern.finditer(text):
            if match[0] not in found or found[match[0]][0] == "co_mention":
                found[match[0]] = ("prose", start + text.count("\n", 0, match.start()))
    return [{"term": term, "kind": kind, "line": line, "declarations": counts[term]}
            for term, (kind, line) in found.items()]


def quantity_review(facts, focus, query, offset):
    """Find weak parallels on demand. These never enter the graph or the rule catalogue."""
    if len(focus) != 1 or not (m := re.fullmatch(r":([1-9]\d{0,8})", query.strip())):
        return None
    path, line = next(iter(focus)), int(m[1])
    if _private(Path(path)):
        return None
    seed = next((f["detail"].get("quantity") for f in facts if f["kind"] == "doc.unit"
                 and f["file"] == path and f["line"] == line), None)
    if not seed or not seed.get("window"):
        return None
    subject = "quantity parallel"
    reviewed = set()
    for f in facts:
        if f["kind"] != "doc.relation":
            continue
        d = f["detail"]
        if (d["subject"] != subject or d["status"] != "confirmed"
                or d["role"] not in {"independent", "equivalent", "sync", "conflict"}):
            continue
        a, b = (f["file"], f["line"]), (d["target"], d["target_line"])
        if (path, line) in (a, b):
            reviewed.add(b if a == (path, line) else a)
    rows, count = [], 0
    for f in facts:
        if f["kind"] != "doc.unit" or not (other := f["detail"].get("quantity")):
            continue
        if (seed["template"] == other["template"] or seed["value"] != other["value"]
                or seed["cadence"] != other.get("cadence")):
            continue
        units = {seed["measure"], other["measure"]}
        if len(units) > 1 and not units <= {"次", "个", "份", "条", "项", "件"}:
            continue
        if (f["file"], f["line"]) in reviewed or _private(Path(f["file"])):
            continue
        count += 1
        if count > offset and len(rows) < 12:
            rows.append({"file": f["file"], "line": f["line"], "hash": f["detail"]["hash"],
                         "measure": other["measure"], "literal": other["literal"], "window": other["window"],
                         "different_wording": other["window"] != seed["window"]})
    # A common number alone must not turn a single lookup into an unbounded review queue.
    result = {"subject": subject, "count": count, "items": rows, "window": seed["window"],
              "measure": seed["measure"], "literal": seed["literal"], "broad": count > 24,
              "more": count > offset + len(rows)}
    if result["more"]:
        result["next_offset"] = offset + len(rows)
    return result


def document_matches(root: Path, facts: list[dict], focus: set[str], query: str, *, offset=0, groups=(), graph=None) -> dict:
    """Look for unmarked text on demand. No prose index, implicit dependency or generated snippet."""
    terms = [s.casefold() for s in query.split()[:8] if 0 < len(s) <= 128]
    lookup = _definition_lookup(facts, focus, query)
    code = None if lookup else _code_lookup(graph, focus, query)
    field = lookup and ("." in lookup[0] or "_" in lookup[0]) and all(
        part.isidentifier() for part in lookup[0].split("."))
    inline = code or field or any(isinstance(t, str) for group in groups for t in group)
    if not groups and not lookup and not code and (not terms or re.fullmatch(r":\d{1,9}", query.strip())):
        return {}
    reviewed = set()
    files_by_name, units = {}, defaultdict(list)
    for f in facts:
        name = f["file"]
        if not lookup and not code and focus and name not in focus:
            continue
        if code and len(code[0]) == 1 and not code[2] and f["kind"] == "doc.relation":
            d = f["detail"]
            if (d["target"] in focus and d["target_line"] == int(query.strip()[1:])
                    and d["role"] == "uses" and d["status"] == "confirmed"):
                reviewed.add((name, f["line"]))
        if f["kind"] == "doc.file":
            files_by_name[name] = f["detail"]["hash"]
        elif f["kind"] == "doc.unit":
            units[name].append((f["line"], f["detail"]))
    matches, consumed, skipped, scanned, seen = [], 0, 0, 0, 0
    skipped_units = 0
    more = False
    for name, digest in files_by_name.items():
        p = Path(name)
        if _private(p) or consumed >= _SCAN_LIMIT or more:
            skipped += 1
            continue
        raw = storage().source(root, p, min(_FILE_LIMIT, _SCAN_LIMIT - consumed))
        consumed += len(raw)
        if hashlib.sha256(raw).hexdigest() != digest:
            skipped += 1
            continue
        scanned += 1
        lines = raw.decode("utf-8-sig").splitlines()
        for line, u in units[name]:
            if u["type"] in {"metadata", "comment", "literal", "opaque", "mixed", "destination"}:
                continue
            if (name, line) in reviewed:
                continue
            if groups or lookup or code:
                spans = u.get("prose_spans", ())
                if spans is None:
                    skipped_units += 1
                    continue
                source = "\n".join(lines[line - 1:u["end"]])
                identifiers = {} if inline else None
                text = _prose(source, spans, captions=bool(groups), identifiers=identifiers)
            if groups or code:
                evidence = (_code_hits(code, text, source, identifiers, line) if code
                            else _group_hits(text, line, groups, source, identifiers))
                if not evidence:
                    continue
                hit = min(row["line"] for row in evidence) - 1
            elif lookup:
                _, pattern, definitions = lookup
                hit = next((i for i, value in enumerate(text.split("\n"), line - 1)
                            if (name, i + 1) not in definitions and pattern.search(value)), None)
                if hit is None and field and lookup[0] in identifiers:
                    at = line + source.count("\n", 0, identifiers[lookup[0]])
                    if (name, at) not in definitions:
                        hit = at - 1
            else:
                hit = next((i for i in range(line - 1, u["end"])
                            if any(t in lines[i].casefold() for t in terms)), None)
            if hit is not None:
                seen += 1
                if seen <= offset:
                    continue
                if len(matches) == 12:
                    more = True
                    break
                matches.append({"file": name, "line": line, "end": u["end"], "hash": u["hash"],
                                "match_line": hit + 1, "type": u["type"]})
                if groups or code:
                    matches[-1]["matches"] = evidence
    search = {"scanned": scanned, "skipped": skipped, "limited": bool(skipped or skipped_units or more), "more": more}
    if skipped_units:
        search["skipped_units"] = skipped_units
    if lookup:
        search.update(term=lookup[0], definitions=len(lookup[2]), kind="possible_usage")
    elif code:
        search.update(kind="possible_code_usage", declarations=code[0], truncated=code[2])
        search["limited"] |= code[2]
    elif groups:
        search.update(kind="grouped_terms", groups=len(groups))
    return {"occurrences": matches, "search": search}
