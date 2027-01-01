"""Match added declaration members to a uniquely owned group of manual entries."""
import re
from pathlib import Path

from .return_contracts import manual_prefix


_KEY = re.compile(r"\s*(?:readonly\s+)?([A-Za-z]\w{1,63})\??\s*:\s*")
_EXPORTED = re.compile(r"\s*export\s+(?:declare\s+)?(?:const|interface|type)\s+([A-Za-z]\w{1,63})"
                       r"(?:<[^{};]{1,256}>)?\s*[:=]?\s*\{\s*")
_TITLE = re.compile(r"`?([A-Za-z]\w{1,63}(?:\.\w+){0,4})(?:\([^()]{0,100}\))?`?:?"
                    r"(?: \([A-Za-z]+(?: \| [A-Za-z]+)*\))?:?")
_TOKEN = re.compile(r"""//[^\n]*|/\*.*?(?:\*/|\Z)|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`""", re.S)


def observe(changes, page, line, row, limits, deletion=False):
    if page.endswith((".test.d.ts", ".spec.d.ts")):
        return
    if deletion and ("/*" in row or "*/" in row):
        if len(changes) < 64:
            changes.append((page, line, "", "-", True))
        else:
            limits.add("member_list_budget")
        return
    if len(row) > 1025 or not (key := _KEY.match(row[1:])) or key.end() == len(row) - 1:
        return
    if len(changes) >= 64:
        limits.add("member_list_budget")
        return
    changes.append((page, line, key[1], row[0], deletion))


def _groups(lines, gaps=(), comments=None):
    """Track direct children only. Unrecognized braces cannot own public members."""
    stack, private = [], False
    source = "\n".join(lines)
    pos, at = 0, 1

    def mask(match):
        nonlocal pos, at
        token = match[0]
        count = token.count("\n")
        # A deletion-only hunk points at the preceding surviving line. If both
        # surrounding lines remain inside a comment, it did not move a member.
        if gaps and token.startswith("/*"):
            at += source.count("\n", pos, match.start())
            comments.update(n for n in gaps if at <= n < at + count)
            pos, at = match.end(), at + count
        private = "@internal" in token or "@private" in token
        return "\n" * count + ("!" if private else " " if token.startswith("/") else "0")

    text = _TOKEN.sub(mask, source)
    for number, raw in enumerate(text.split("\n"), 1):
        row = raw.strip()
        if not row:
            continue
        if row == "!":
            private = True
            continue
        hidden, private = private or row.startswith("!"), False
        owner = None
        if not hidden and (decl := _EXPORTED.fullmatch(row)):
            owner = decl[1]
        elif not hidden and stack and stack[-1] and (key := _KEY.match(row)):
            members = stack[-1][1]
            members[key[1]] = None if key[1] in members else number
            if row[key.end():] == "{":
                owner = key[1]
        for brace in re.findall("[{}]", row):
            if brace == "{":
                stack.append((owner, {}) if owner else None)
            elif stack:
                if group := stack.pop():
                    yield group


def _manuals(facts, owners, public):
    """Index direct subheadings and qualified definitions without reopening manuals."""
    stacks, sections, items, groups = {}, {}, {}, {}
    for f in facts:
        page, d, line = f["file"], f["detail"], f["line"]
        if f["kind"] == "doc.unit" and d["type"] == "heading":
            stack = stacks.setdefault(page, [])
            while stack and stack[-1][0] >= d["level"]:
                stack.pop()
            title = _TITLE.fullmatch(d["title"])
            label = title[1] if title else ""
            skipped = d.get("section_role") or (stack and stack[-1][3]) or not public(page)
            if not skipped:
                if label.rpartition(".")[2] in owners:
                    sections[page, d["section"]] = label, line
                if stack and label and "." not in label:
                    _, parent, at, _ = stack[-1]
                    possible = {parent.rpartition(".")[2]}
                    if parent.casefold() in ("options", "properties", "methods"):
                        possible.update((Path(page).stem, parent.capitalize()))
                    for owner in possible & owners:
                        groups.setdefault((page, at, owner), {})[label] = line
            stack.append((d["level"], label, line, bool(skipped)))
        elif f["kind"] == "doc.unit" and d["type"] == "item":
            if section := sections.get((page, d["section"])):
                items[page, line] = section
        elif f["kind"] == "doc.definition" and (section := items.get((page, line))):
            label, at = section
            prefix, _, member = d["name"].rpartition(".")
            if prefix == label:
                groups.setdefault((page, at, label.rpartition(".")[2]), {})[member] = line
    return groups


_PAIR = re.compile(r"\s*if\s*\((\w+)\.(\w+)\s*(\|\||&&)\s*\1\.(\w+)\)\s*\{\s*")
_INNER = re.compile(r"\s*if\s*\((\w+)\.(\w+)(?:\s*&&\s*[^{};|]+)?\)\s*\{\s*")


