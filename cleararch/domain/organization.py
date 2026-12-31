"""Conservative local editing primitives. A plan is a proposal for a reader to inspect."""
from __future__ import annotations

from collections import Counter, defaultdict
import posixpath
import re
from urllib.parse import quote

ACTIONS = frozenset({"deduplicate", "link", "outline", "reorder", "repair"})
_SEQUENCE = re.compile(
    r"步骤|流程|过程|顺序|操作指南|第[一二三四五六七八九十\d]+[步章节]|首先|然后|接着|最后|前提|先决|随后|"
    r"此前|之后|之前|期间|直到|警告|注意|否则|例外|除非|不要|不得|必须|先.{1,64}再|紧接|其次|下一步|"
    r"第\s*[一二三四五六七八九十\d]+\s*[步章节]|如果|仅当|只有|当.{1,48}时|前置|稍后|重复执行|依次|"
    r"(?<!\d)(?:\d{1,2}:\d{2}(?::\d{2})?|\d{4}[-/年]\d{1,2}[-/月]\d{1,2})(?!\d)|"
    r"\b(?:procedure|steps?|first|then|next|after|before|finally|until|unless|except|warning|must|never|"
    r"prerequisites?|if|when|during|repeat|subsequently|previously|earlier|later|secondly)\b",
    re.I)
_MARKUP = re.compile(r"[#<>[\]{}|*_~!\\`]|\w+://|^\s*(?:[-+:;=]|\d+[.)、])")
_HEADING = re.compile(r"^[\w \u3000.-]+$")
_ORDINAL = re.compile(
    r"^(?:[（(]?(?:\d{1,6}|[零一二三四五六七八九十百]+|[IVXLCDM]+)[.．、)）：:](?!\d)|"
    r"第\s*[\d零一二三四五六七八九十百]+\s*(?:天|日|周|阶段|部分)|"
    r"(?:day|phase|part|stage|week)\s+\d+\b)", re.I)
_PRESERVE = {"metadata", "comment", "literal", "opaque", "mixed", "table", "quote", "step", "warning",
             "destination", "claim", "continuation"}


def _protected(units, lines):
    """An instruction or warning protects its surrounding section, including child headings."""
    stack, parents, blocked = [], {}, set()
    for n, d in units:
        if d["type"] == "heading":
            while stack and stack[-1][0] >= d["level"]:
                stack.pop()
            stack.append((d["level"], n))
        chain = [v for _, v in stack] or [0]
        parents[n] = chain
        if (d["type"] in {"step", "warning"} or (d["type"] == "heading" and _ORDINAL.match(d["title"]))
                or (d["type"] in {"heading", "paragraph", "item", "quote", "mixed", "continuation"}
                    and _SEQUENCE.search("".join(lines[n - 1:d["end"]])))):
            blocked.add(chain[-1])
    return {n for n, chain in parents.items() if blocked.intersection(chain)}


def _outline(units, links, lines, protected):
    titles = [(n, u) for n, u in units if u.get("level") == 1]
    sections = [(n, u) for n, u in units if u.get("level") == 2]
    if len(titles) != 1 or not 3 <= len(sections) <= 32 or protected:
        return None
    n, title = titles[0]
    if sections[0][0] < n or any(d["raw"].startswith("#") for d in links):
        return None
    items = []
    for _, u in sections:
        label, fragment = u["title"], u["section"]
        if (not 0 < len(label) <= 80 or not _HEADING.fullmatch(label) or not fragment
                or label.casefold() in {"目录", "contents", "table of contents"}):
            return None
        items.append(f"- [{label}](#{quote(fragment, safe='-_')})")
    end = title["end"]
    newline = "\r\n" if lines[end - 1].endswith("\r\n") else "\n"
    return end, end, newline + newline.join(items) + newline + newline, "outline", ""


def _link(name, line, mentions, locations):
    # Add navigation only around a single, explicitly marked term. Never change prose or code.
    if len(mentions) != 1 or line.count("`") != 2:
        return None
    m = mentions[0]
    target = m.get("target")
    if m.get("status") != "candidate" or not target or target == name:
        return None
    marker = "`" + m["name"] + "`"
    if marker not in line or not re.fullmatch(r"[\w.-]+", m["name"]):
        return None
    if _MARKUP.search(line.replace(marker, "")):
        return None
    section = locations.get((target, m["target_line"]))
    if not section:
        return None
    path = posixpath.relpath(target, posixpath.dirname(name) or ".")
    url = quote(path, safe="/-_.").replace("~", "%7E") + "#" + quote(section, safe="-_")
    return line.replace(marker, f"[{marker}]({url})"), target


