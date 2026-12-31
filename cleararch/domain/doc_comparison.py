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
    """Only different named groups within one verified partition are disjoint."""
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


def candidates(facts, declarations=()):
    """Group evidence by subject before selecting representative comparisons."""
    copies, claims = {}, defaultdict(lambda: defaultdict(list))
    quantities = defaultdict(lambda: defaultdict(list))
    reviewed, scopes = set(), defaultdict(dict)
    stale = defaultdict(dict)
    literals, qualifiers = defaultdict(set), {}
    code = defaultdict(list)
    for f in declarations:
        d = f["detail"]
        if isinstance(d.get("name"), str) and d.get("aspect") in ("default", "definition"):
            code[d["name"], d["aspect"]].append(f)
    for f in facts:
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
    for subject, groups in claims.items():
        groups = _durations(groups, literals.get(subject, ()))
        for candidate in _differences(groups, subject, reviewed, scopes.get(subject)):
            if subject in qualifiers:
                candidate["detail"]["qualifier"] = qualifiers[subject]
            if anchors := stale.get(subject):
                d = candidate["detail"]
                points = ((candidate["file"], candidate["line"]), (d["target"], d["target_line"]))
                if affected := [anchors[p] for p in points if p in anchors]:
                    d["stale_scopes"] = affected
            yield candidate
