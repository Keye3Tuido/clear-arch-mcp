"""Find other manuals whose assumptions may depend on a shared option contract."""
import re

from .return_contracts import manual_prefix


_FIELD = re.compile(r"`([a-zA-Z]\w{1,63})`\s+\([A-Za-z]+(?: \| [A-Za-z]+)*\):?")
_CALL = re.compile(r"\b[A-Za-z]\w{2,47}\.[A-Za-z]\w{1,63}\b")
_SCOPE = re.compile(r"\b(?:assumes?|requires?|must|expects?|only|always|never|guarantees?)\b|假设|必须|仅限|始终|保证", re.I)


def _changes(properties):
    # Use two nearby declarations in the same source, each tied to one manual.
    owners, additions = {}, {}
    for page, sections in properties.items():
        for (_, field, item), (rows, _, _) in sections.items():
            if item:
                continue
            for source, line, _, added, _, _ in rows:
                if not added:
                    continue
                key = source, line, field
                owners.setdefault(key, set()).add(page)
                additions[key] = " ".join(added)
    previous = None
    for key in sorted(additions):
        first, previous = previous, key
        path, line, name = key
        if (not first or first[0] != path or line - first[1] > 24 or first[2] == name
                or len(owners[key]) != 1 or owners[first] != owners[key]):
            continue
        left, right = additions[first], additions[key]
        calls = set(_CALL.findall(left)) & set(_CALL.findall(right))
        if len(calls) != 1:
            continue
        tokens = re.findall(r"\w+", left.casefold())
        other = re.findall(r"\w+", right.casefold())
        phrases = {tuple(other[i:i + 5]) for i in range(len(other) - 4)}
        if not any(tuple(tokens[i:i + 5]) in phrases for i in range(len(tokens) - 4)):
            continue
        page, = owners[key]
        shared = set(re.findall(r"\b[a-z]{5,}\b", left.lower())) & set(re.findall(r"\b[a-z]{5,}\b", right.lower()))
        yield page, calls.pop(), shared, dict(target=path, target_line=first[1], related_line=line,
                                             edited_name=first[2], related_name=name)


def locations(properties, facts, public, limits):
    groups = list(_changes(properties))
    if not groups:
        return {}
    if len(groups) > 4:
        limits.add("field_context_budget")
        return {}
    headings = {page: {} for page, *_ in groups}
    parents = {page: [] for page in headings}
    for f in facts:
        page, d = f["file"], f["detail"]
        if page not in headings or f["kind"] != "doc.unit" or d["type"] != "heading":
            continue
        stack = parents[page]
        while stack and stack[-1][0] >= d["level"]:
            stack.pop()
        if not d.get("section_role") and (m := _FIELD.fullmatch(d["title"])):
            section = d["level"], stack[-1][1] if stack else None
            headings[page].setdefault(m[1], []).append((section, f["line"]))
        stack.append((d["level"], f["line"]))
    candidates = {}
    for manual, call, shared, info in groups:
        fields = headings[manual]
        names = info["edited_name"], info["related_name"]
        if any(len(fields.get(n, ())) != 1 for n in names):
            continue
        section, anchor = fields[names[0]][0]
        siblings = {n for n, rows in fields.items() if len(rows) == 1 and rows[0][0] == section}
        related = {n for n in siblings.difference(names)
                   if n.lower() in shared or n.lower().removesuffix("s") in shared}
        if not related or not set(names) <= siblings:
            continue
        mentions, pages = {}, set()
        prefix = manual_prefix(manual)
        for f in facts:
            if f["kind"] != "doc.mention" or f["file"] == manual:
                continue
            term, page = f["detail"]["name"], f["file"]
            if term != call and term not in siblings:
                continue
            if manual_prefix(page) != prefix or not public(page):
                continue
            if term in related:
                pages.add(page)
            mentions.setdefault((page, f["line"]), set()).add(term)
            if len(mentions) > 512:
                limits.add("field_context_budget")
                return {}
        if not pages:
            continue
        for f in facts:
            page, at, d = f["file"], f["line"], f["detail"]
            if (page not in pages or f["kind"] != "doc.unit" or d["type"] != "paragraph" or d.get("section_role")
                    or d["end"] - at >= 16 or d.get("prose_spans") is None):
                continue
            terms = set().union(*(mentions.get((page, n), ()) for n in range(at, d["end"] + 1)))
            if len((terms & siblings).difference(names)) < 2 or not related & terms:
                continue
            if call in terms and set(names) <= terms:
                continue
            if sum(map(len, candidates.values())) >= 32:
                limits.add("field_context_budget")
                return {}
            row = dict(info, definition=manual, definition_line=anchor)
            candidates.setdefault(page, []).append((at, d, call.partition(".")[0], row))
    return candidates


def evidence(page, lines, candidates, prose, limits):
    for at, unit, namespace, info in candidates:
        text = "\n".join(lines[at - 1:unit["end"]])
        if len(text) > 2048:
            limits.add("field_context_budget")
            continue
        visible = prose(text, unit["prose_spans"], captions=False)
        if not _SCOPE.search(visible) or namespace.casefold() not in re.findall(r"\w+", visible.casefold()):
            continue
        yield page, at, info, "field_context"