def _branch(path, owner, new, peers, code, lines, read, files, limits):
    """Keep a local enclosing condition as evidence, without inferring the outcome."""
    paths = [p for p in code if Path(p).parent == Path(path).parent
             and Path(p).stem == owner and p.endswith((".js", ".mjs", ".cjs", ".ts"))]
    if len(paths) != 1 or len(new) != 1:
        return
    source, = paths
    if source not in files:
        if len(files) >= 4:
            limits.add("member_list_budget")
            return
        files[source] = read(source).decode("utf-8-sig", "replace").splitlines()
    if not files[source]:
        limits.add("member_list_unverified")
        return
    masked = _TOKEN.sub(lambda m: "0" + "\n" * m[0].count("\n"), "\n".join(files[source]))
    rows = masked.split("\n")
    found = None
    for i, row in enumerate(rows):
        if (source, i + 1) not in lines or len(row) > 512:
            continue
        inner = _INNER.fullmatch(row)
        if not inner or inner[2] not in new:
            continue
        for j in range(i - 1, max(-1, i - 6), -1):
            if len(rows[j]) > 512:
                break
            if pair := _PAIR.fullmatch(rows[j]):
                receiver, left, op, right = pair.groups()
                if receiver == inner[1] and left != right and {left, right} <= peers:
                    if found:
                        return
                    found = dict(condition_file=source, condition_line=j + 1, member_line=i + 1,
                                 condition_keys=[left, right], operator=op)
                break
            if rows[j].strip() and not re.fullmatch(r"\s*const \w+ = \w+\([\w., ]*\);?\s*", rows[j]):
                break
    return found


def _mentions(facts, page, start):
    end, item = 0, False
    for f in facts:
        if f["file"] != page or f["line"] < start:
            continue
        d = f["detail"]
        if f["kind"] == "doc.unit":
            if f["line"] == start:
                item = d["type"] == "item"
            elif item or d["type"] == "heading":
                break
            end = d["end"] if d["type"] in ("paragraph", "item") else 0
        elif f["kind"] == "doc.mention" and f["line"] <= end:
            yield d["name"]


def reviews(changes, facts, read, files, public, limits, code, lines):
    if not changes or "member_list_budget" in limits:
        return
    added = {(page, line, key) for page, line, key, sign, _ in changes if sign == "+"}
    removed = [(page, line, key, deletion) for page, line, key, sign, deletion in changes if sign == "-"]
    uncertain = {(p, line) for p, line, key, _ in removed if not key}
    sources, parsed, comments = [], {}, {}
    for path in sorted({page for page, _, _ in added}):
        if path not in files:
            if len(files) >= 4:
                limits.add("member_list_budget")
                return
            files[path] = read(path).decode("utf-8-sig", "replace").splitlines()
        if not files[path]:
            limits.add("member_list_unverified")
            return
        gaps = {line for p, line, _, deletion in removed if p == path and deletion}
        comments[path] = set()
        parsed[path] = list(_groups(files[path], gaps, comments[path]))
    moved = {key for p, line, key, deletion in removed
             if not deletion or (p, line) in uncertain or line not in comments.get(p, ())}
    for path, groups in parsed.items():
        for owner, entries in groups:
            new = {key: n for key, n in entries.items() if (path, n, key) in added and key not in moved}
            peers = {key for key, n in entries.items() if n and key not in new and key not in moved}
            if new and len(peers) >= 2:
                sources.append((path, owner, new, peers))
    if not sources:
        return
    groups = _manuals(facts, {s[1] for s in sources}, public)
    targets = {}
    for path, owner, new, peers in sources:
        matches = [(page, at, keys) for (page, at, name), keys in groups.items() if name == owner
                   and (not manual_prefix(page) or path.startswith(manual_prefix(page) + "/"))
                   and len(peers.intersection(keys)) >= 2]
        if len(matches) != 1:
            continue
        page, at, keys = matches[0]
        targets.setdefault((page, at), []).append((path, owner, new, peers, keys))
    for (page, at), candidates in targets.items():
        if len(candidates) != 1:
            continue
        path, owner, new, peers, keys = candidates[0]
        missing = sorted(new.keys() - keys.keys(), key=new.get)
        branch = _branch(path, owner, new, peers, code, lines, read, files, limits)
        if missing:
            yield dict(file=page, line=at, action="review_option_list", status="candidate",
                       target=path, target_line=new[missing[0]], edited_name=owner, missing_keys=missing,
                       peer_lines=sorted(keys[k] for k in peers.intersection(keys))[:4], **(branch or {}))
        elif branch:
            key, = new
            absent = sorted(set(branch["condition_keys"]).difference(_mentions(facts, page, keys[key])))
            if absent:
                yield dict(file=page, line=keys[key], action="review_member_condition", status="candidate",
                           target=path, target_line=new[key], edited_name=key, unmentioned_keys=absent, **branch)
