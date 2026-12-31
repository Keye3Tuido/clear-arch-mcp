"""Match public JSDoc return contracts and property notes to their old manual text."""
import re


_NOTE = re.compile(r"\s*(?:\*\s*)?(?:Note|Warning|Caution|Important|注意|警告|重要)\s*[:：]\s*(.+)", re.I)
_ALERT = re.compile(r"\[!(?:NOTE|WARNING|CAUTION|IMPORTANT)\]", re.I)
_PROPERTY = re.compile(r"\s*(?:(?:public|readonly|static)\s+){0,3}([a-zA-Z]\w{1,63})\??\s*:")
_TAG = re.compile(r"\s*(?:\*\s*)?@returns?\s+(.{1,480})")
_DECL = re.compile(r"\s*(?:(?:public|static|export|default|async|function)\s+){0,5}"
                   r"([a-zA-Z]\w{1,63})\s*(?:<[^;{}()]{1,180}>)?\s*\(")
_TITLE = re.compile(r"\.?([a-zA-Z]\w{1,63})(?:\([^()]{0,180}\))?")
_PREFIX = re.compile(r"^(?:returns?\s+|返回\s*)", re.I)


def _key(text):
    return _PREFIX.sub("", " ".join(text.split())).rstrip(".。")


def observe(rows, path, line, before, after, limits):
    if (not path.endswith((".js", ".mjs", ".cjs", ".ts", ".tsx"))
            or path.endswith((".test-d.ts", ".spec-d.ts")) or max(len(before), len(after)) > 1024):
        return
    if "@return" in after:
        kind, tag, normalize = "return_contract", _TAG, _key
    elif ":" in after or "：" in after:
        kind, tag, normalize = "property_note", _NOTE, str.strip
    else:
        return
    old, new = tag.fullmatch(before), tag.fullmatch(after)
    if not old or not new:
        return
    key, updated = normalize(old[1]), normalize(new[1])
    if len(key) < 16 or key == updated or not updated:
        return
    if len(rows) >= 24:
        # A large option edit must not displace a return annotation.
        note = next((i for i, row in enumerate(rows) if row[-1] == "property_note"), None)
        if kind == "property_note" or note is None:
            limits.add(kind + "_budget")
            return
        limits.add("property_note_budget")
        rows.pop(note)
    rows.append((path, line, key, after, kind))


def _member(lines, line, after, kind):
    if not 0 < line < len(lines) or lines[line - 1] != after or "@private" in after or "@internal" in after:
        return
    for prior in reversed(lines[max(0, line - 33):line - 1]):
        if "*/" in prior or "@private" in prior or "@internal" in prior:
            return
        if kind == "property_note" and any(t in prior for t in ("@example", "```", "~~~")):
            return
        if prior.strip().startswith("/**"):
            break
    else:
        return
    for i in range(line, min(line + 48, len(lines) - 1)):
        if lines[i].strip() == "*/":
            pattern = _PROPERTY if kind == "property_note" else _DECL
            match = pattern.match(lines[i + 1][:512])
            if match and match[1] not in {"if", "for", "while", "switch", "catch", "constructor"}:
                return match[1]
            return
        if any(s in lines[i] for s in ("/*", "*/", "@private", "@internal")):
            return


def bind(rows, facts, read, public, limits):
    if not rows:
        return {}
    files, declarations = {}, {}
    # Keep the established return checks first within the shared source budget.
    for path, line, key, after, kind in sorted(rows, key=lambda row: row[-1] != "return_contract"):
        if path not in files:
            if len(files) >= 4:
                limits.add(kind + "_budget")
                continue
            files[path] = read(path).decode("utf-8-sig", "replace").splitlines()
        member = _member(files[path], line, after, kind)
        if member:
            declarations.setdefault(member, []).append((path, line, key, kind))
        else:
            limits.add(kind + "_unverified")
    if not declarations:
        return {}
    sections = {}
    for fact in facts:
        d, page = fact["detail"], fact["file"]
        if fact["kind"] != "doc.unit" or d["type"] != "heading" or d.get("section_role"):
            continue
        title = _TITLE.fullmatch(d["title"].strip("`"))
        if not title or title[1] not in declarations or not public(page):
            continue
        prefix = "" if page.startswith(("docs/", "doc/")) else page.rpartition("/")[0]
        prefix = prefix.split("/docs/")[0].removesuffix("/docs")
        candidates = [row for row in declarations[title[1]] if not prefix or row[0].startswith(prefix + "/")]
        if len(candidates) == 1:
            sections[page, d["section"]] = candidates[0]
        elif candidates:
            limits.update(row[3] + "_unverified" for row in candidates)
    return sections


def note_matches(source, key):
    lines = [line.strip().removeprefix(">").strip() for line in source.splitlines()]
    if lines and _ALERT.fullmatch(lines[0]):
        lines.pop(0)
    text = " ".join(lines)
    if label := _NOTE.fullmatch(text):
        text = label[1]
    return " ".join(text.split()) == " ".join(key.split())


def matches(text, key):
    # The first letter can change case after "Returns". Preserve case in identifiers.
    for sentence in re.split(r"(?<=[.!?])\s+|(?<=[。！？])", text):
        body = _key(sentence)
        if body and body[0].lower() == key[0].lower() and body[1:] == key[1:]:
            return True
    return False
