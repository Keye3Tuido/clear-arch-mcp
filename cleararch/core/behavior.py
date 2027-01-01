"""Find review locations where changed code and its comments share manual vocabulary."""
from collections import Counter
import re

from . import guard_ranges, input_policy


_WORD = re.compile(r"--[a-zA-Z][\w-]{1,50}|[a-zA-Z]{3,48}|[\u3400-\u9fff]+")
_STOP = frozenset("""
    the and but for are not this that use used with from can will any all only into have has
    then also before after when where which should would may without these those first last
    return true false none null undefined const function class self var let else new set get
""".split())
_COMMENT = re.compile(r"^\s*(?://+|#+|\*+)\s+(.+)")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")
_EVENT = re.compile(r"\b(?:emit(?:s|ted|ting)?|fire[sd]?|firing|dispatch(?:es|ed|ing)?)\b|触发|派发", re.I)
_CALL = re.compile(r"`(\.[a-zA-Z_]\w{1,48}\(\))`")
_INVARIANT = re.compile(r"\b(?:must never|must not|cannot exceed)\b|不得|严禁|不能超过", re.I)
_BOUND = re.compile(r"^\s*(?:(?:let|const|var)\s+)?(?:[\w.#]+\s*=\s*|return\s+)(?:Math\.)?(?:min|max)\s*\(")
_UNTIL = re.compile(r"\buntil\b|直到|直至", re.I)
_GUARD = re.compile(r"^\s*if(?=[\s(]).*[{:] *$")
_COMPARE = re.compile(r"^\s*if(?=[\s(])[^<>{};]*[\w\])] *[<>]=? *[\w(].*[{:] *$")
_NOTICE = re.compile(r"^\s*(?:(?:const|let|var)\s+)?\w+\s*=\s*[A-Z]\w*_(?:MESSAGE|WARNING|NOTICE)\s*;?\s*$")


_COUNT = re.compile(r"[A-Z][A-Z0-9_]{1,62}")
_LIMIT_WORDS = frozenset(("LIMIT", "MAX", "MIN", "CAP", "QUOTA"))
_SKIP = re.compile(r"\b(?:skip(?:s|ped|ping)?|ignor(?:e[ds]?|ing)|filtered out|discard(?:s|ed|ing)?)\b|忽略|跳过|丢弃|过滤", re.I)
_EXPLICIT = re.compile(r"\b(?:including|excluding|included|excluded|count(?:ed|s)? toward[s]?)\b|包括|包含|不含|计入|除外", re.I)


def count_locations(facts, changed, current, limits):
    """Only inspect manual prose around a unique declaration already in the change scope."""
    if not changed:
        return {}
    mentions = {}
    remaining = 128
    for f in facts:
        d = f["detail"]
        if (f["kind"] == "doc.mention" and d.get("origin") == "code" and d.get("target") in changed
                and _COUNT.fullmatch(d["name"]) and _LIMIT_WORDS.intersection(d["name"].split("_"))
                and current(f["file"])):
            if not remaining:
                limits.add("behavior_budget")
                break
            remaining -= 1
            page = mentions.setdefault(f["file"], {})
            page[f["line"]] = None if f["line"] in page else (d["target"], d["target_line"], d["name"])
    if not mentions:
        return {}
    result, ignored = {}, set()
    remaining = 64
    for f in facts:
        name, start, d = f["file"], f["line"], f["detail"]
        if name not in mentions or f["kind"] != "doc.unit":
            continue
        if d.get("section_role"):
            ignored.add((name, d["section"]))
        if (d["type"] not in ("paragraph", "warning", "item", "quote") or (name, d["section"]) in ignored
                or not d.get("prose_spans")):
            continue
        hits = [(line, info) for line, info in mentions[name].items() if start <= line <= d["end"]]
        if len(hits) != 1 or not hits[0][1]:
            continue
        if not remaining:
            limits.add("behavior_budget")
            return result
        remaining -= 1
        line, info = hits[0]
        result.setdefault(name, []).append((start, line, d, info))
    return result


