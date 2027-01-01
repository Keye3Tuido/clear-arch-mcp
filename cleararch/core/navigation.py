"""Find compact, project-relative pointers for a symbol or command lookup."""
from __future__ import annotations

import hashlib
import heapq
import re
from collections import defaultdict
from pathlib import Path

from cleararch.domain import doc_outline, doc_plan

from . import additions, behavior, call_examples, config_growth, example_context, public_options, return_contracts, withdrawn
from .ports import files, storage
from . import field_context, guard_ranges, input_policy, python_methods, table_variants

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
                    # A documentation hit may be a fenced example with private arguments.
                    pointer = (f"{relative.as_posix()}:{number}" if kind == "docs"
                               else _pointer(relative, number, line, match.start()))
                    choices[relative] = priority, pointer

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


_INLINE_TERM = re.compile(r"(?:\.?[^\W\d]\w*(?:\.[^\W\d]\w*)*(?:\(\))?|--?[a-zA-Z][\w-]*)")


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
        if value.startswith("`") and value.endswith("`") and _INLINE_TERM.fullmatch(value[1:-1]):
            return value[1:-1]
        return _literal(value, wrapped=True)

    return tuple(tuple(compile_term(t.strip()) for t in group) for group in groups)


_ADDRESS = re.compile(r"""\b(?:[a-z][a-z0-9+.-]*://|mailto:)[^\s<>\[\]`"'，。；！？\ufffc]+""", re.I)


def _prose(text, spans, *, captions, identifiers=None, flags=False):
    """Apply parser offsets without letting a phrase bridge a literal or change line numbers."""
    cuts = []
    for span in spans:
        start, end = span[:2]
        if captions and len(span) == 4:
            cuts.extend(((start, span[2], ""), (span[3], end, "")))
        else:
            token = text[start:end] if flags and end - start <= 54 else ""
            if flags and re.fullmatch(r"`--[a-zA-Z][\w-]{1,50}`", token):
                cuts.append((start, end, " " + token[1:-1] + " "))
            else:
                cuts.append((start, end, "\ufffc"))
    chunks, pos = [], 0
    for left, right, separator in sorted(cuts):
        if right <= pos:
            continue
        # Outer cuts already exclude link destinations, embedded media and attributes.
        if (identifiers is not None and left >= pos and separator and text.startswith("`", left)
                and (code := re.fullmatch(r"(`+) *([\w.()-]{1,94}) *\1", text[left:right]))
                and _INLINE_TERM.fullmatch(code[2])):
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


def option_indexes(facts):
    return {f["file"] for f in facts if f["kind"] == "doc.file"
            and Path(f["file"]).name in ("settings.md", "config.md")
            and not _private(Path(f["file"]).parent)}


def test_paths(scope):
    return (p for p in scope if p.endswith(".py") and _candidate(Path(p)) == "test")


def script_tests(scope):
    return sorted(p for p in scope if p.endswith((".js", ".ts", ".mjs", ".tsx", ".jsx", ".cjs"))
                  and _candidate(Path(p)) == "test")


def release_sources(sources, dirty, deps):
    # A production entry point may import a command named "test".
    tests = set(test_paths(dirty))
    if not tests:
        return sources
    return sources | {edge.dst for edge in deps if edge.kind == "import" and edge.dst in tests
                      and _candidate(Path(edge.src)) == "use"}


def policy_reviews(facts, paths, limits):
    """Use only a public module basename as a topic hint, never read the source here."""
    if not paths or not any(f["kind"] == "doc.unit" and f["detail"]["type"] == "warning" for f in facts):
        return
    topics = set()
    excluded = _SKIP_PARTS | {"tests", "test", "spec", "__tests__", "config", "settings", "passwords"}
    for path in paths:
        p = Path(path)
        if (p.suffix.lower() not in _SOURCE_SUFFIXES or not 4 <= len(p.stem) <= 48
                or not p.stem.isidentifier() or _candidate(Path(p.name)) != "use"
                or any(part.startswith(".") or part.lower() in excluded for part in p.parts[:-1])):
            continue
        topics.add(p.stem.lower())
        if len(topics) > 32:
            limits.add("behavior_budget")
            return
    if topics:
        yield from behavior.policy_reviews(facts, topics, current_manual, limits)


def code_paths(scope, limits=None):
    result = set()
    for name in scope:
        path = Path(name)
        if _candidate(path) == "use":
            result.add(name)
        elif limits is not None and path.suffix.lower() in _SOURCE_SUFFIXES and _private(path):
            limits.add("private_source")
    return result


_URL_ORIGIN = re.compile(r"\bhttps?://[a-zA-Z0-9.-]{3,128}(?=/)")
_CALL = re.compile(r"(?<!\w)([a-zA-Z]\w{2,63})\s*\(")
_ARGUMENT = re.compile(r"[(,]\s*([a-zA-Z]\w{2,63})\s*=(?!=)")
_KEY = re.compile(r"^\s*(?:>\s*)*([a-zA-Z]\w{2,63}):(?:\s|$)")


def option_names(line, hints, *, removed):
    """Only retain bounded names. A removed URL contributes no path, query or credentials."""
    if len(line) > 2048 or line.lstrip().startswith(("#", "//")):
        return

    def add(name, role):
        if name in hints or len(hints) < 64:
            hints.setdefault(name, set()).add(role)
            if removed or "deprecat" in line.lower():
                hints[name].add("risk")

    if removed:
        for match in _URL_ORIGIN.finditer(line):
            if line.startswith("/{", match.end()):
                add(match[0], "origin")
    if "deprecat" in line.lower():
        for name in re.findall(r"""['"\x60]([a-zA-Z]\w{2,63})['"\x60]""", line):
            add(name, "argument")
    if removed and (m := re.match(r"\s*(?:async\s+)?def\s+([a-zA-Z]\w{2,63})\s*\(.*\)\s*->", line)):
        add(m[1], "call")
    for name in re.findall(r"(?:^|[(,])\s*([a-zA-Z]\w{2,63})\s*:\s*[^,=]{1,120}=(?!=)", line):
        add(name, "argument")
    for name in re.findall(r"\.([a-zA-Z]\w{1,32}_\w{1,32})\b(?!\s*\()", line):
        add(name, "key")
    for name in re.findall(r"\.(is_[a-zA-Z]\w{1,32}_\w{1,32})\(\)", line):
        add(name, "predicate")
    for name in re.findall(r"[{,]\s*([a-zA-Z]\w{2,63}):\s+\w+\s*[,}]", line):
        add(name, "key")


