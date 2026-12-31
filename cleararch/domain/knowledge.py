"""Project-local knowledge evidence. Text equality never proves interchangeability."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
import re

from .changes import intersects
from .documents import key

# Whole-project counts, local samples. Every endpoint can also be addressed by path and :line.
_LIMIT = 12
KINDS = frozenset({"uses", "reference", "equivalent", "sync", "conflict", "independent"})


def validate_relation(item):
    if (not isinstance(item, dict) or not isinstance(item.get("kind"), str) or item["kind"] not in KINDS
            or not isinstance(item.get("key"), str) or not re.fullmatch("[0-9a-f]{64}", item["key"])
            or not isinstance(item.get("subject"), str) or not 1 <= len(item["subject"].strip()) <= 160):
        raise ValueError("invalid document relation")
    for side in ("source", "target"):
        p = item.get(side)
        if (not isinstance(p, dict) or not isinstance(p.get("file"), str) or not p["file"]
                or p["file"].startswith("/") or ".." in p["file"].split("/")
                or type(p.get("line")) is not int or p["line"] < 1 or not isinstance(p.get("hash"), str)
                or not re.fullmatch(r"(?:[0-9a-f]{24}|[0-9a-f]{64})", p["hash"])):
            raise ValueError(f"invalid document relation {side}")


def _differences(groups, subject, reviewed):
    """Expose an unreviewed contrast for each claim without enumerating all pairs."""
    if len(groups) < 2:
        return
    covered = set()
    for value, occurrences in groups.items():
        for point, line in occurrences:
            if point in covered:
                continue
            # Skip the whole same-value bucket. A previous pairwise decision
            # does not answer whether a third use applies in the same context.
            match = next(((p, n, v) for v, rows in groups.items() if v != value
                          for p, n in rows if p != point and (frozenset((point, p)), subject) not in reviewed), None)
            if not match:
                continue
            (dst, at, old), (src, start, current) = sorted((match, (point, line, value)))
            covered.update((src, dst))
            yield {"file": src[0], "line": src[1], "kind": "doc.candidate", "detail": {
                "target": dst[0], "target_line": dst[1], "role": "compare", "subject": subject,
                "status": "candidate", "document_value": current, "value_line": start,
                "target_value": old, "target_value_line": at}}


def candidates(facts, declarations=()):
    """Group evidence by subject before selecting representative comparisons."""
    copies, claims = {}, defaultdict(lambda: defaultdict(list))
    reviewed = set()
    code = defaultdict(list)
    for f in declarations:
        d = f["detail"]
        if isinstance(d.get("name"), str) and d.get("aspect") in ("default", "definition"):
            code[d["name"], d["aspect"]].append(f)
    for f in facts:
        if f["kind"] == "doc.relation" and f["detail"]["status"] == "confirmed":
            d = f["detail"]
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
            other = copies.setdefault(d["content"], point)
            subject = "identical paragraph"
            if point != other and (frozenset((point, other)), subject) not in reviewed:
                yield {"file": point[0], "line": point[1], "kind": "doc.candidate", "detail": {
                    "target": other[0], "target_line": other[1], "role": "duplicate",
                    "subject": subject, "status": "candidate"}}
        elif (f["kind"] == "doc.definition" and unit and d.get("value") and not d.get("qualified")):
            label = (d["name"], d["aspect"])
            point = unit
            claims[label][d["value"]].append((point, f["line"]))
            # A dynamic value prevents comparison but still counts as a declaration.
            if len(code.get(label, ())) == 1 and isinstance(code[label][0]["detail"].get("value"), str):
                decl = code[label][0]
                declared = (decl["file"], decl["line"])
                subject = f'{d["name"]} ({d["aspect"]})'
                if (frozenset((point, declared)), subject) not in reviewed:
                    yield {"file": point[0], "line": point[1], "kind": "doc.candidate", "detail": {
                        "target": declared[0], "target_line": declared[1], "role": "compare",
                        "subject": subject, "status": "candidate", "document_value": d["value"],
                        "value_line": f["line"], "code_value": decl["detail"]["value"]}}
    for (name, aspect), groups in claims.items():
        yield from _differences(groups, f"{name} ({aspect})", reviewed)


def _section(units, name, line):
    """Match a specific unit, its ancestor anchors and (for a heading) its complete section."""
    ancestors, current = [], None
    for (path, start), unit in units.items():
        if path != name:
            continue
        level = unit.get("level")
        if current:
            if level and level <= current["level"]:
                break
            current["end"] = unit["end"]
        elif level:
            while ancestors and ancestors[-1][0] >= level:
                ancestors.pop()
            ancestors.append((level, start))
        if start <= line <= unit["end"]:
            current = {"start": start, "end": unit["end"], "level": level or 0,
                       "parents": {n for _, n in ancestors}}
            if not level:
                break
    return current


def _unit_routes(facts):
    """Each authored use can affect its own unit and links to containing sections."""
    routes, headings, route = {}, [], None
    for f in facts:
        path, line, d = f["file"], f["line"], f["detail"]
        if f["kind"] == "doc.file":
            headings, route = [], None
        elif f["kind"] == "doc.unit":
            if level := d.get("level"):
                while headings and headings[-1][0] >= level:
                    headings.pop()
                headings.append((level, line))
            route = (line, *(n for _, n in reversed(headings) if n != line))
            routes[path, line] = route
        elif route and f["kind"] in {"doc.link", "doc.anchor", "doc.mention", "doc.definition"}:
            routes[path, line] = route
    return routes


def _impacts(facts, paths, deps, section=None, offset=0):
    """Follow uses across language boundaries. Navigation and suggestions remain direct leads."""
    incoming = defaultdict(list)
    docs = set()
    routes = _unit_routes(facts) if section else {}

    def add(src, line, dst, at, role, status, confirmed):
        if src == dst and (not section or at is None):
            return
        anchor = routes[dst, at][0] if (dst, at) in routes else None
        incoming[dst, anchor].append((src, line, role, status, confirmed))

    for f in facts:
        d, src, line = f["detail"], f["file"], f["line"]
        if f["kind"] == "doc.file":
            docs.add(src)
        if not (dst := d.get("target")):
            continue
        role, status = d.get("role", "mention"), d["status"]
        certain = role in ("uses", "embed") and status in ("resolved", "confirmed")
        add(src, line, dst, d.get("target_line"), role, status, certain)
        if role in {"sync", "conflict", "equivalent", "compare", "duplicate"}:
            add(dst, d["target_line"], src, line, role, status, False)
    for dep in deps:
        if dep.kind not in {"doc_uses", "doc_embed", "doc_semantic"}:
            certain = dep.kind != "inferred_include"
            add(dep.src, dep.line, dep.dst, None, dep.kind, "resolved" if certain else "inferred", certain)
    reached = set(paths)
    todo = deque((p, None) for p in sorted(paths))
    local = set()
    if section:
        todo.extend((p, n) for p, n in incoming if p in paths and n is not None
                    and (n in section["parents"] or section["start"] <= n <= section["end"]))
    seen, sample = set(), []
    while todo:
        target, anchor = todo.popleft()
        # Consume each reverse bucket once, even for a cycle of uses within one file.
        for path, line, role, status, certain in incoming.pop((target, anchor), ()):
            if certain:
                if path not in reached:
                    todo.append((path, None))
                reached.add(path)
                if route := routes.get((path, line)):
                    if path in paths and not section["start"] <= route[0] <= section["end"]:
                        local.add(route[0])
                    todo.extend((path, n) for n in route if (path, n) in incoming)
            edge = (path, line if section else None, target, role, status)
            if edge not in seen and len(seen) >= offset and len(sample) < _LIMIT:
                sample.append({"file": path, "line": line, "target": target, "role": role,
                               "status": status, "propagates": certain})
            seen.add(edge)
    affected = reached.difference(paths)
    result = {"dependencies": len(affected), "documents": len(affected & docs),
              "edges": len(seen), "examples": sample}
    if section:
        result["local_units"] = len(local)
    return result


def _brief(data):
    # Keep an unabridged destination in the source. A preview cannot be used as replacement text.
    row = {}
    for k, v in data.items():
        if isinstance(v, str) and len(v) > 256:
            row[k] = v[:255] + "…"
            row["truncated"] = True
        elif isinstance(v, (list, tuple)):
            row[k] = list(v[:_LIMIT])
            if len(v) > _LIMIT:
                row["truncated"] = True
        else:
            row[k] = v
    return row


def describe(facts, focus, query="", *, context=False, deps=(), offset=0):
    """Index a single graph snapshot. Return offsets and digests, never another copy of the book."""
    terms = [key(w) for w in query.split()[:8] if len(w) <= 128]
    line = int(m[1]) if (m := re.fullmatch(r":(\d{1,9})", query.strip())) else None
    groups = defaultdict(list)
    totals, selected = Counter(), Counter()
    matches = set()
    units = {}
    touches = intersects(focus)
    unit = None
    for f in facts:
        name, n, data = f["file"], f["line"], f["detail"]
        kind = f["kind"][4:]
        totals[kind] += 1
        if kind == "unit":
            unit = (name, n)
            # Ordinary checks return counts and dependency routes, not a second
            # project-wide index of paragraphs. Only lookups need unit contents.
            if context or line:
                units[unit] = data
            if focus and name not in focus:
                continue
            if not context and not line and not terms:
                selected[kind] += 1
                continue
        if kind in ("file", "anchor"):
            continue
        target = data.get("target")
        relevant = (not focus or name in focus or target in focus or touches(data.get("candidates"))
                    or kind == "relation" and any(data.get(k, {}).get("file") in focus
                                                  for k in ("source_candidate", "target_candidate")))
        if line:
            source_hit = (n <= line <= data.get("end", n) or data.get("value_line") == line)
            target_hit = (kind in ("candidate", "relation") and target in focus and
                          line in (data.get("target_line"), data.get("target_value_line")))
            relevant &= (source_hit and (not focus or name in focus)) or target_hit
        elif terms:
            text = key(" ".join([name, *(data.get(k, "") for k in ("title", "name", "raw", "subject", "target"))]))
            relevant &= any(w in text for w in terms)
        if not relevant:
            continue
        selected[kind] += 1
        if selected[kind] <= offset or len(groups[kind]) >= _LIMIT:
            continue
        if kind == "unit":
            if context and (not terms or line or data.get("title") or focus):
                groups[kind].append(unit)
            continue
        row = {"file": name, "line": n, **_brief(data)}
        if unit and kind in ("link", "definition", "mention"):
            row["unit"] = unit[1]
            matches.add(unit)
        elif kind in ("relation", "candidate"):
            matches.add((name, n))
        if target and data.get("target_line"):
            matches.add((target, data["target_line"]))
        groups[kind].append(row)
    result = {"totals": dict(totals), "selected": dict(selected),
              "impact": _impacts(facts, focus, deps, offset=offset) if focus else None}
    if line and len(focus) == 1 and (section := _section(units, next(iter(focus)), line)):
        result["unit_impact"] = _impacts(facts, focus, deps, section, offset)
    for kind in ("definition", "mention", "link", "candidate", "relation"):
        if groups[kind]:
            result[kind + "s"] = groups[kind]
    if context:
        requested = list(dict.fromkeys([*groups["unit"], *sorted(matches)]))
        result["units"] = [{"file": p, "line": n, **_brief(units[p, n])}
                           for p, n in requested if (p, n) in units][:_LIMIT * 2]
        result["lookup"] = "Use paths plus query=':line' to get a specific unit. Read it before judging meaning."
        result["offset"] = offset
        counts = [*selected.values(), (result["impact"] or {}).get("edges", 0),
                  result.get("unit_impact", {}).get("edges", 0)]
        if max(counts) > offset + _LIMIT:
            result["next_offset"] = offset + _LIMIT
    return result
