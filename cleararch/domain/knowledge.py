"""Project-local knowledge evidence. Text equality never proves interchangeability."""
from __future__ import annotations

from collections import Counter, defaultdict
import re

from .changes import intersects
from .doc_comparison import candidates as candidates
from .doc_comparison import compare_constraints as compare_constraints
from .doc_impact import impacts, section_at
from .documents import key

# Whole-project counts, local samples. Every endpoint can also be addressed by path and :line.
_LIMIT = 12
KINDS = frozenset({"uses", "reference", "equivalent", "sync", "conflict", "independent", "scope"})


def partition_name(item):
    partition = item.get("partition", "")
    if item.get("kind") == "scope":
        if not isinstance(partition, str) or not 1 <= len(partition.strip()) <= 80 or not partition.isprintable():
            raise ValueError("scope needs a named partition of mutually exclusive groups (1–80 characters)")
        return partition.strip()
    if partition != "":
        raise ValueError("only a scope can specify a partition")
    return ""


def validate_relation(item):
    if (not isinstance(item, dict) or not isinstance(item.get("kind"), str) or item["kind"] not in KINDS
            or not isinstance(item.get("key"), str) or not re.fullmatch("[0-9a-f]{64}", item["key"])
            or not isinstance(item.get("subject"), str) or not 1 <= len(item["subject"].strip()) <= 160):
        raise ValueError("invalid document relation")
    partition_name(item)
    for side in ("source", "target"):
        p = item.get(side)
        if (not isinstance(p, dict) or not isinstance(p.get("file"), str) or not p["file"]
                or p["file"].startswith("/") or ".." in p["file"].split("/")
                or type(p.get("line")) is not int or p["line"] < 1 or not isinstance(p.get("hash"), str)
                or p.get("context", "section") not in ("section", "field")
                or (p.get("context") == "field" and len(p["hash"]) != 24)
                or not re.fullmatch(r"(?:[0-9a-f]{24}|[0-9a-f]{64})", p["hash"])):
            raise ValueError(f"invalid document relation {side}")


def _brief(data):
    # Keep an unabridged destination in the source. A preview cannot be used as replacement text.
    row = {}
    for k, v in data.items():
        if k in ("prose_spans", "heading_scope"):
            continue
        if k == "propositions":
            row["proposition_count"] = len(v)
            continue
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


def describe(facts, focus, query="", *, context=False, deps=(), offset=0, matched=None):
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
        if matched is not None:
            # The bounded prose scan already applied the offset. Unrelated
            # definitions, references and routes must not add empty search pages.
            if kind == "unit" and (name, n) in matched:
                units[name, n] = data
                groups["unit"].append((name, n))
                selected[kind] += 1
            continue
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
        scope_hit = kind == "candidate" and any(
            p["file"] in focus and (not line or p["line"] == line) for p in data.get("stale_scopes", ()))
        relevant = (not focus or name in focus or target in focus or touches(data.get("candidates"))
                    or scope_hit
                    or kind == "relation" and any(data.get(k, {}).get("file") in focus
                                                  for k in ("source_candidate", "target_candidate")))
        if line:
            source_hit = (n <= line <= data.get("end", n) or data.get("value_line") == line)
            target_hit = (kind in ("candidate", "relation") and target in focus and
                          line in (data.get("target_line"), data.get("target_value_line")))
            move_hit = kind == "relation" and any(
                point["file"] in focus and point["line"] == line
                for k in ("source_candidate", "target_candidate") if (point := data.get(k)))
            relevant &= (source_hit and (not focus or name in focus)) or target_hit or move_hit or scope_hit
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
              "impact": impacts(facts, focus, deps, offset, _LIMIT) if focus and matched is None else None}
    if line and len(focus) == 1 and (section := section_at(units, next(iter(focus)), line)):
        result["unit_impact"] = impacts(facts, focus, deps, offset, _LIMIT, section)
    for kind in ("definition", "mention", "link", "candidate", "relation"):
        if groups[kind]:
            result[kind + "s"] = groups[kind]
    if context:
        requested = list(matched) if matched is not None else list(dict.fromkeys([*groups["unit"], *sorted(matches)]))
        result["units"] = [{"file": p, "line": n, **_brief(units[p, n])}
                           for p, n in requested if (p, n) in units][:_LIMIT * 2]
        result["lookup"] = "Use paths plus query=':line' to get a specific unit. Read it before judging meaning."
        result["offset"] = offset
        counts = [0, *selected.values()]
        for view in (result["impact"], result.get("unit_impact")):
            if view:
                counts.extend((view["edges"], view.get("review", {}).get("edges", 0)))
        if max(counts) > offset + _LIMIT:
            result["next_offset"] = offset + _LIMIT
    return result