def _example_matches(text, hints, patterns):
    for pattern, role in patterns:
        for match in pattern.finditer(text):
            term = match[0] if role == "origin" else match[1]
            if role in hints.get(term, ()):
                yield term, "example" if role == "argument" else role


_SIGNATURE = re.compile(
    r"""(\s*(?:async\s+)?def\s+([a-zA-Z]\w{2,63})\s*\(.*\))\s*->\s*(["']?)([a-zA-Z]\w{0,63})\3\s*:\s*"""
)
_RETURN_VALUE = re.compile(r"(?:\breturns?\b|返回(?:值为|值是|值|了)?)\s*\x60([a-zA-Z]\w{0,63})\x60", re.I)
_EXAMPLE_CALL = re.compile(r"\s*(?:>>>\s*)?(?:await\s+)?(?:\w+\.)*([a-zA-Z]\w{2,63})\s*\([^()]*\)\s*")


def return_change(before, after, returns):
    """Pair adjacent signatures only. Retain no parameter values or source lines."""
    if max(len(before), len(after)) > 2048:
        return
    old, new = _SIGNATURE.fullmatch(before), _SIGNATURE.fullmatch(after)
    if old and new and old[1] == new[1] and old[4] != new[4]:
        name = old[2]
        returns[name] = old[4] if name not in returns else None


_REQUIRE = re.compile(
    r"""^\s*(?:const|let|var)\s+(?:[a-zA-Z_$][\w$]*|\{[^{};]{1,256}\})\s*=\s*"""
    r"""require\(\s*(['"])([^'"]{1,193})\1\s*\)\s*;?\s*(?://.*)?$"""
)


def _recipe_examples(lines, start, end, recipes):
    """Accept bare commands only inside shell fences. Transcripts require a prompt."""
    opening = lines[start - 1].strip()
    shell = False
    if opening.startswith(("```", "~~~")):
        language = opening.lstrip(opening[0]).strip().casefold()
        if language not in {"", "sh", "shell", "bash", "zsh", "console", "shell-session"}:
            return
        shell = language in {"sh", "shell", "bash", "zsh"}
        start += 1
    local = ("pip", "install", "-e", ".")
    # A requirements file alone may describe an unrelated environment.
    shared = local in recipes and any(
        tuple(row.removeprefix("$ ").split()) in (local, ("uv", *local))
        for i in range(start - 1, end) if len(lines[i]) <= 258
        if (row := lines[i].strip()) and (shell or row.startswith("$ ")))
    for number in range(start, end + 1):
        row = lines[number - 1].strip()
        if not row or len(row) > 258 or not (shell or row.startswith("$ ")):
            continue
        cmd = tuple(row.removeprefix("$ ").split())
        at = recipes.get(cmd)
        exact = bool(at)
        if not at and len(cmd) == 1:
            at = recipes.get((*cmd, "."))
        if (not at and shared and len(cmd) == 4 and cmd[:3] == ("pip", "install", "-r")
                and re.fullmatch(r"requirements(?:[-_.][\w-]+)?\.txt", cmd[3])):
            # Other project environments may use a different runner. Check scope first.
            at = recipes[local]
        if at:
            yield number, at, exact


_MINIMUM = re.compile(r"(?<![\w.-])([a-zA-Z0-9][a-zA-Z0-9._-]{0,63})"
                      r"(?:\s+(\d+(?:\.\d+){1,2})\+|\s*>=\s*(\d+(?:\.\d+){1,2})"
                      r"(?:\s*,\s*<\s*(\d+(?:\.\d+){1,2}))?)(?![\w+.-]*\w|\s*,\s*[<>=!~])")


def _version_triplet(number):
    return number + ".0" if number.count(".") == 1 else number


def _listed_versions(source, bounds):
    match = re.fullmatch(r" {0,3}[-*+][ \t]+([a-zA-Z0-9][\w.-]{0,63})[ \t]+(\(?)"
                         r"(\d{1,4}\.\d{1,4}(?:,[ \t]*\d{1,4}\.\d{1,4}){1,31})(\)?)\s*", source)
    if not match or bool(match[2]) != bool(match[4]):
        return
    change = bounds.get(re.sub(r"[-_.]+", "-", match[1].lower()))
    if not change:
        return
    old, floor, ceiling, at, path = change
    # A major.minor series still overlaps a minimum patch release in that series.
    low = tuple(map(int, floor.split(".")[:2]))
    high = tuple(map(int, _version_triplet(ceiling).split("."))) if ceiling else None
    excluded = []
    for version in match[3].split(","):
        pair = tuple(map(int, version.split(".")))
        if pair < low or high and (*pair, 0) >= high:
            excluded.append(version.strip())
    if excluded:
        yield dict(target=path, target_line=at, edited_name=match[1], previous_floor=old,
                   stated_range=match[3], excluded_versions=excluded,
                   required_range=">=" + floor + (",<" + ceiling if ceiling else ""))


def _setup_requirements(text, bounds):
    if not re.match(r"^\s*(?:Requires?|Needs?)\s+", text, re.I):
        return
    for match in _MINIMUM.finditer(text.splitlines()[0]):
        key = match[1].lower()
        change = bounds.get(key) or bounds.get(re.sub(r"[-_.]+", "-", key))
        if not change:
            continue
        old, floor, ceiling, at, path = change
        stated = match[2] or match[3]
        actual = _version_triplet(stated)
        if actual not in (_version_triplet(old), _version_triplet(floor)):
            continue
        upper = _version_triplet(match[4]) if match[4] else None
        if actual != _version_triplet(floor) or upper != (_version_triplet(ceiling) if ceiling else None):
            yield dict(target=path, target_line=at, edited_name=match[1], previous_floor=stated,
                       stated_range=match[0][len(match[1]):].strip(),
                       required_range=">=" + floor + (",<" + ceiling if ceiling else ""))


