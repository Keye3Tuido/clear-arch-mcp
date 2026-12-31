"""Trace a reading location to its heading and an authored local contents list."""
from collections import defaultdict


def _index(facts, pages):
    headings, items, links = defaultdict(dict), defaultdict(set), defaultdict(dict)
    for f in facts:
        path = f["file"]
        if path not in pages:
            continue
        line, d = f["line"], f["detail"]
        if f["kind"] == "doc.unit":
            if d["type"] == "heading":
                headings[path][line] = d
            elif d["type"] == "item" and d["end"] == line:
                items[path].add(line)
        elif f["kind"] == "doc.link":
            target = d.get("target_line")
            if (line in links[path] or d.get("role") != "navigation" or d.get("status") != "resolved"
                    or d.get("target") != path or not target or target <= line):
                links[path][line] = None
            else:
                links[path][line] = target
    for path, titles in headings.items():
        local = {n: at for n, at in links[path].items() if n in items[path] and at in titles}
        yield path, titles, _contents(local), set(local.values())


def _contents(local):
    # A single reference is not evidence of a hand-maintained contents list.
    result = {}
    run = 0
    for n in sorted(local):
        run = run + 1 if n - 1 in local and local[n - 1] < local[n] else 1
        if run < 3:
            continue
        for item in range(n - 2 if run == 3 else n, n + 1):
            at = local[item]
            result[at] = item if at not in result else None
    # Repeated destinations cannot identify one authoritative list.
    return {at: n for at, n in result.items() if n}


def sections(facts, matches):
    """Group a page of hits by immediate heading. Never turn a boundary into a hit."""
    by_file = defaultdict(list)
    for row in matches:
        if not row.get("archive"):
            by_file[row["file"]].append(row["line"])
    if not by_file:
        return []
    result = []
    for path, titles, toc, _ in _index(facts, by_file):
        starts = sorted(titles)
        destinations = {n: at for at, n in toc.items()}
        groups = {}
        for line in by_file[path]:
            pos = destinations.get(line, line)
            heading = next((at for at in reversed(starts) if at <= pos), None)
            if heading is None or titles[heading].get("section_role"):
                continue
            groups.setdefault(heading, []).append(line)
        for i, at in enumerate(starts):
            if at not in groups:
                continue
            row = {"file": path, "heading_line": at, "hits": groups[at]}
            if i + 1 < len(starts):
                row["next_heading_line"] = starts[i + 1]
            if at in toc:
                row["toc_line"] = toc[at]
            result.append(row)
    return result


def gaps(facts, pages, edited):
    """Review edited, unlisted headings only between adjacent listed siblings."""
    for path, titles, toc, listed in _index(facts, pages):
        starts = sorted(titles)
        for before, at, after in zip(starts, starts[1:], starts[2:]):
            if (path, at) not in edited or at in listed or before not in toc or after not in toc:
                continue
            if (toc[after] == toc[before] + 1 and toc[after] < before
                    and titles[before]["level"] == titles[at]["level"] == titles[after]["level"]
                    and not any(titles[n].get("section_role") for n in (before, at, after))):
                yield path, at, toc[before], toc[after]