def count_evidence(name, lines, locations, prose, limits):
    seen = set()
    for start, line, unit, info in locations:
        # Repeated paragraphs still have individual declaration links in the normal queue.
        key = info, unit["content"]
        if key in seen:
            continue
        seen.add(key)
        end = unit["end"]
        if end - start > 12:
            limits.add("behavior_budget")
            continue
        text = "\n".join(lines[start - 1:end])
        if len(text) > 2048:
            limits.add("behavior_budget")
            continue
        term = "`" + info[2] + "`"
        spans = [s for s in unit["prose_spans"] if text[s[0]:s[1]] != term]
        text = prose(text, spans, captions=False)
        if text.count(term) != 1:
            continue
        before, _, after = text.partition(term)
        # A qualifier elsewhere in the paragraph may describe another rule.
        clause = re.split(r"[。.!?！？;；]", before)[-1] + " " + re.split(r"[。.!?！？;；]", after)[0]
        if (hit := _SKIP.search(text)) and not _EXPLICIT.search(clause):
            at = start + text.count("\n", 0, hit.start())
            yield name, at, (*info, line), "count_scope"


def policy_reviews(facts, topics, public, limits):
    """Bind an option, its failure and a scoped warning within a single manual section."""
    sections = {}
    for f in facts:
        d = f["detail"]
        if f["kind"] != "doc.unit" or d["type"] != "heading" or d.get("section_role"):
            continue
        names = topics.intersection(re.findall(r"[a-zA-Z]\w*", d["title"].lower()))
        if len(names) == 1 and public(f["file"]):
            sections[f["file"], d["section"]] = names.pop()
    if not sections:
        return
    units, active = {}, {}
    remaining = 512
    for f in facts:
        page, at, d = f["file"], f["line"], f["detail"]
        if f["kind"] == "doc.unit":
            key = page, d["section"]
            active.pop(page, None)
            if key in sections and d["type"] in ("paragraph", "warning", "item") and not d.get("section_role"):
                if not remaining:
                    limits.add("behavior_budget")
                    return
                remaining -= 1
                terms = set()
                units.setdefault(key, []).append((at, d["type"], terms))
                active[page] = d["end"], terms
        elif f["kind"] == "doc.mention" and page in active and at <= active[page][0]:
            active[page][1].add(d["name"])
    for key, entries in units.items():
        topic = sections[key]
        for i, (line, kind, terms) in enumerate(entries):
            if kind != "warning":
                continue
            errors = {t for t in terms if t.isidentifier() and t.endswith(("Error", "Exception"))}
            options = {t for t in terms if t.isidentifier() and _CAMEL.sub("_", t).lower().startswith(topic + "_")}
            if len(errors) != 1 or len(options) != 1:
                continue
            vicinity = [(n, role, names) for n, role, names in entries[max(0, i - 12):i + 13]
                        if abs(line - n) <= 48]
            nearby = [(n, names) for n, role, names in vicinity if role == "paragraph"]
            settings = [n for n, names in nearby if options & names]
            rules = {(n, field) for n, names in nearby if errors & names
                     for t in names if "=" in t and (field := t.partition("=")[0].strip()) in names and field.isidentifier()}
            if len(settings) != 1 or len(rules) != 1:
                continue
            rule, field = rules.pop()
            scopes = {t for n, role, names in vicinity if role == "item" and 0 < n - settings[0] <= 12
                      for t in (terms & names) - errors - options if t.isidentifier()}
            if len(scopes) != 1:
                continue
            scope = scopes.pop()
            # A manual may already discuss the field and filter together.
            if any(scope in names and any(t.partition("=")[0].strip() == field for t in names)
                   for _, names in nearby):
                continue
            yield dict(file=key[0], line=rule, action="review_policy_scope", status="candidate",
                       policy_name=field, option_line=settings[0], warning_line=line,
                       scope_option=next(iter(options)), scope_parameter=scope)
            break


def _boundaries(rows):
    """Locate paired evidence in adjacent added lines, even without a manual term."""
    for i, (path, line, raw) in enumerate(rows):
        note = _COMMENT.match(raw)
        if note:
            if note[1].startswith(("@", "TODO", "FIXME")):
                continue
            if _INVARIANT.search(note[1]):
                signal, pattern = "bounded_value", _BOUND
            elif _UNTIL.search(note[1]):
                signal, pattern = "until_guard", _GUARD
            else:
                continue
        elif _COMPARE.match(raw):
            signal, pattern = "conditional_notice", _NOTICE
        else:
            continue
        notes = [raw]
        for distance, (_, n, body) in enumerate(rows[i + 1:i + 4], 1):
            if n != line + distance or body.strip() in ("", "}", "else:", "} else {"):
                break
            if _COMMENT.match(body):
                notes.append(body)
                continue
            if signal == "conditional_notice" and len(body) - len(body.lstrip()) <= len(raw) - len(raw.lstrip()):
                break
            if pattern.search(body.split("//", 1)[0]):
                if signal == "until_guard" and len(words(" ".join(notes)) & words(body)) < 2:
                    break
                yield dict(file=path, line=line, action="review_behavior_limit", signal=signal, evidence_line=n)
                break
            if signal != "bounded_value" or not re.match(r"\s*(?:if\b|(?:const|let|var)\s+\w+\s*=)", body):
                break