def option_evidence(root, facts, hints, returns, limits, paths, metadata, growth, extras, module, changes,
                    replacements, recipes, published=(), edited=(), bounds=None):
    """Read verified public examples and paragraphs under one shared budget."""
    neighbors, groups, configs, sentences, removed_env, flags, declarations, methods = growth
    signatures = python_methods.locations(facts, methods, current_manual)
    api_rows = {}
    if declarations and "declaration_unverified" not in limits:
        api_rows = withdrawn.link_rows(facts, declarations, public_manual)
    prose, ignored = set(), set()
    owners = {digest: owner for digest, owner, _ in sentences}
    eligible = {}
    search = behavior.Matches(changes.sources, changes.events) if changes.sources or changes.events else None
    features = list(additions.unsupported_features(extras))
    restrictions = features or flags
    units = defaultdict(list)
    lists = replacements.expansions if replacements and replacements.expansions.pages else None
    list_units = defaultdict(list)
    public = set()
    if changes.limited:
        limits.add("behavior_budget")
    contracts, requirements = changes.contracts, changes.requirements
    entries = {"readme.md", "docs/index.md", "doc/index.md", "docs/readme.md", "doc/readme.md"} if bounds else set()
    if extras or any(growth) or search or contracts or requirements or bounds:
        public = {f["file"] for f in facts if f["kind"] == "doc.file" and not _private(Path(f["file"]))}
        if neighbors or groups or extras:
            for row in additions.evidence(facts, public, neighbors, groups, extras):
                if row[3] != "optional_group" or not doc_plan.is_archive(row[0]):
                    yield row
        if sentences:
            prose, ignored = withdrawn.located(facts, public, sentences)
        if search or restrictions or contracts or requirements or bounds:
            ignored.update((f["file"], f["detail"]["section"]) for f in facts
                           if f["kind"] == "doc.unit" and f["detail"].get("section_role"))
        if configs:
            evidence, eligible = config_growth.locations(facts, public, configs)
            yield from evidence
    runtime, removed = metadata
    copies = replacements and (replacements.units or replacements.commands or replacements.links
                               or replacements.addresses or replacements.heading_terms)
    packages = replacements.package_pages(facts, current_manual) if replacements else {}
    commands = replacements.commands if copies else {}
    sources = {p for p in changes.changed_sources if Path(p).suffix.lower() in _SOURCE_SUFFIXES
               and _candidate(Path(p)) != "test"}
    counts = behavior.count_locations(facts, sources, current_manual, limits)
    guards = [g for g in changes.guards if g["target"] in sources]
    mirrors = changes.copy_blocks
    tables = defaultdict(set)
    if changes.table_variants:
        for fact in facts:
            if (fact["kind"] == "doc.unit" and fact["detail"]["type"] == "table"
                    and current_manual(fact["file"])):
                tables[fact["file"]].add(fact["line"])
    ranges = guard_ranges.locations(guards, facts, current_manual, limits)
    inputs = input_policy.locations(facts, {k: v for k, v in changes.inputs.items()
                                           if v and v["target"] in sources},
                                    lambda p: current_manual(p) or p in published and not _test_material(p), limits,
                                    changes.input_assertions)
    mode = behavior.mode_locations(changes.modes, facts, current_manual, limits)
    mode_units = mode.get("spans", {})
    mode_pages = {p for p, _ in mode_units}
    mode_text = {}
    properties = changes.property_locations
    related_fields = field_context.locations(properties, facts, current_manual, limits)
    exports = changes.export_locations
    constructors = changes.constructors
    options = changes.public_options
    locations = public_options.locations(facts, options, current_manual) if options else {}
    option_docs = {p for p, _ in locations}
    for (page, at), info in locations.items():
        yield page, at, info, "public_option"
    if not (signatures or lists or bounds or mirrors or inputs or ranges or mode or exports or properties or counts or options or constructors or hints or paths or runtime or removed or eligible or prose or module
            or search or restrictions or removed_env or copies or contracts or requirements or api_rows or recipes or packages):
        return
    heading_links = defaultdict(list)
    headings = replacements.heading_terms if copies else {}
    targets = {pos[0] for pos in headings.values() if pos}
    targets.update({p.rsplit(".", 1)[0] + ".html" for p in targets})
    version_sections = {(f["file"], f["detail"]["section"]) for f in facts
                        if f["kind"] == "doc.unit" and f["file"].lower() in entries
                        and f["detail"].get("title", "").casefold() in {
                            "requirements", "system requirements", "dependencies", "环境要求", "系统要求", "依赖"}
                        and not f["detail"].get("section_role")} if bounds else set()
    mixed = {}
    recipe_blocks = defaultdict(list)
    python_blocks = defaultdict(list)
    history = {(f["file"], f["detail"]["section"]) for f in facts if f["kind"] == "doc.unit"
               and f["detail"].get("section_role") == "history"} if recipes or constructors or options else set()
    linked = defaultdict(dict)
    linked_units = defaultdict(list)
    if paths:
        for f in facts:
            if f["kind"] != "doc.link":
                continue
            d = f["detail"]
            if (d.get("target") in paths and d["role"] == "navigation" and d.get("status") == "resolved"
                    and public_manual(f["file"])):
                linked[f["file"]].setdefault(f["line"], set()).add(d["target"])
    files_by_name = {}
    examples = defaultdict(list)
    paragraphs = defaultdict(list)
    last_paragraph = None
    predicates = {s[3:] for s in hints if "predicate" in hints[s]}
    roles = set().union(*hints.values())
    patterns = [(p, r) for p, r in ((_ARGUMENT, "argument"), (_KEY, "key"), (_CALL, "call"),
                                    (_URL_ORIGIN, "origin")) if r in roles]
    for f in facts:
        name, line, d = f["file"], f["line"], f["detail"]
        # Mixed markup has no ordinary mention index. Only reopen linked passages.
        if targets and f["kind"] == "doc.unit" and d["type"] == "mixed" and not d.get("section_role"):
            mixed[name] = line, d["end"]
        if (targets and f["kind"] == "doc.link" and d.get("target") in targets and d["role"] == "navigation"
                and name in mixed and mixed[name][0] <= line <= mixed[name][1]
                and name not in targets and current_manual(name)):
            heading_links[name].append((line, d["target"]))
        if (copies and replacements.addresses and f["kind"] == "doc.link"
                and d["status"] == "external" and public_manual(name)
                and (peer := replacements.address_peer(name, line, d["raw"]))):
            yield name, line, peer, "source_address"
        if (copies and f["kind"] == "doc.link" and d["role"] in ("navigation", "external")
                and (peer := replacements.links.get(d["raw"])) and name != peer[0] and public_manual(name)):
            yield name, line, peer, "previous_link"
        if copies and (peer := replacements.peer(f)) and name != peer[0] and public_manual(name):
            yield name, line, peer, "previous_text"
        if name in linked and f["kind"] == "doc.unit":
            linked_units[name].append((line, d))
        if lists and lists.scans(name) and current_manual(name):
            if f["kind"] == "doc.file":
                files_by_name[name] = d["hash"]
            elif (f["kind"] == "doc.unit" and d["type"] in ("paragraph", "item")
                  and not d.get("section_role") and d.get("prose_spans", ()) is not None
                  and (name, d["section"]) not in replacements.skipped and (name, d["section"]) not in lists.excluded):
                list_units[name].append((line, d))
        if f["kind"] == "doc.unit" and name in public and d.get("prose_spans", ()) is not None:
            section = name, d["section"]
            ordinary = d["type"] in ("paragraph", "warning")
            compare = ordinary and (name.lower() in entries or search or restrictions and not doc_plan.is_archive(name))
            contract = (ordinary or d["type"] == "quote") and (section in contracts or section in requirements)
            if (compare or contract or d["type"] == "item" and section in version_sections) and section not in ignored:
                units[name].append((line, d))
        if removed and f["kind"] == "doc.unit" and d.get("package") in removed and not _private(Path(name)):
            yield name, line, d["package"], "removed_dependency"
        if runtime and f["kind"] == "doc.unit" and "runtime" in d and not _private(Path(name)):
            floor, project = d["runtime"]
            engine = d.get("runtime_name", "Python")
            owner = runtime.get((engine, floor))
            if d["type"] == "item" and name.lower() not in {
                    "readme.md", "docs/index.md", "doc/index.md", "docs/readme.md", "doc/readme.md"}:
                continue
            if owner and not doc_plan.is_archive(name) and (project == owner or not project and (
                    "/" not in name or name.startswith(("docs/", "doc/")))):
                suffix = "" if d.get("runtime_list") else "+"
                yield name, line, f"{engine} {floor}{suffix}", "runtime"
        if f["kind"] == "doc.unit" and (subject := d.get("option_subject")):
            if (subject in hints or subject in predicates) and not _private(Path(name)):
                yield name, line, subject if subject in hints else "is_" + subject, "option_behavior"
        if f["kind"] == "doc.file":
            if name in signatures or name in related_fields or name in tables or name in mirrors or name in published and name in inputs:
                files_by_name[name] = d["hash"]
            if ((name.lower() in entries or search or contracts or requirements or restrictions or patterns or module or eligible or name in prose
                 or name in linked or commands or name in api_rows or recipes or constructors or options or name in ranges or name in inputs
                 or targets or name in packages or name in counts or name in properties or name in exports or name in mode_pages)
                    and not _private(Path(name))):
                files_by_name[name] = d["hash"]
        elif f["kind"] == "doc.unit" and d["type"] == "paragraph":
            if returns:
                last_paragraph = (name, d["end"])
            if name in prose and (name, d["section"]) not in ignored:
                paragraphs[name].append((line, d["end"]))
        elif f["kind"] == "doc.unit" and d["type"] == "literal":
            if (constructors or options) and (name, d["section"]) not in history and current_manual(name):
                python_blocks[name].append((line, d["end"]))
            if (recipes and (name, d["section"]) not in history and current_manual(name)
                    and ("/" not in name or name.startswith(("docs/", "doc/")))):
                recipe_blocks[name].append((line, d["end"]))
            parent = eligible.get((name, d["section"]))
            if patterns or module or parent or (commands and public_manual(name)
                                                and (name, d["section"]) not in replacements.skipped):
                prior = last_paragraph[1] if last_paragraph and last_paragraph[0] == name else 0
                examples[name].append((line, d["end"], prior, parent))
        elif f["kind"] == "doc.unit" and d["type"] == "heading":
            title = d["title"].strip("\x60")
            if (title in removed_env and name in public and not d.get("section_role")
                    and not doc_plan.is_archive(name)):
                yield name, line, title, "environment_read"
            elif title in hints and not _private(Path(name)):
                yield name, line, title, "heading"
            elif title in predicates and not _private(Path(name)):
                yield name, line, "is_" + title, "predicate"
        elif f["kind"] == "doc.mention":
            term = d["name"]
            if ((peer := headings.get(term)) and peer[0] != name and current_manual(name)
                    and not any(a <= line <= b for a, b in replacements.excluded.get(name, ()))):
                yield name, line, peer, "previous_text"
            if commands and (peer := replacements.command(name, line, term)) and public_manual(name):
                yield name, line, peer, "previous_text"
            if paths and (path := term.replace("\\", "/").removeprefix("./")) in paths:
                if not _private(Path(name)):
                    yield name, line, path, "source_path"
            elif term in hints and not _private(Path(name)):
                yield name, line, term, "inline"
            elif "call" in roles and "(" in term:
                for match in _CALL.finditer(term):
                    if "call" in hints.get(match[1], ()) and not _private(Path(name)):
                        yield name, line, match[1], "call"
    if not any((signatures, list_units, examples, paragraphs, units, linked, api_rows, recipe_blocks, python_blocks, heading_links,
                packages, counts, properties, exports, mode, ranges, inputs, mirrors, tables)):
        return
    budget, remaining = 1024 * 1024, 64
    # Existing example checks have first use of the shared read budget.
    def supplemental_only(path):
        return (path in list_units or path in mirrors or path in tables or path in related_fields) and not any(path in group for group in (
            examples, paragraphs, units, linked, api_rows, recipe_blocks, python_blocks, heading_links,
            packages, counts, properties, exports, mode_pages, ranges, inputs))

    def priority(path):
        existing = path in examples or path in paragraphs or path in units or path in linked or path in api_rows
        supplemental = path not in recipe_blocks and path not in heading_links
        extra = not existing and supplemental and path not in packages
        last = extra and path not in option_docs and path not in counts and path not in properties
        return supplemental_only(path), not existing, path not in examples, path not in paragraphs, supplemental, extra, last

    copy_pages, copy_bytes = 8, 262144
    for name in sorted(files_by_name, key=priority):
        digest = files_by_name[name]
        if not (name in signatures or name in list_units or name in related_fields or name in tables or name in python_blocks or name in recipe_blocks
                or name in examples or name in paragraphs or name in units
                or name in linked or name in api_rows or name in heading_links or name in packages or name in counts
                or name in properties or name in exports or name in mode_pages or name in ranges or name in inputs or name in mirrors):
            continue
        if budget <= 0 or not remaining:
            limits.add("example_budget")
            break
        extra = name in mirrors and supplemental_only(name)
        skip_copy = extra and (not copy_pages or copy_bytes <= 0)
        if skip_copy:
            limits.add("source_copy_budget")
            if name not in tables and name not in related_fields and name not in list_units and name not in signatures:
                continue
            extra = False
        remaining -= 1
        raw = storage().source(root, Path(name), min(_FILE_LIMIT, budget, copy_bytes if extra else budget))
        budget -= len(raw)
        if extra:
            copy_pages -= 1
            copy_bytes -= len(raw)
        if hashlib.sha256(raw).hexdigest() != digest:
            limits.add("example_unverified")
            continue
        lines = raw.decode("utf-8-sig").splitlines()
        if name in signatures:
            yield from python_methods.evidence(name, lines, signatures[name])
        if name in list_units:
            yield from lists.evidence(name, lines, list_units[name], _prose, limits)
        if name in related_fields:
            yield from field_context.evidence(name, lines, related_fields[name], _prose, limits)
        if name in tables:
            yield from table_variants.evidence(name, lines, tables[name], changes.table_variants)
        if name in mirrors and not skip_copy:
            yield from changes.source_copies.examples(name, lines, mirrors[name])
        if name in inputs:
            yield from input_policy.evidence(name, lines, inputs[name], _prose, edited, limits)
            if name in published:
                continue
        if name in ranges:
            yield from guard_ranges.evidence(name, lines, ranges[name], guards, limits)
        if name in mode_pages:
            for (page, at), spans in mode_units.items():
                if page == name:
                    if len(lines[at - 1]) > 2048:
                        limits.add("behavior_budget")
                    else:
                        mode_text[page, at] = _prose(lines[at - 1], spans, captions=False)
        if name in properties:
            for at, info in return_contracts.property_evidence(name, lines, properties[name], changes.manual_edits, limits):
                yield name, at, info, "property_prose"
        if name in exports:
            yield from return_contracts.export_evidence(name, lines, exports[name], facts, limits)
        if name in counts:
            yield from behavior.count_evidence(name, lines, counts[name], _prose, limits)
        if name in packages:
            yield from replacements.package_evidence(name, lines, packages[name], limits)
        for at, target in heading_links.get(name, ()):
            if not 0 < at <= len(lines) or len(lines[at - 1]) > 1024:
                limits.add("document_edit_budget")
                continue
            for peer in replacements.heading_labels(lines[at - 1], target):
                yield name, at, peer, "previous_text"
        for start, end in python_blocks.get(name, ()):
            for at, info, origin in call_examples.evidence(lines, start, end, constructors, options, limits):
                yield name, at, info, origin
        for start, end in recipe_blocks.get(name, ()):
            for at, target, exact in _recipe_examples(lines, start, end, recipes):
                yield name, at, ("Makefile", target, start, end, exact), "build_command"
        for at, targets in api_rows.get(name, {}).items():
            for target in sorted(targets):
                if 0 < at <= len(lines) and f"][{target[2]}]" in lines[at - 1]:
                    yield name, at, target, "former_declaration"
        if name in linked:
            for at, value, role in example_context.linked(lines, linked_units[name], linked[name]):
                yield name, at, value, role
        for start, unit in units.get(name, ()):
            source = "\n".join(lines[start - 1:unit["end"]])
            if unit["type"] == "item":
                if len(source) <= 1024:
                    for requirement in _listed_versions(source, bounds):
                        yield name, start, requirement, "setup_requirement"
                continue
            if len(source) <= 1024:
                contract = contracts.get((name, unit["section"]))
                requirement = requirements.get((name, unit["section"]))
                if requirement and return_contracts.missing_condition(source, *requirement[2:]):
                    yield name, start, requirement[:3], "option_requirement"
                if contract and contract[3] == "property_note" and return_contracts.note_matches(source, contract[2]):
                    yield name, start, contract[:2], "property_note"
                if unit["type"] == "quote":
                    continue
                calls = {} if search and search.events else None
                text = _prose(source, unit.get("prose_spans", ()), captions=False, flags=True, identifiers=calls)
                if name.lower() in entries:
                    for requirement in _setup_requirements(text, bounds):
                        yield name, start, requirement, "setup_requirement"
                if contract and contract[3] == "return_contract":
                    if return_contracts.matches(text, contract[2]):
                        yield name, start, contract[:2], "return_contract"
                if search:
                    search.read(name, start, text, calls)
                if restrictions and not doc_plan.is_archive(name):
                    if flags:
                        for delta, command in config_growth.command_limits(source, unit.get("prose_spans", ()), flags):
                            yield name, start + delta, command, "command_limit"
                    for term, pattern in features:
                        if hit := pattern.search(text):
                            yield name, start + text.count("\n", 0, hit.start()), term, "support_statement"
            else:
                if search:
                    search.limited = True
                if name.lower() in entries:
                    limits.add("manifest_dependencies_unavailable")
                if restrictions:
                    limits.add("support_budget")
                if (name, unit["section"]) in requirements:
                    limits.add("option_requirement_budget")
        for start, end in paragraphs.get(name, ()):
            for key, _ in withdrawn.sentences("\n".join(lines[start - 1:end])):
                if key in owners:
                    yield name, start, owners[key], "withdrawn_sentence"
        for start, end, prior, parent in examples.get(name, ()):
            if parent:
                for at, key in config_growth.example(lines, start, end, parent, configs):
                    yield name, at, key, "config_example"
            if not lines[start - 1].lstrip(" >\t").startswith(("\x60\x60\x60", "~~~")):
                continue
            # Only the first standalone call can illustrate a preceding return statement.
            if (prior and start < end and (prior == start - 1 or prior == start - 2 and not lines[prior].strip())
                    and (call := _EXAMPLE_CALL.fullmatch(lines[start])) and (old := returns.get(call[1]))):
                statement = lines[prior - 1]
                if "(" not in statement and _RETURN_VALUE.findall(statement) == [old]:
                    yield name, prior, call[1], "return_value"
            for at in range(start, end):
                if (commands and (peer := replacements.command(name, at + 1, lines[at].strip()))
                        and public_manual(name)):
                    yield name, at + 1, peer, "previous_text"
                if module and (m := _REQUIRE.fullmatch(lines[at])) and m[2] == module:
                    yield name, at + 1, module, "module_format"
                for term, role in _example_matches(lines[at], hints, patterns):
                    yield name, at + 1, term, role
    if mode and len(mode_text) == len(mode_units):
        yield from behavior.mode_evidence(mode, mode_text)
    if search:
        yield from search.results()
        if search.limited:
            limits.add("behavior_budget")


