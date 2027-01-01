"""Compare claims within the evidence reviewed for each subject."""
from collections import Counter, defaultdict
import re

from .documents import key

SOURCE_ROLES = frozenset({"uses", "reference"})

_TIME = re.compile(r"([0-9]{1,24})(?:\.([0-9]{1,12}))?[ \t]*([a-z]+|毫秒|秒|分钟|小时)")
_MILLISECONDS = {
    **dict.fromkeys(("ms", "millisecond", "milliseconds", "毫秒"), 1),
    **dict.fromkeys(("s", "second", "seconds", "秒"), 1000),
    **dict.fromkeys(("min", "minute", "minutes", "分钟"), 60_000),
    **dict.fromkeys(("h", "hour", "hours", "小时"), 3_600_000),
}


_DURATION_UNITS = {
    **_MILLISECONDS, "millisecond": 1, "milliseconds": 1, "second": 1000, "seconds": 1000,
    "minute": 60000, "minutes": 60000, "hour": 3600000, "hours": 3600000,
}


def _interval(claim):
    """Counts are nonnegative integers. Defaults are exact, with fixed-point duration conversion."""
    value, op = claim["value"], claim["operator"]
    if op == "default":
        whole, _, fraction = value.partition(".")
        ticks = int(whole + fraction.ljust(3, "0"))
        if not ticks:
            return None  # Zero can encode a disabled option.
        unit = claim["evidence"]["unit"].casefold()
        factor = _DURATION_UNITS.get(unit)
        return ("duration" if factor else unit, ticks * (factor or 1), ticks * (factor or 1))
    if "." in value:
        return None
    n = int(value)
    return ("count", 0 if op == "le" else n, None if op == "ge" else n)


def interval_relation(a, b):
    """Compare closed intervals on one axis. None denotes an unbounded upper endpoint."""
    low, high = a
    other_low, other_high = b
    if a == b:
        return "equivalent"
    if (high is not None and high < other_low) or (other_high is not None and other_high < low):
        return "disjoint"
    if low >= other_low and (other_high is None or (high is not None and high <= other_high)):
        return "entails"
    if other_low >= low and (high is None or (other_high is not None and other_high <= high)):
        return "entailed_by"
    return "overlap"


def compare_constraints(source, other):
    """Compare the numeric predicate only, assuming a shared context. Never authorize edits."""
    def unknown(reason):
        return {"relation": "unknown", "other_preserves_source": None, "reason": reason}

    if source.get("role") != other.get("role"):
        return unknown("role")
    if source.get("possible_exemption") or other.get("possible_exemption"):
        return unknown("exception_scope")
    if source.get("condition_candidates") or other.get("condition_candidates"):
        return unknown("condition_scope")
    if source.get("actor_candidate") or other.get("actor_candidate"):
        return unknown("actor_scope")
    role, kind = source.get("role"), source["kind"]
    if role is not None and role not in ("constraint", "default"):
        return unknown(role)
    if kind != other["kind"] or kind not in ("default", "limit", "metric"):
        return unknown("non_numeric")
    if kind == "metric" and (role != "constraint" or any(
            row.get("operator") not in ("le", "ge") or not row["evidence"].get("unit")
            for row in (source, other))):
        return unknown("non_numeric")
    if source["unparsed"] or other["unparsed"] or source["compound"] or other["compound"]:
        return unknown("additional_context")
    if (source["section"] != other["section"] or source.get("heading_scope") != other.get("heading_scope")
            or (source["section"] and not source.get("heading_scope"))):
        return unknown("section")
    left, right = source["evidence"], other["evidence"]
    for key in ("actor", "action", "object", "trigger", "condition", "exception", "period", "modal"):
        if left.get(key) != right.get(key):
            return unknown(key)
    if left.get("modal", "").casefold() in ("may", "can", "可", "可以", "允许"):
        return unknown("ambiguous_modal")
    if kind in ("limit", "metric") and left.get("unit") != right.get("unit"):
        return unknown("unit")
    a, b = _interval(source), _interval(other)
    if not a or not b:
        return unknown("value")
    if a[0] != b[0]:
        return unknown("unit")
    relation = interval_relation(a[1:], b[1:])
    return {"relation": relation, "other_preserves_source": relation in ("equivalent", "entailed_by")}