def words(text):
    result = set()
    for word in _WORD.findall(_CAMEL.sub(" ", text)):
        if word[0] >= "\u3400":
            result.update(word[i:i+2] for i in range(len(word) - 1))
        else:
            word = word.lower()
            if not word.startswith("--") and len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
                word = word[:-1]
            if word not in _STOP:
                result.add(word)
    return result


_ADAPTER = re.compile(
    r"^\s*([a-z]\w{2,63}):\s*(?:\([^;]{1,128}?\)|\w+)\s*=>\s*(?:\(\{\s*\w+:\s*)?"
    r"([A-Z]\w{1,63})\.\w+\(\w+,\s*\{\s*([a-z]\w{2,63}):\s*true\s*\}\)")
_OUTPUT_CASE = re.compile(
    r"\b(?:must |can |will )?(?:return|emit|yield|produce)s?\s+(?:an? )?(string|number|boolean|bytes?)\s+or\b", re.I)


def _section_key(label):
    return re.sub(r"[\s_-]", "", label).casefold()


def mode_locations(modes, facts, current, limits):
    """Join the adapter heading, the mode definition and a section linking back to it."""
    if len(modes) != 1:
        return {}
    path, line, adapter, receiver, flag = modes[0]
    topic, mode = _section_key(adapter), _section_key(flag)
    suffix = _CAMEL.split(adapter)[-1]
    if suffix == adapter:
        return {}
    subjects, rules = [], []
    for f in facts:
        d = f["detail"]
        if f["kind"] != "doc.unit" or d["type"] != "heading" or d.get("section_role"):
            continue
        key = f["file"], d["section"]
        label = _section_key(d["title"])
        if label in (topic, topic + "s") and current(f["file"]):
            subjects.append(key)
        if label == mode and current(f["file"]):
            rules.append((key, f["line"]))
        if len(subjects) > 1 or len(rules) > 1:
            return {}
    if not subjects or not rules or subjects[0] == rules[0][0]:
        return {}
    subject, (rule, at) = subjects[0], rules[0]
    target = rule[0], at
    mentions, links, units, sections = {}, {}, {}, {}
    for f in facts:
        page, at, d = f["file"], f["line"], f["detail"]
        if page not in (subject[0], rule[0]):
            continue
        key = page, at
        if f["kind"] == "doc.unit" and d["type"] == "heading" and not d.get("section_role"):
            sections[page, d["section"]] = at, d["title"]
        elif f["kind"] == "doc.unit" and d["type"] == "paragraph" and at == d["end"]:
            section = page, d["section"]
            if not d.get("section_role") and (section == subject or page == rule[0]):
                units[key] = d
        elif f["kind"] == "doc.mention":
            mentions.setdefault(key, set()).add(d["name"])
        elif f["kind"] == "doc.link" and d.get("status") == "resolved" and d.get("target_line"):
            links.setdefault(key, set()).add((d["target"], d["target_line"]))
        if len(units) + len(mentions) + len(links) + len(sections) > 2048:
            limits.add("behavior_budget")
            return {}
    owners, definitions, peers = [], [], []
    for key, unit in units.items():
        section = key[0], unit["section"]
        names = mentions.get(key, set())
        if section == subject and receiver + suffix in names:
            owners.append(key)
        if section == rule and {flag, "true"} <= names:
            definitions.append(key)
        if section in sections and section not in (subject, rule) and flag in names and target in links.get(key, ()):
            peers.append((key, section))
    if not owners or len(definitions) != 1 or len(peers) != 1:
        return {}
    (peer, section), = peers
    heading, title = sections[section]
    linked = {k for k in owners if (rule[0], heading) in links.get(k, ())}
    return dict(source=(path, line, flag), definition=definitions[0], owner=min(owners),
                peer=(peer[1], title), linked=linked,
                spans={k: units[k].get("prose_spans", ()) for k in linked | set(definitions)})