def public_document(name):
    return not _private(Path(name))


def public_manual(name):
    return public_document(name) and not doc_plan.is_archive(name)


def navigation_gaps(facts, edited):
    if not edited:
        return
    pages = {f["file"] for f in facts if f["kind"] == "doc.unit" and f["detail"]["type"] == "heading"
             and (f["file"], f["line"]) in edited}
    pages = {name for name in pages if public_manual(name)}
    if pages:
        yield from doc_outline.gaps(facts, pages, edited)


def edited_mentions(facts, edited):
    """Follow documented definitions, including those paired with an edited code value."""
    definitions = {(f["file"], f["detail"]["value_line"]) for f in facts
                   if f["kind"] == "doc.candidate" and "code_value" in f["detail"]
                   and (f["detail"]["target"], f["detail"]["target_line"]) in edited}
    names = {f["detail"]["name"] for f in facts if f["kind"] == "doc.definition"
             and ((f["file"], f["line"]) in edited or (f["file"], f["line"]) in definitions)
             and not _private(Path(f["file"]))}
    if not names:
        return set()
    return {(f["file"], f["line"], f["detail"]["name"]) for f in facts
            if f["kind"] == "doc.mention" and f["detail"]["name"] in names
            and not _private(Path(f["file"]))}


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


_PROPOSITION_SUBJECT = "proposition comparison"