def _subject(d):
    label = f'{d["name"]} ({d["aspect"]})'
    if not d.get("qualified"):
        return label
    if condition := d.get("qualifier"):
        label += f" [{condition}]"
        if len(label) <= 160:
            return label
    return None


def _durations(groups, literals):
    """Coalesce exact positive durations for comparison only. Preserve original values and line numbers."""
    if len(groups) < 2:
        return groups
    merged = defaultdict(list)
    for raw, rows in groups.items():
        value = raw
        if raw not in literals and len(raw) <= 64 and (m := _TIME.fullmatch(raw)):
            # Fixed-point arithmetic avoids rounding at either end of the range.
            # Zero, signs and unknown units may have implementation-specific meanings.
            factor = _MILLISECONDS.get(m[3])
            if factor and (ticks := int(m[1] + (m[2] or "").ljust(12, "0"))):
                value = ticks * factor
        merged[value].extend(rows)
    return merged


class ScopeIndex:
    """An assignment must bind one actual definition to a named document heading."""

    def __init__(self, facts):
        self.headings, self.claims = {}, Counter()
        unit = None
        for f in facts:
            d = f["detail"]
            if f["kind"] == "doc.file":
                unit = None
            elif f["kind"] == "doc.unit":
                unit = f["file"], f["line"]
                if d["type"] == "heading" and d.get("title", "").strip():
                    self.headings[unit] = d["title"].strip()
            elif f["kind"] == "doc.definition" and unit and d.get("value") and (subject := _subject(d)):
                self.claims[unit, subject] += 1

    def label(self, src, dst, subject):
        if self.claims[(src["file"], src["line"]), subject] == 1:
            return self.headings.get((dst["file"], dst["line"]))
        return None


def _alternatives(groups, scopes):
    """Select peers on one grouping axis, keeping unassigned claims visible."""
    if not scopes or len({axis for axis, _ in scopes.values()}) != 1:
        return lambda point: (groups,)
    by_label = defaultdict(lambda: defaultdict(list))
    for value, rows in groups.items():
        for row in rows:
            by_label[scopes.get(row[0])][value].append(row)

    def alternatives(point):
        if group := scopes.get(point):
            # Keep unknown claims visible to every group, without copying them
            # into every bucket. Representatives are chosen after filtering.
            return by_label[group], by_label[None]
        return (groups,)

    return alternatives


def _differences(groups, subject, reviewed, scopes):
    """Expose an unreviewed contrast for each claim without enumerating all pairs."""
    if len(groups) < 2:
        return
    alternatives = _alternatives(groups, scopes)
    covered = set()
    for value, occurrences in groups.items():
        for row in occurrences:
            point = row[0]
            if point in covered:
                continue
            # A decision on one pair says nothing about an unassigned third claim.
            match = next((other for peers in alternatives(point) for v, rows in peers.items() if v != value
                          for other in rows if other[0] != point and
                          (frozenset((point, other[0])), subject) not in reviewed), None)
            if not match:
                continue
            (dst, at, old), (src, start, current) = sorted((match, row))
            covered.update((src, dst))
            yield {"file": src[0], "line": src[1], "kind": "doc.candidate", "detail": {
                "target": dst[0], "target_line": dst[1], "role": "compare", "subject": subject,
                "status": "candidate", "document_value": current, "value_line": start,
                "target_value": old, "target_value_line": at}}


_DEFAULT_LABELS = {"default", "默认", "默认值"}
_FIELD_LABELS = {"type", "values", "类型", "取值", "可选值"} | _DEFAULT_LABELS


