"""Trace confirmed uses first, then review leads that no longer prove a dependency."""
from collections import defaultdict, deque

_UNCERTAIN = {"stale", "missing-file", "missing-anchor", "unverified-anchor", "ambiguous-anchor", "possible-move"}


def section_at(units, name, line):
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


def _incoming(facts, deps, routes):
    incoming = defaultdict(list)
    docs, unavailable = set(), set()

    def add(src, line, dst, at, role, status, confirmed):
        if src == dst and (not routes or at is None):
            return
        anchor = routes[dst, at][0] if (dst, at) in routes else None
        incoming[dst, anchor].append((src, line, role, status, confirmed))

    for f in facts:
        d, src, line = f["detail"], f["file"], f["line"]
        if f["kind"] == "doc.file":
            docs.add(src)
        if d.get("source_unavailable"):
            unavailable.add(src)
        if not (dst := d.get("target")):
            continue
        role, status = d.get("role", "mention"), d["status"]
        if role == "scope":
            continue
        certain = role in ("uses", "embed") and status in ("resolved", "confirmed")
        add(src, line, dst, d.get("target_line"), role, status, certain)
        if role in {"sync", "conflict", "equivalent", "compare", "duplicate"}:
            add(dst, d["target_line"], src, line, role, status, False)
        # A move suggestion can be followed only for review. Keep the historical
        # path addressable as well, including when both endpoints were renamed.
        if role == "uses" and status == "stale" and (d.get("source_candidate") or d.get("target_candidate")):
            a, b = d.get("source_candidate", {}), d.get("target_candidate", {})
            add(a.get("file", src), a.get("line", line), b.get("file", dst), b.get("line", d["target_line"]),
                role, "possible-move", False)
    for dep in deps:
        if dep.kind not in {"doc_uses", "doc_embed", "doc_semantic"}:
            certain = dep.kind != "inferred_include"
            add(dep.src, dep.line, dep.dst, None, dep.kind, "resolved" if certain else "inferred", certain)
    return incoming, docs, unavailable


def impacts(facts, paths, deps, offset, limit, section=None):
    """Visit each reverse bucket once. Uncertain paths cannot expand the confirmed frontier."""
    routes = _unit_routes(facts) if section else {}
    incoming, docs, unavailable = _incoming(facts, deps, routes)
    queue = deque((p, None, 0) for p in sorted(paths))
    if section:
        queue.extend((p, n, 0) for p, n in incoming if p in paths and n is not None
                     and (n in section["parents"] or section["start"] <= n <= section["end"]))
    reached, local = set(paths), set()
    seeds = []

    def edges(review):
        if review:
            for target, row in seeds:
                yield target, row, 1
        while queue:
            target, anchor, depth = queue.popleft()
            for row in incoming.pop((target, anchor), ()):
                yield target, row, depth + 1

    def walk(review):
        seen, sample, files = set(), [], set()
        for target, row, depth in edges(review):
            path, line, role, status, certain = row
            uncertain = role in {"uses", "embed", "asset"} and status in _UNCERTAIN
            if certain or review and uncertain:
                if path not in reached:
                    reached.add(path)
                    queue.append((path, None, depth))
                if route := routes.get((path, line)):
                    if path in paths and not section["start"] <= route[0] <= section["end"]:
                        local.add(route[0])
                    queue.extend((path, n, depth) for n in route if (path, n) in incoming)
                if path not in paths and path not in unavailable:
                    files.add(path)
            elif review:
                continue
            elif uncertain:
                seeds.append((target, row))
            edge = path, line if section else None, target, role, status
            if edge not in seen and len(seen) >= offset and len(sample) < limit:
                detail = {"depth": depth} if review else {"propagates": certain}
                if path in unavailable:
                    detail["source_unavailable"] = True
                sample.append({"file": path, "line": line, "target": target, "role": role,
                               "status": status, **detail})
            seen.add(edge)
        result = {"files" if review else "dependencies": len(files), "documents": len(files & docs),
                  "edges": len(seen), "examples": sample}
        if section:
            result["local_units"] = len(local)
        return result, files

    result, confirmed = walk(False)
    if seeds:
        # Consume only the remaining buckets. A known route takes priority over
        # an uncertain route, even when the latter would have been shorter.
        review, pending = walk(True)
        review["additional"] = len(pending - confirmed)
        if section:
            review["local_units"] -= result["local_units"]
        result["review"] = review
    return result