def _reorder(lines, units, links, protected, order):
    """Permute independent level-two sections. Require a bijection and move their bodies intact."""
    headings = [(line, u) for line, u in units if u.get("level") == 2]
    top = [line for line, u in units if u.get("level") == 1]
    current = [u["section"] for _, u in headings]
    if (not 2 <= len(order) <= 32 or len(order) != len(set(order)) or set(current) != set(order)
            or len(top) != 1 or top[0] > headings[0][0]):
        raise ValueError("list each level-two section anchor exactly once under one document title")
    if list(order) == current:
        return []
    if (protected or any(u["type"] not in {"heading", "paragraph", "item"} for _, u in units)
            or any(u["type"] == "heading" and u["level"] > 2 for _, u in units)
            or any(d["role"] in {"uses", "embed", "unresolved"} or d["raw"].startswith("#") for d in links)):
        raise ValueError("ordered, nested or protected content; keep the current reading order")
    if len({u["title"] for _, u in headings}) != len(order):
        raise ValueError("ambiguous headings; keep the original order")
    starts = [n - 1 for n, _ in headings] + [len(lines)]
    blocks = {k: "".join(lines[a:b]) for k, a, b in zip(current, starts, starts[1:])}
    newline = "\r\n" if lines[starts[0]].endswith("\r\n") else "\n"
    result = []
    for i, key in enumerate(order):
        body = blocks[key]
        if i + 1 < len(order):
            if not body.endswith("\n"):
                body += newline
            if not body.endswith(newline * 2):
                body += newline
        result.append(body)
    return [(starts[0], len(lines), "".join(result), "reorder", "")]


def _repair(name, lines, facts, moves):
    """Edit only the authored destination. A reference-style use shares its definition."""
    if not isinstance(moves, dict) or not 1 <= len(moves) <= 64:
        raise ValueError("supply 1–64 reviewed old and new project paths in moves")
    for path in (*moves, *moves.values()):
        if (not isinstance(path, str) or any(p.startswith(".") or not p for p in path.split("/"))
                or "\\" in path or ":" in path or any(ord(ch) < 32 for ch in path)):
            raise ValueError("moves must use non-hidden project-relative paths with forward slashes")
    changes = []
    for f in facts:
        if f["kind"] != "doc.link" or f["file"] != name:
            continue
        d, n = f["detail"], f["line"]
        old = d.get("target")
        if old not in moves or d["status"] != "missing-file":
            continue
        if d["syntax"] == "reference" and d["role"] != "destination":
            continue
        raw = d["raw"]
        col = d.get("column", 0) - 1
        if (col < 0 or not lines[n - 1].startswith(raw, col) or raw.startswith(("/", "\\"))
                or not raw or "\n" in raw):
            raise ValueError(f"cannot safely replace the destination at {name}:{n}")
        target = moves[old]
        relative = posixpath.relpath(target, posixpath.dirname(name) or ".")
        suffix = raw[len(re.split(r"[?#]", raw, maxsplit=1)[0]):]
        url = quote(relative, safe="/-_.") + suffix
        changes.append({"line": n, "column": col + 1, "before": raw, "after": url,
                        "action": "repair", "old_target": old, "target": target})
    _check_size(changes)
    for c in sorted(changes, key=lambda c: (c["line"], c["column"]), reverse=True):
        i, start = c["line"] - 1, c["column"] - 1
        if not lines[i].startswith(c["before"], start):
            raise ValueError("overlapping destinations; inspect the document directly")
        lines[i] = lines[i][:start] + c["after"] + lines[i][start + len(c["before"]):]
    return "".join(lines), changes


def _check_size(changes):
    if len(changes) > 64:
        raise ValueError("more than 64 operations; review a smaller selection")
    if sum(len(c["before"].encode()) + len(c["after"].encode()) for c in changes) > 24576:
        raise ValueError("preview exceeds 24 KiB; narrow the selection")