def default_fields(facts):
    """Bind a standalone default label to its option heading and enclosing group."""
    stack = []
    page = block = None
    for f in facts:
        d, at = f["detail"], f["line"]
        if page != f["file"]:
            page, block = f["file"], None
            stack.clear()
        if f["kind"] == "doc.unit":
            block = None
            if d["type"] == "heading":
                depth = d.get("level", 1)
                while stack and stack[-1][0] >= depth:
                    stack.pop()
                label = d.get("title", "").strip("`")
                # A template still owns its default, but cannot match a concrete option key.
                if (d.get("section_role") or len(label) > 160 or not all(
                        part.replace("-", "_").isidentifier() or re.fullmatch(r"<[\w-]+>", part)
                        for part in label.split("."))):
                    label = ""
                stack.append((depth, at, label))
            elif (stack and stack[-1][2] and at - stack[-1][1] <= 6
                  and d["type"] in ("item", "paragraph") and d.get("end") == at):
                block = at
        elif (f["kind"] == "doc.definition" and block == at and not d.get("qualified")
              and d["aspect"] == "definition" and d["name"].casefold() in _DEFAULT_LABELS):
            depth, _, label = stack[-1]
            parent, group = stack[-2][1:] if len(stack) > 1 else (0, "")
            owner, dot, name = label.rpartition(".")
            yield (page, at), (page, parent, depth), (owner if dot else group, name), d.get("value")


def _default_owners(facts):
    blocks, siblings = {}, defaultdict(set)
    for point, group, path, _ in default_fields(facts):
        siblings[group].add(path)
        blocks[point] = group, path
    return {point: ("field", key(".".join(path))) for point, (group, path) in blocks.items()
            if len(siblings[group]) > 1}


def _field_owners(facts):
    """Identify repeated parameter blocks, without turning headings into reviewed scopes."""
    page = heading = block = None
    stack, siblings, blocks, sections = [], {}, {}, set()
    for f in facts:
        kind, d = f["kind"], f["detail"]
        if f["file"] != page:
            page, heading, block = f["file"], None, None
            stack.clear()
        if kind == "doc.unit":
            block = None
            if d["type"] == "heading":
                level = d.get("level", 1)
                while stack and stack[-1][0] >= level:
                    stack.pop()
                title = d.get("title", "").strip("`")
                heading = None
                if (level > 1 and not d.get("section_role") and len(title) < 256
                        and all(part.isidentifier() for part in title.split("."))):
                    parent = stack[-1][1] if stack else 0
                    # A repeated API layout in one chapter says nothing about another.
                    chapter = next((line for depth, line in reversed(stack) if depth <= 2), 0)
                    heading = (page, parent, level), (page, chapter), key(title)
                stack.append((level, f["line"]))
            else:
                if heading and d["type"] == "paragraph" and d.get("prose_spans"):
                    block = f["line"], heading
                heading = None
        elif (kind == "doc.definition" and block and block[0] == f["line"]
              and d["name"].casefold() in {"type", "类型"} and d["aspect"] == "definition"):
            group, chapter, owner = block[1]
            if siblings.setdefault(group, owner) != owner:
                sections.add(chapter)
            blocks[page, f["line"]] = (chapter, owner)
            block = None
    return {point: ("field", owner) for point, (chapter, owner) in blocks.items() if chapter in sections}