def _pair_judgement(d, subject):
    return (d["subject"] == subject and d["role"] in ("independent", "equivalent", "sync", "conflict")
            and "source_context" not in d and "target_context" not in d)


def proposition_leads(facts, focus, edited=()):
    """Return one starting point per topic, without expanding all pairs or reading files."""
    anchors, excluded = {}, set()
    for f in facts:
        name, d = f["file"], f["detail"]
        if f["kind"] == "doc.unit" and name in focus and d.get("propositions") and not _private(Path(name)):
            for part in d["propositions"]:
                if part["kind"] in ("limit", "default", "metric", "conditional") and part.get("role") != "example":
                    candidate = (name, f["line"], len(d["propositions"]))
                    anchor = anchors.setdefault(part["topic"], candidate)
                    if candidate[:2] in edited and anchor[:2] not in edited:
                        anchors[part["topic"]] = candidate
        elif f["kind"] in ("doc.candidate", "doc.relation") and (name in focus or d.get("target") in focus):
            if d["role"] == "compare" or (f["kind"] == "doc.relation" and _pair_judgement(d, _PROPOSITION_SUBJECT)):
                excluded.add(frozenset(((name, f["line"]), (d["target"], d["target_line"]))))
    if not anchors:
        return
    for f in facts:
        if f["kind"] != "doc.unit":
            continue
        parts = f["detail"].get("propositions", ())
        for part in parts:
            anchor = anchors.get(part["topic"])
            if not anchor or part.get("role") == "example" or _private(Path(f["file"])):
                continue
            a, b = anchor[:2], (f["file"], f["line"])
            if a == b or (anchor[2] == len(parts) == 1 and frozenset((a, b)) in excluded):
                continue
            yield a, b
            del anchors[part["topic"]]
        if not anchors:
            break