def mode_evidence(locations, text):
    definition = locations["definition"]
    statement = text[definition]
    case = _OUTPUT_CASE.search(statement)
    if not case or re.search(r"\b(?:not|never|cannot|doesn't|can't)\s*$", statement[:case.start()], re.I):
        return
    kind = case[1].lower()
    if any(re.search(r"\b" + kind + r"s?\b", text.get(key, ""), re.I) for key in locations["linked"]):
        return
    page, at = locations["owner"]
    yield page, at, (*locations["source"], kind, *definition, *locations["peer"]), "mode_output"


def _revision_guard(rows):
    """Bind an ambiguity diagnostic to the guard that raises it, not to a mention of Git."""
    for i, (path, n, text) in enumerate(rows):
        if not re.match(r"\s*(?:raise|throw)\b", text):
            continue
        parts = [text]
        if text.rstrip().endswith("("):
            indent = len(text) - len(text.lstrip())
            for _, at, continuation in rows[i + 1:i + 6]:
                if at != n + len(parts) or len(continuation) - len(continuation.lstrip()) <= indent:
                    break
                if continuation.lstrip().startswith(("#", "//")):
                    break
                parts.append(continuation)
        block = " ".join(parts).lower()
        if (re.search(r"\b(?:short|abbreviated) (?:revision|commit|sha)\b|缩写提交|短提交", block)
                and re.search(r"\bambiguous\b|不唯一|歧义", block)
                and re.search(r"\bfull (?:commit|sha|hash)\b|完整提交", block)):
            return path, n


def revision_reviews(guards, facts, current, limits):
    if len(guards) != 1:
        return
    path, n = next(iter(guards))
    remaining = 64
    for f in facts:
        d = f["detail"]
        if f["kind"] != "doc.unit" or not d.get("short_git_refs") or not current(f["file"]):
            continue
        for at in d["short_git_refs"]:
            if not remaining:
                limits.add("behavior_budget")
                return
            remaining -= 1
            yield dict(file=f["file"], line=at, action="review_git_revision", target=path, target_line=n)


_SCRIPT_TEST = re.compile(r"""^\s*(?:test|it)\(\s*(['"`])(.{1,320}?)\1\s*,""")
_OPTION = re.compile(r"\b[a-z][a-z0-9]{1,36}[A-Z][a-zA-Z0-9]{1,42}\b")
_SUCCESS = re.compile(r"\b(?:allows?|accepts?|validates?|resolves?|works?|succeeds?)\b|允许|成功", re.I)
_FAILURE = re.compile(r"\b(?:rejects?|throws?|fails?|denies|cannot|forbids?)\b|拒绝|失败|抛出", re.I)


_DEFAULT_TEST = re.compile(r"([A-Za-z]\w{1,63})\.([A-Za-z]\w{1,63})"
                           r"(?: defaults to | 默认值为 ?)(true|false|\d{1,12})")


def test_default(rows, path, line, before, after, limits):
    if max(len(before), len(after)) > 512:
        return
    old, new = _SCRIPT_TEST.match(before), _SCRIPT_TEST.match(after)
    if not old or not new:
        return
    a, b = _DEFAULT_TEST.fullmatch(old[2]), _DEFAULT_TEST.fullmatch(new[2])
    if a and b and a.groups()[:2] == b.groups()[:2] and a[3] != b[3]:
        if len(rows) >= 16:
            limits.add("default_budget")
            return
        rows.append(((a[1], a[2]), a[3], b[3], path, line, "test_title"))


def default_reviews(rows, fields, public):
    """A test title describes intent. Only surface a unique old value under the same owner."""
    if not rows:
        return
    changes = {}
    for (owner, name), old, new, path, line, source in rows:
        identity = owner.casefold(), name
        changes[identity] = (old, new, path, line, source) if identity not in changes else None
    matches = {}
    for (page, at), _, (owner, name), value in fields:
        identity = owner.casefold(), name
        if not (change := changes.get(identity)) or not public(page):
            continue
        old, new, path, line, source = change
        roots = {"/".join(p.split("/")[:2]) for p in (path, page) if p.startswith(("packages/", "apps/", "libs/"))}
        if len(roots) > 1:
            continue
        if not value or value.lower() != old.lower() or identity in matches:
            matches[identity] = None
            continue
        matches[identity] = dict(action="review_default", file=page, line=at, target=path, target_line=line,
                                 edited_name=owner + "." + name, previous_default=old, new_default=new,
                                 default_source=source)
    yield from filter(None, matches.values())