def candidates(facts, declarations=()):
    """Group evidence by subject before selecting representative comparisons."""
    copies, claims = {}, defaultdict(lambda: defaultdict(list))
    quantities = defaultdict(lambda: defaultdict(list))
    reviewed, scopes = set(), defaultdict(dict)
    stale = defaultdict(dict)
    literals, qualifiers = defaultdict(set), {}
    fields = set()
    code = defaultdict(list)
    for f in declarations:
        d = f["detail"]
        if isinstance(d.get("name"), str) and d.get("aspect") in ("default", "definition"):
            code[d["name"], d["aspect"]].append(f)
    has_fields = False
    for f in facts:
        if f["kind"] == "doc.unit" and f["detail"].get("type_fields"):
            has_fields = True
        if f["kind"] != "doc.relation":
            continue
        d = f["detail"]
        point = f["file"], f["line"]
        if d["role"] == "scope":
            if d["status"] == "confirmed":
                scopes[d["subject"]][point] = (d["partition"], key(d["scope_label"]))
            else:
                # An edit in a separate service catalogue can reopen this exact
                # claim even if neither of the compared documents changed.
                anchor = d.get("target_candidate", {"file": d["target"], "line": d["target_line"]})
                stale[d["subject"]][point] = {"file": anchor["file"], "line": anchor["line"]}
        elif d["status"] == "confirmed" and d["role"] not in SOURCE_ROLES:
            # Knowing where a claim came from does not establish that it is accurate.
            pair = frozenset(((f["file"], f["line"]), (d["target"], d["target_line"])))
            reviewed.add((pair, d["subject"]))
    owners = _field_owners(facts) if has_fields else None
    local_fields = set()
    unit = None
    for f in facts:
        d = f["detail"]
        if f["kind"] == "doc.unit":
            unit = (f["file"], f["line"])
            if d["type"] != "paragraph":
                continue
            point = unit
            if q := d.get("quantity"):
                quantities[q["template"]][q["value"]].append((point, f["line"], q["literal"] + " " + q["measure"]))
            # Keep one representative for comparisons with unclassified paragraphs.
            if d.get("type_fields") and owners and point in owners:
                if d["content"] in local_fields:
                    continue
                local_fields.add(d["content"])
            other = copies.setdefault(d["content"], point)
            subject = "identical paragraph"
            if point != other and (frozenset((point, other)), subject) not in reviewed:
                yield {"file": point[0], "line": point[1], "kind": "doc.candidate", "detail": {
                    "target": other[0], "target_line": other[1], "role": "duplicate",
                    "subject": subject, "status": "candidate"}}
        elif f["kind"] == "doc.definition" and unit and d.get("value") and (subject := _subject(d)):
            label = (d["name"], d["aspect"])
            point = unit
            claims[subject][d["value"]].append((point, f["line"], d["value"]))
            if d.get("literal"):
                literals[subject].add(d["value"])
            if d.get("qualified"):
                qualifiers[subject] = d["qualifier"]
                continue
            if d["aspect"] == "definition" and d["name"].casefold() in _FIELD_LABELS:
                fields.add(subject)
            # A dynamic value prevents comparison but still counts as a declaration.
            if len(code.get(label, ())) == 1 and isinstance(code[label][0]["detail"].get("value"), str):
                decl = code[label][0]
                declared = (decl["file"], decl["line"])
                if (frozenset((point, declared)), subject) not in reviewed:
                    yield {"file": point[0], "line": point[1], "kind": "doc.candidate", "detail": {
                        "target": declared[0], "target_line": declared[1], "role": "compare",
                        "subject": subject, "status": "candidate", "document_value": d["value"],
                        "value_line": f["line"], "code_value": decl["detail"]["value"]}}
    for groups in quantities.values():
        yield from _differences(groups, "quantity in matching prose", reviewed, None)
    default_owners = None
    for subject, groups in claims.items():
        groups = _durations(groups, literals.get(subject, ()))
        partition = scopes.get(subject)
        if len(groups) > 1 and subject in fields and not partition and subject not in stale:
            if owners is None:
                owners = _field_owners(facts)
            partition = owners
            if subject.partition(" ")[0].casefold() in _DEFAULT_LABELS:
                if default_owners is None:
                    default_owners = _default_owners(facts)
                partition = owners | default_owners
        for candidate in _differences(groups, subject, reviewed, partition):
            if subject in qualifiers:
                candidate["detail"]["qualifier"] = qualifiers[subject]
            if anchors := stale.get(subject):
                d = candidate["detail"]
                points = ((candidate["file"], candidate["line"]), (d["target"], d["target_line"]))
                if affected := [anchors[p] for p in points if p in anchors]:
                    d["stale_scopes"] = affected
            yield candidate