def _pair_reviews(facts, origin, subject):
    """Reuse only whole-section evidence for the exact question, in either direction."""
    grouped = defaultdict(list)
    for fact in facts:
        if fact["kind"] != "doc.relation":
            continue
        d = fact["detail"]
        if not _pair_judgement(d, subject):
            continue
        a, b = (fact["file"], fact["line"]), (d["target"], d["target_line"])
        if origin == a:
            grouped[b].append((d, "outgoing"))
        elif origin == b:
            grouped[a].append((d, "incoming"))
    return grouped


def _pair_verdict(records):
    current = [(d, direction) for d, direction in records if d["status"] == "confirmed"]
    if not current:
        # Old line numbers can now identify different statements. Never replay their reasons.
        return {"status": "stale", **({"key": records[0][0]["key"]} if len(records) == 1 else {})}
    roles = {d["role"] for d, _ in current}
    if len(roles) > 1:
        return {"status": "ambiguous", "roles": sorted(roles)}
    d, direction = current[0]
    result = {"status": "confirmed", "role": d["role"], "key": d["key"], "direction": direction}
    if d.get("reason"):
        result["reason"] = d["reason"][:240]
        if len(d["reason"]) > 240:
            result["truncated"] = True
    return result


def proposition_review(root, facts, focus, query, offset):
    """Expand only the requested propositions and one page of same-topic evidence."""
    if len(focus) != 1 or not (m := re.fullmatch(r":([1-9]\d{0,8})", query.strip())):
        return None
    path, line = next(iter(focus)), int(m[1])
    if _private(Path(path)):
        return None
    seed = next((f for f in facts if f["file"] == path and f["kind"] == "doc.unit"
                 and f["line"] <= line <= f["detail"]["end"]), None)
    if not seed or not seed["detail"].get("propositions"):
        return None
    digests, exemptions, limits = {}, {}, {}
    groups = defaultdict(list)
    for f in facts:
        if f["kind"] == "doc.file":
            digests[f["file"]] = f["detail"]["hash"]
        elif f["kind"] == "doc.unit":
            for index, clause in enumerate(f["detail"].get("propositions", ())):
                if not (clause.get("candidate_limits") or "exemption_group" in clause):
                    continue
                position = (f["line"], index)
                group = (f["file"], *clause.get("exemption_group", position))
                groups[group].append(position)
                if "candidate_limits" in clause:
                    limits[group] = clause["candidate_limits"]
                    for n, ordinal, _ in limits[group]:
                        exemptions[f["file"], n, ordinal] = group
    lines = {}

    def expand(f, i, part):
        file, n, unit = f["file"], f["line"], f["detail"]
        if file not in lines:
            raw = storage().source(root, Path(file), _FILE_LIMIT)
            if not raw or hashlib.sha256(raw).hexdigest() != digests.get(file):
                return None
            lines[file] = raw.decode("utf-8-sig").splitlines()
        body = "\n".join(lines[file][n - 1:unit["end"]])
        if hashlib.sha256(body.encode()).hexdigest()[:24] != unit["content"]:
            return None
        # Unparsed context (a trailing exception, for example) must remain
        # visible even when the recognized fields happen to agree.
        cursor, residual = 0, []
        for clause in unit["propositions"]:
            a, b = clause["span"]
            if body[cursor:a].strip(" \t\n.!。！;；"):
                residual.append([cursor, a])
            cursor = b
        if body[cursor:].strip(" \t\n.!。！;；"):
            residual.append([cursor, len(body)])
        evidence = {k: body[a:b] for k, (a, b) in part["fields"].items()}
        scope = {}
        if (unit.get("premises") or part.get("lead")) and part.get("role") != "example":
            premises = list(unit.get("premises", ()))
            if "lead" in part:
                premises.append(part["lead"])
            scope["condition_candidates"] = [
                {"source": source, "line": at, "span": [a, b], "text": lines[file][at - 1][a:b]}
                for source, at, a, b in premises]
        if "actor_heading" in part:
            at, left, right = part["actor_heading"]
            scope["actor_candidate"] = {"source": "heading", "line": at, "span": [left, right],
                                        "text": lines[file][at - 1][left:right]}
        if "candidate_limits" in part or "exemption_group" in part:
            group = (file, *part.get("exemption_group", (n, i)))
            targets = limits.get(group, ())
            scope["limit_scope"] = {
                "status": "unresolved" if not targets else "candidate" if len(targets) == 1 else "ambiguous",
                "count": len(targets),
                "targets": [{"line": start, "ordinal": number, "sentence_line": at}
                            for start, number, at in targets[-8:]],
            }
        if group := exemptions.get((file, n, i)):
            refs = groups[group]
            ref = {"line": group[1], "ordinal": group[2]}
            if len(refs) > 1:
                ref.update(count=len(refs), targets=[{"line": at, "ordinal": index} for at, index in refs[:8]])
            scope["possible_exemption"] = ref
        role = part.get("role")
        if not role:
            modal = evidence.get("modal", "").casefold()
            if part["kind"] == "default":
                role = "default"
            elif modal in ("must", "must not", "必须", "禁止", "不得", "需") or (
                    part["kind"] == "limit" and not modal):
                role = "constraint"
            else:
                role = "unknown"
        return {"file": file, "line": n, "hash": unit["hash"], "ordinal": i,
                "sentence_line": n + body.count("\n", 0, part["span"][0]),
                "section": unit["section"][:128], "span": part["span"], "fields": part["fields"],
                "unparsed": residual, "compound": len(unit["propositions"]) > 1,
                "heading_scope": unit.get("heading_scope", ""),
                "evidence": evidence, "role": role, **scope,
                **{k: part[k] for k in ("kind", "operator", "value", "period_kind", "example_line", "boundary") if k in part}}

    selected, topics = [], defaultdict(list)
    for i, part in enumerate(seed["detail"]["propositions"]):
        row = expand(seed, i, part)
        if not row:
            return {"limited": True, "reason": "Recheck source size and current bytes before interpreting."}
        selected.append(row)
        if part["kind"] != "exemption":
            topics[part["topic"]].append(row)
    subject = _PROPOSITION_SUBJECT
    reviewed = _pair_reviews(facts, (path, seed["line"]), subject) if len(selected) == 1 else {}
    items, count, limited = [], 0, False
    for f in facts:
        if f["kind"] != "doc.unit":
            continue
        parts = f["detail"].get("propositions", ())
        records = reviewed.get((f["file"], f["line"])) if len(parts) == 1 else None
        verdict = _pair_verdict(records) if records else None
        if verdict and verdict.get("role") == "independent":
            continue
        for i, part in enumerate(parts):
            if part["topic"] not in topics or _private(Path(f["file"])):
                continue
            for source in topics[part["topic"]]:
                if f is seed and i <= source["ordinal"]:
                    continue
                count += 1
                if not offset < count <= offset + 12:
                    continue
                other = expand(f, i, part)
                if not other:
                    limited = True
                    continue
                diff = [k for k in ("role", "operator", "value", "period_kind") if source.get(k) != other.get(k)]
                if source.get("possible_exemption") or other.get("possible_exemption"):
                    diff.append("exception_scope")
                if source.get("condition_candidates") or other.get("condition_candidates"):
                    diff.append("condition_scope")
                if bool(source.get("actor_candidate")) != bool(other.get("actor_candidate")):
                    diff.append("actor_source")
                diff += [k for k in ("period", "unit", "modal", "trigger", "condition", "exception",
                                      "consequence", "otherwise")
                         if source["evidence"].get(k) != other["evidence"].get(k)]
                item = {"source_ordinal": source["ordinal"], "other": other, "differences": diff}
                if verdict:
                    item["semantic_review"] = verdict
                items.append(item)
    result = {"selected": selected, "items": items, "count": count, "limited": limited, "subject": subject,
              "status": "candidate", "more": count > offset + 12}
    if result["more"]:
        result["next_offset"] = offset + 12
    return result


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