def option_uses(sources, path, number, line, limits):
    if len(line) > 512 or not path.endswith((".ts", ".js", ".tsx", ".jsx", ".mjs", ".cjs")):
        return
    code = re.split(r"""['"`]|//|/\*""", line, maxsplit=1)[0]
    if code.lstrip().startswith("*"):
        return
    for token in _OPTION.finditer(code):
        if not token.start() or code[token.start() - 1] != ".":
            continue
        key = token[0]
        if key in sources:
            if sources[key] and sources[key][0] != path:
                sources[key] = None
        elif len(sources) < 128:
            sources[key] = path, number
        else:
            limits.add("condition_budget")


_EXCLUDED = re.compile(r"\b(?:not passed to|never reaches|does not (?:run|call|trigger|invoke)) `(\w+)` hooks?(?:[.,;]|$)")
_NO_CALL = re.compile(r"\b(?:does not|never) (?:run|call|trigger|invoke) `(\w+)` hooks?\.?$")


def _excluded_hooks(rows):
    """Keep the subject of a complete added declaration comment, before any examples."""
    previous, claims, prose = None, [], False
    for i, (path, line, text) in enumerate(rows):
        if previous is None or line != previous + 1:
            previous = line if text.strip() == "/**" else None
            claims, prose = [], True
        elif text.strip() == "*/":
            previous = None
            if i + 1 < len(rows) and rows[i + 1][1] == line + 1:
                decl = re.match(r"\s*export class ([A-Z]\w{1,63})\b", rows[i + 1][2])
                if decl:
                    for name, at in claims:
                        yield name, (path, at, decl[1])
        else:
            previous = line
            if "*/" in text or text.lstrip("* \t").startswith(("@internal", "@private")):
                previous = None
                continue
            if text.lstrip("* \t").startswith(("@", "```")):
                prose = False
            if prose and (match := _EXCLUDED.search(text)):
                if _OPTION.fullmatch(match[1]):
                    claims.append((match[1], line))


def _links_type(facts, page, at, subject):
    for f in facts:
        if f["file"] != page or f["line"] <= at:
            continue
        d = f["detail"]
        if f["kind"] == "doc.unit" and d["type"] == "heading":
            break
        if (f["kind"] == "doc.link" and d["status"] == "resolved"
                and d.get("fragment") == subject.lower()):
            return any(t["file"] == d["target"] and t["line"] == d.get("target_line")
                       and t["kind"] == "doc.unit" and t["detail"].get("title", "").strip("`") == subject
                       for t in facts)
    return False


def condition_reviews(sources, facts, additions, public, limits, excluded):
    """Correlate contrasting tests or explicit exclusions. Test outcomes remain unverified."""
    if not sources and not excluded:
        return
    headings = {}
    for f in facts:
        d = f["detail"]
        if f["kind"] != "doc.unit" or d["type"] != "heading" or d.get("section_role"):
            continue
        name = d["title"].strip("`")
        if (sources.get(name) or excluded.get(name)) and public(f["file"]):
            headings[name] = None if name in headings else (f["file"], f["line"])
    if not any(headings.values()):
        return
    pairs, negative, pending = {}, {}, None
    for path, line, text in additions:
        if pending:
            name, test, start, prev, indent = pending
            pending = None
            if (path == test and line == prev + 1 and line <= start + 24 and len(text) <= 512
                    and (not text.strip() or len(text) - len(text.lstrip()) > indent)
                    and not _SCRIPT_TEST.match(text)):
                code = re.split(r"""['"`]|//|/\*""", text, maxsplit=1)[0]
                if not code.lstrip().startswith("*") and excluded[name][2] in re.findall(r"\b\w+\b", code):
                    negative[name] = None if name in negative else (path, start)
                else:
                    pending = name, path, start, line, indent
        if len(text) > 512 or not (match := _SCRIPT_TEST.match(text)):
            continue
        title = re.sub(r"\$\{[^{}]*\}", "", match[2])
        if excluded and (skip := _NO_CALL.search(title)) and excluded.get(skip[1]) and headings.get(skip[1]):
            name = skip[1]
            src = excluded[name][0]
            roots = {"/".join(p.split("/")[:2]) for p in (src, path, headings[name][0])
                     if p.startswith(("packages/", "apps/", "libs/"))}
            if len(roots) <= 1 and text.rstrip().endswith("{"):
                pending = name, path, line, line, len(text) - len(text.lstrip())
        if re.search(r"\b(?:not|never|doesn't|shouldn't)\b|不允许|不会", title, re.I):
            continue
        success, failure = bool(_SUCCESS.search(title)), bool(_FAILURE.search(title))
        if success == failure:
            continue
        for name in sorted(set(_OPTION.findall(title))):
            if not headings.get(name) or not sources.get(name):
                continue
            src, _ = sources[name]
            roots = {"/".join(p.split("/")[:2]) for p in (src, path, headings[name][0])
                     if p.startswith(("packages/", "apps/", "libs/"))}
            if len(roots) > 1:
                continue
            pairs.setdefault((name, path), {}).setdefault(success, line)
    complete = Counter(name for (name, _), cases in pairs.items() if len(cases) == 2)
    count = 0
    for (name, path), cases in pairs.items():
        if len(cases) != 2 or complete[name] != 1:
            continue
        if count == 3:
            limits.add("condition_budget")
            return
        count += 1
        page, at = headings[name]
        src, number = sources[name]
        yield dict(action="review_test_conditions", file=page, line=at, target=src, target_line=number,
                   edited_name=name, test_file=path, positive_line=cases[True], negative_line=cases[False])
    for name, case in negative.items():
        if not case:
            continue
        page, at = headings[name]
        src, number, subject = excluded[name]
        if _links_type(facts, page, at, subject):
            continue
        if count == 3:
            limits.add("condition_budget")
            return
        count += 1
        yield dict(action="review_hook_exception", file=page, line=at, target=src, target_line=number,
                   edited_name=name, excluded_type=subject, test_file=case[0], negative_line=case[1])