def propose(name, raw, facts, actions, start=1, end=None, order=(), moves=None):
    """Compute nonoverlapping splices in original line coordinates, preserving encoding and line endings."""
    text = raw.decode("utf-8-sig")
    lines = text.splitlines(keepends=True)
    bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    if "repair" in actions or moves:
        if actions != {"repair"} or start != 1 or end is not None or order:
            raise ValueError("request repair alone for one complete document with moves")
        updated, changes = _repair(name, lines, facts, moves)
        return bom + updated.encode(), changes
    last = len(lines) if end is None else end
    units, links, protected, definitions, reviewed = [], [], set(), {}, set()
    mentions = defaultdict(list)
    section = ""
    for f in facts:
        kind, path, n, d = (f[k] for k in ("kind", "file", "line", "detail"))
        if kind == "doc.unit":
            section = d["section"]
            if path == name:
                units.append((n, d))
        if kind == "doc.definition":
            definitions[(path, n)] = section
        if kind == "doc.relation" and d["target"] == name:
            protected.add(d["target_line"])
            reviewed.add(d["target_line"])
        if path != name:
            continue
        if kind == "doc.mention":
            mentions[n].append(d)
        elif kind == "doc.link":
            links.append(d)
            protected.add(n)
        elif kind in {"doc.anchor", "doc.relation"}:
            protected.add(n)
            reviewed.add(n)
    sequential = _protected(units, lines)
    protected.update(sequential)
    patches = []
    markdown = not name.lower().endswith(".txt")
    if "reorder" in actions or order:
        if actions != {"reorder"} or start != 1 or end is not None or not markdown:
            raise ValueError("request reorder alone for one complete Markdown document")
        patches = _reorder(lines, units, links, sequential | reviewed, order)
    if markdown and "outline" in actions and start == 1 and last >= len(lines):
        if proposal := _outline(units, links, lines, sequential):
            patches.append(proposal)
    previous = None
    for n, u in units:
        prior = previous
        previous = None
        if u["type"] != "paragraph" or n != u["end"] or n in protected or n < start or n > last:
            continue
        body = lines[n - 1]
        if "deduplicate" in actions and not _MARKUP.search(body) and body[0].isalnum():
            # Review identities distinguish the occurrences that this preview compares.
            previous = (n, u["section"])
            if (prior and prior[1] == u["section"] and n > prior[0] + 1
                    and lines[prior[0] - 1].rstrip("\r\n") == body.rstrip("\r\n")
                    and all(not s.strip() for s in lines[prior[0]:n - 1])):
                patches.append((prior[0], n, "", "deduplicate", ""))
                continue
        if markdown and "link" in actions and (link := _link(name, body, mentions[n], definitions)):
            patches.append((n - 1, n, link[0], "link", link[1]))
    changes, chunks, cursor = [], [], 0
    for left, right, updated, action, target in sorted(patches):
        if left < cursor:
            raise ValueError("overlapping operations; request actions separately")
        original = "".join(lines[left:right])
        if action != "reorder" and max(len(original), len(updated)) > 4096:
            raise ValueError(f"long edit near line {left + 1}; review the source directly")
        changes.append({"action": action, "line": left + 1, "remove_lines": right - left,
                        "before": original, "after": updated, "target": target})
        chunks.extend(("".join(lines[cursor:left]), updated))
        cursor = right
    chunks.extend(lines[cursor:])
    _check_size(changes)
    return bom + "".join(chunks).encode(), changes


def _verify_repair(before, after, changes):
    changed = {c["line"] for c in changes}
    mapped = {(c["old_target"], c["before"]): (c["target"], c["after"]) for c in changes}

    def structure(facts, original):
        for f in facts:
            d, n = f["detail"], f["line"]
            if f["kind"] == "doc.unit":
                unchanged = not any(n <= k <= d["end"] for k in changed)
                yield n, d["end"], d["type"], d["section"], d["content"] if unchanged else ""
            if f["kind"] == "doc.link":
                key = d.get("target"), d["raw"]
                replace = original and d["status"] == "missing-file" and key in mapped
                yield n, d["role"], d["syntax"], mapped[key] if replace else key, (
                    "resolved" if replace else d["status"])

    if list(structure(before, True)) != list(structure(after, False)):
        raise ValueError("repair changed another link or structure, or the new file or anchor is unavailable")


def verify(before, after, changes):
    """Check the parsed post-image as well as the byte splices. Reject emergent syntax changes."""
    if changes and changes[0]["action"] == "repair":
        _verify_repair(before, after, changes)
        return

    def invariant(facts):
        protected, links, navigation = [], [], Counter()
        for f in facts:
            d = f["detail"]
            if f["kind"] == "doc.unit" and d["type"] in _PRESERVE | {"heading"}:
                protected.append((d["type"], d["content"], d["section"]))
            if f["kind"] == "doc.link":
                dest = tuple(d.get(k) for k in ("raw", "role", "syntax", "target", "fragment", "status"))
                if d["role"] == "navigation" and d["status"] == "resolved":
                    navigation[dest] += 1
                else:
                    links.append(dest)
        return protected, links, navigation

    old, refs, navigation = invariant(before)
    new, current, result = invariant(after)
    if changes and changes[0]["action"] == "reorder":
        def contents(facts):
            return Counter((f["detail"]["content"], f["detail"]["section"])
                           for f in facts if f["kind"] == "doc.unit")
        if (contents(before) != contents(after) or Counter(refs) != Counter(current)
                or navigation != result or Counter(old) != Counter(new)):
            raise ValueError("reordering changed a unit, its heading or a destination")
        return
    expected = sum((c["after"].count("](") if c["action"] == "outline" else int(c["action"] == "link"))
                   for c in changes)
    if old != new or refs != current or navigation - result or sum((result - navigation).values()) != expected:
        raise ValueError("plan changes protected content, an existing destination or dependency; keep the original")