def _test_material(name):
    """Classify locations, not authority. Keep manuals about testing in the manual tier."""
    parts = name.casefold().split("/")
    if parts[-1].split(".")[0] == "readme":
        return False
    for part in parts[:-1]:
        if part in {"docs", "doc", "wiki"}:
            return False
        if part in {"test", "tests", "__tests__"}:
            return True
    return False


def current_manual(name):
    return public_manual(name) and not _test_material(name)


def _related_manuals(units, hits):
    # The text scan may stop mid-page. Compare indexed digests without reading more files.
    blocks = defaultdict(dict)
    for name, entries in units.items():
        if not current_manual(name):
            continue
        history = False
        for line, unit in entries:
            if unit["type"] == "heading":
                history = unit.get("section_role") == "history"
            elif (not history and unit["type"] == "literal" and unit["end"] - line >= 3
                  and unit.get("content")):
                blocks[name].setdefault(unit["content"], line)
    return example_context.related_manuals(blocks, hits)


def _task_terms(query):
    """Prefer explicit identifiers and longer words without a language-specific stop list."""
    weights = {}
    for word in example_context.query_words(query):
        if not 0 < len(word) <= 128:
            continue
        quoted = len(word) > 2 and word.startswith("`") and word.endswith("`")
        token = word[1:-1] if quoted else word
        key = token.casefold()
        identifier = quoted or "_" in token or re.search(r"[a-z][A-Z]", token)
        weight = 32 if identifier else min(len(key), 12)
        weights[key] = max(weight, weights.get(key, 0))
    return weights