class Changes:
    """Discard each hunk after extracting shared terms and comment coordinates."""

    def __init__(self):
        self.sources = []
        self.example_hunks = {}
        self.boundaries = []
        self.guards = []
        self.inputs = {}
        self.input_assertions = {}
        self.previous_rows = []
        self.source_copies = None
        self.copy_blocks = {}
        self.table_variants = []
        self.revision_guards = set()
        self.modes = []
        self.old_modes = set()
        self.changed_sources = set()
        self.events = {}
        self.contracts = {}
        self.property_locations = {}
        self.export_locations = {}
        self.release_conditions = {}
        self.constructors = {}
        self.public_options = {}
        self.manual_edits = set()
        self.signature_sources = {}
        self.version_edits = []
        self.replaced_headings = set()
        self.requirements = {}
        self.hunk = []
        self.excluded_hooks = {}
        self.has_comment = False
        self.limited = False

    def mode_change(self, path, number, row):
        if len(self.modes) >= 2 or len(row) > 513 or not (adapter := _ADAPTER.match(row[1:])):
            return
        if row.startswith("-"):
            if len(self.old_modes) < 64:
                self.old_modes.add(adapter.groups())
            else:
                self.limited = True
        elif len(self.old_modes) < 64 and adapter.groups() not in self.old_modes:
            self.modes.append((path, number, *adapter.groups()))

    def add(self, path, number, line):
        if path.endswith(".py") and len(line) <= 512 and re.match(
                r"\s*(?:except\s+\w+|#\s+.*(?:\b(?:if|when|because|unless|inside|while|without)\b|如果|除非|当.+时))",
                line, re.I):
            self.release_conditions.setdefault(path, number)
        if line.lstrip().startswith(("/", "#", "*")) and _COMMENT.match(line):
            self.has_comment = True
        if len(self.hunk) >= 128 or len(line) > 512:
            if self.has_comment or line.lstrip().startswith("if") or any(
                    _COMPARE.match(row[2]) for row in self.hunk[-3:]):
                self.limited = True
            return
        self.hunk.append((path, number, line))

    def flush(self):
        rows, self.hunk = self.hunk, []
        if rows and rows[0][0].endswith((".js", ".ts", ".mjs", ".cjs")):
            for name, claim in _excluded_hooks(rows):
                if len(self.excluded_hooks) >= 8 and name not in self.excluded_hooks:
                    self.limited = True
                    break
                self.excluded_hooks[name] = None if name in self.excluded_hooks else claim
        before, self.previous_rows = self.previous_rows, []
        if before and (len(before) > 128 or len(rows) >= 128):
            if any(".read_" in s or "os.getenv(" in s or "os.environ.get(" in s for s in before):
                self.limited = True
        elif before:
            for name, evidence in input_policy.compare(before, rows):
                if name in self.inputs:
                    self.inputs[name] = None
                elif len(self.inputs) < 16:
                    self.inputs[name] = evidence
                else:
                    self.limited = True
        self.old_modes.clear()
        if rows and len(self.revision_guards) < 2 and (guard := _revision_guard(rows)):
            self.revision_guards.add(guard)
        if len(rows) >= 2:
            for item in guard_ranges.extract(rows):
                if len(self.guards) == 4:
                    self.limited = True
                    break
                self.guards.append(item)
            for item in _boundaries(rows):
                if len(self.boundaries) == 3:
                    self.limited = True
                    break
                self.boundaries.append(item)
        if not self.has_comment:
            return
        self.has_comment = False
        comments, code = [], set()
        for path, n, line in rows:
            if match := _COMMENT.match(line):
                if not match[1].startswith(("@", "TODO", "FIXME")):
                    comments.append((path, n, words(match[1])))
            elif not line.lstrip().startswith(("#", "/", "*")):
                code.update(words(re.split(r"//|#", line, maxsplit=1)[0]))
        # A guard can change several event contracts, even for events the
        # comment does not name. Only follow explicit calls in the same hunk.
        for (path, n, line), (_, next_line, guard) in zip(rows, rows[1:]):
            if next_line != n + 1 or not re.match(r"\s*if\s*\(", guard):
                continue
            match = _COMMENT.match(line)
            if not match or match[1].startswith(("@", "TODO", "FIXME")) or not _EVENT.search(match[1]):
                continue
            for call in _CALL.findall(match[1]):
                if len(self.events) >= 24:
                    self.limited = True
                    break
                self.events.setdefault(call, (path, n))
        for path, n, terms in comments:
            anchors = terms & code
            flags = {t for t in terms if t.startswith("--")}
            if len(anchors) < 2 and not (anchors and len(flags) >= 2):
                continue
            if len(self.sources) >= 24:
                self.limited = True
                break
            self.sources.append((path, n, terms, anchors, flags, rows[0][1]))