def _task_hit(lines, start, end, weights, phrases):
    # Score a single line so unrelated words across a long section cannot accumulate.
    best, hit = 0, None
    for at in range(start - 1, end):
        text = lines[at].casefold()
        score = sum(value for term, value in weights.items() if term in text)
        if score and any(phrase.search(text) for phrase in phrases):
            score += 3
        if score > best:
            best, hit = score, at
    return best, hit


def document_matches(root: Path, facts: list[dict], focus: set[str], query: str, *, offset=0, groups=(), graph=None) -> dict:
    """Look for unmarked text on demand. No prose index, implicit dependency or generated snippet."""
    terms = _task_terms(query)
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
    # Apply the page boundary after prioritizing live manuals, including on later pages.
    ordinary = not (groups or lookup or code)
    ranked = ordinary and len(terms) > 1
    phrases = ()
    if ranked:
        words = [word.strip("`").casefold() for word in example_context.query_words(query)]
        # Markdown emphasis may put underscores directly against either word.
        phrases = tuple(re.compile(r"(?<![^\W_])" + re.escape(a) + r"""[\s"“”'`*_]{1,6}""" +
                                   re.escape(b) + r"(?![^\W_])")
                        for a, b in zip(words, words[1:])
                        if a in terms and b in terms and min(len(a), len(b)) >= 4 and a != b)
    best = []
    examples = example_context.ExampleSearch(query) if ordinary else None
    # Retain strong matches from tests as separate reading locations, even if a
    # whole page of manual matches precedes them. Do not change explicit lookups.
    general = (ordinary or bool(groups)) and not focus
    tests = {name for name in files_by_name if _test_material(name)} if general else set()
    strongest_test = None
    names = (sorted(files_by_name, key=lambda p: (doc_plan.is_archive(p), p in tests))
             if groups or ordinary else files_by_name)
    for name in names:
        archive = doc_plan.is_archive(name)
        if ranked and seen > offset + 12 and best[0][0] > 0 and archive:
            skipped += 1
            continue
        digest = files_by_name[name]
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
        history = False
        inspect_examples = examples and examples.patterns and not archive
        for index, (line, u) in enumerate(units[name]):
            if u["type"] == "heading":
                history = u.get("section_role") == "history"
            if inspect_examples and u["type"] == "literal" and not history:
                examples.inspect(name, lines, line, u["end"])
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
            elif ranked:
                score, hit = _task_hit(lines, line, u["end"], terms, phrases)
            else:
                hit = next((i for i in range(line - 1, u["end"])
                            if any(t in lines[i].casefold() for t in terms)), None)
            if hit is not None:
                seen += 1
                if not ranked and seen <= offset:
                    continue
                if not ranked and len(matches) == 12:
                    more = True
                    break
                row = {"file": name, "line": line, "end": u["end"], "hash": u["hash"],
                       "match_line": hit + 1, "type": u["type"]}
                if ranked:
                    if u["type"] == "heading" and not archive and not history and name not in tests:
                        if settings := example_context.setting_examples(lines, units[name], index, terms):
                            row["setting_examples"] = settings
                            score += 32
                    tier = 0 if archive else 1 if name in tests else 2
                    if (tier == 1 and not offset and score > max(terms.values())
                            and (not strongest_test or score > strongest_test[0])):
                        strongest_test = score, name, hit + 1
                    candidate = (tier, score, -seen, row)
                    if len(best) < offset + 12:
                        heapq.heappush(best, candidate)
                    else:
                        heapq.heappushpop(best, candidate)
                    continue
                matches.append(row)
                if groups or code:
                    matches[-1]["matches"] = evidence
                if groups and inline and not history and not doc_plan.is_archive(name):
                    names_here = [group[m["term_index"]] for group, m in zip(groups, evidence)
                                  if m.get("kind") == "inline_code"]
                    if context := example_context.following(lines, units[name], index, names_here):
                        matches[-1]["example_context"] = context
    if ranked:
        matches = [item[-1] for item in sorted(best, reverse=True)[offset:]]
        more = seen > offset + 12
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
    if groups or ordinary:
        for row in matches:
            if doc_plan.is_archive(row["file"]):
                row["archive"] = True
            elif row["file"] in tests:
                row["test_material"] = True
    result = {"occurrences": matches, "search": search}
    if strongest_test:
        score, path, line = strongest_test
        if not any(r["file"] == path and r["match_line"] == line for r in matches):
            result["test_hits"] = [{"file": path, "line": line}]
        # A stronger test match may mean the topic is new to the manual.
        # Only suggest an existing entry point, never label it a text hit.
        if score > max((weight for tier, weight, _, _ in best if tier == 2), default=0):
            entries = [p for p in files_by_name if p.casefold() in {"docs/index.md", "doc/index.md"}]
            if len(entries) == 1 and all(r["file"] != entries[0] for r in matches):
                result["manual_entry"] = entries[0]
    if examples and examples.rows:
        result["example_hits"] = examples.rows
    if not focus and (ordinary or groups):
        hits = {row["file"] for row in matches + result.get("example_hits", [])}
        if hits and (peers := _related_manuals(units, hits)):
            result["related_manuals"] = peers[:4]
            if len(peers) > 4:
                search["related_manuals_limited"] = True
                search["limited"] = True
    if examples and examples.limited:
        search["examples_limited"] = True
        search["limited"] = True
    if groups and (sections := doc_outline.sections(facts, matches)):
        result["sections"] = sections
    return result