class Matches:
    def __init__(self, sources, events):
        self.events = events
        self.event_hits = {}
        self.sources = sources
        self.vocabulary = set().union(*(s[2] for s in sources))
        self.counts = Counter()
        self.hits = []
        self.units = 0
        self.limited = False

    def read(self, name, start, text, identifiers):
        if identifiers and _EVENT.search(text):
            for call in identifiers:
                if call in self.events:
                    if len(self.event_hits) < 3:
                        self.event_hits[name, start] = self.events[call]
                    else:
                        self.limited = True
                    break
        if not self.sources:
            return
        self.units += 1
        # Tokens preserve substrings. Skip segmentation for unrelated paragraphs.
        if len(self.vocabulary) <= 32:
            lower = text.lower()
            if not any(token in lower for token in self.vocabulary):
                return
        tokens = self.vocabulary & words(text)
        self.counts.update(tokens)
        if len(tokens) >= 2:
            if len(self.hits) >= 512:
                self.limited = True
            else:
                self.hits.append((name, start, tokens))

    def results(self):
        best = {}
        # A frequent project noun alone is weak evidence. Count each paragraph once.
        uncommon = {t for t, count in self.counts.items() if count <= max(2, self.units // 25)}
        for name, start, tokens in self.hits:
            for path, n, terms, anchors, flags, hunk in self.sources:
                shared = tokens & terms
                paired = len(shared & flags) >= 2
                if not paired and len(shared & anchors & uncommon) < 2:
                    continue
                # Two words shared with a broad comment can describe an unrelated
                # operation. Chinese bigrams overlap and are not independent words.
                if not paired and len(shared & anchors) == 2 and sum(t.isascii() for t in anchors) >= 5:
                    continue
                score = sum(1 / self.counts[t] for t in sorted(shared))
                key = path, hunk
                rank = (paired, score, len(shared))
                if key not in best or rank > best[key][0]:
                    best[key] = rank, name, start, path, n
        seen = set(self.event_hits)
        for (name, start), target in self.event_hits.items():
            yield name, start, target, "behavior"
        for _, name, start, path, n in sorted(best.values(), key=lambda x: x[0], reverse=True):
            if (name, start) in seen:
                continue
            if len(seen) == 3:
                self.limited = True
                break
            seen.add((name, start))
            yield name, start, (path, n), "behavior"
