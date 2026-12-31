"""Match public JSDoc contracts and option requirements to manual sections."""
import re


_NOTE = re.compile(r"\s*(?:\*\s*)?(?:Note|Warning|Caution|Important|注意|警告|重要)\s*[:：]\s*(.+)", re.I)
_ALERT = re.compile(r"\[!(?:NOTE|WARNING|CAUTION|IMPORTANT)\]", re.I)
_PROPERTY = re.compile(r"\s*(?:(?:public|readonly|static)\s+){0,3}([a-zA-Z]\w{1,63})\??\s*:")
_TAG = re.compile(r"\s*(?:\*\s*)?@returns?\s+(.{1,480})")
_DECL = re.compile(r"\s*(?:(?:public|static|export|default|async|function)\s+){0,5}"
                   r"([a-zA-Z]\w{1,63})\s*(?:<[^;{}()]{1,180}>)?\s*\(")
_TITLE = re.compile(r"\.?([a-zA-Z]\w{1,63})(?:\([^()]{0,180}\))?")
_PREFIX = re.compile(r"^(?:returns?\s+|返回\s*)", re.I)


_REQUIRES = re.compile(r"\b(?:requires?|must|needs?)\b|必须|需要", re.I)
_NEGATIVE = re.compile(r"\b(?:not|no|never|without|doesn['’]t)\b|无需|不必|不需要", re.I)
_CODE = re.compile(r"`([a-zA-Z]\w{1,63})`")
_CALLED = re.compile(r"`([a-zA-Z]\w{1,63})\(\)`")
_ACCESS = re.compile(r"`([a-zA-Z]\w{1,63})(?:\.\w{1,64}){1,3}`")


_OPTIONS = re.compile(r"`[a-zA-Z]\w{1,63}`(?:\s*(?:,|、|和|或|\band\b|\bor\b)\s*"
                      r"(?:(?:and|or)\s+)?`[a-zA-Z]\w{1,63}`){0,7}\s*(?:\boptions?\b|选项)")
_ORDER = {"return_contract": 0, "property_note": 1, "option_requirement": 2, "function_options": 3}


def _record(rows, path, line, key, text, kind, limits):
    if len(rows) == 24:
        # A large option edit must not displace a return annotation.
        last = max(range(len(rows)), key=lambda i: _ORDER[rows[i][-1]])
        displaced = rows[last][-1]
        if _ORDER[displaced] <= _ORDER[kind]:
            limits.add(kind + "_budget")
            return
        limits.add(displaced + "_budget")
        rows.pop(last)
    rows.append((path, line, key, text, kind))


def requirement(rows, path, line, text, limits):
    """A changed option comment explicitly names both a caller and another option's members."""
    if (not path.endswith((".ts", ".tsx")) or path.endswith((".test-d.ts", ".spec-d.ts"))
            or len(text) > 1024 or text.count("`") < 6 or not _REQUIRES.search(text) or _NEGATIVE.search(text)
            or any(tag in text for tag in ("@example", "```", "~~~", "*/", "/*"))):
        return
    callers = frozenset(_CALLED.findall(text))
    owners = set(_CODE.findall(text)) & set(_ACCESS.findall(text))
    if callers and len(owners) == 1:
        _record(rows, path, line, (owners.pop(), callers), text, "option_requirement", limits)


def function_options(rows, path, line, text, limits):
    if (not path.endswith((".ts", ".tsx", ".js", ".mjs")) or path.endswith((".test-d.ts", ".spec-d.ts"))
            or len(text) > 1024 or "`" not in text or ("option" not in text and "选项" not in text)
            or text.lstrip(" *\t").startswith(("@", "/", "#", "throw ", "const ", "let ", "var ", "return "))
            or any(t in text for t in ("```", "~~~", "*/"))):
        return
    keys = frozenset(k for match in _OPTIONS.finditer(text) for k in _CODE.findall(match[0]))
    if keys:
        _record(rows, path, line, keys, text, "function_options", limits)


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
    _record(rows, path, line, key, after, kind, limits)


def _member(lines, line, after, kind):
    if not 0 < line < len(lines) or lines[line - 1] != after or "@private" in after or "@internal" in after:
        return
    for prior in reversed(lines[max(0, line - 33):line - 1]):
        if "*/" in prior or "@private" in prior or "@internal" in prior:
            return
        if kind != "return_contract" and any(t in prior for t in ("@example", "```", "~~~")):
            return
        if prior.strip().startswith("/**"):
            break
    else:
        return
    for i in range(line, min(line + 48, len(lines) - 1)):
        if lines[i].strip() == "*/":
            if kind == "function_options":
                match = re.match(r"\s*export\s+(?:default\s+)?(?:async\s+)?function\s+([a-zA-Z]\w{1,63})\s*[(<]",
                                 lines[i + 1][:512])
                return match[1] if match else None
            pattern = _DECL if kind == "return_contract" else _PROPERTY
            match = pattern.match(lines[i + 1][:512])
            if match and match[1] not in {"if", "for", "while", "switch", "catch", "constructor"}:
                return match[1]
            return
        if any(s in lines[i] for s in ("/*", "*/", "@private", "@internal")):
            return


def _prefix(page):
    prefix = "" if page.startswith(("docs/", "doc/")) else page.rpartition("/")[0]
    return prefix.split("/docs/")[0].removesuffix("/docs")


def bind(rows, facts, read, public, limits, requirements, reviews):
    if not rows:
        return {}
    files, declarations, related, functions = {}, {}, {}, {}
    for path, line, key, after, kind in sorted(rows, key=lambda row: _ORDER[row[-1]]):
        if path not in files:
            if len(files) >= 4:
                limits.add(kind + "_budget")
                continue
            files[path] = read(path).decode("utf-8-sig", "replace").splitlines()
        member = _member(files[path], line, after, kind)
        if kind == "function_options":
            if member:
                functions.setdefault(member, []).append((path, line, key))
            elif not files[path]:
                limits.add("function_options_unverified")
        elif not member:
            limits.add(kind + "_unverified")
        elif kind == "option_requirement":
            owner, callers = key
            if owner != member:
                related.setdefault(owner, []).append((path, line, member, callers))
        else:
            declarations.setdefault(member, []).append((path, line, key, kind))
    if functions:
        reviews.extend(_missing_options(functions, facts, public, limits))
    if related:
        _bind_requirements(related, facts, public, requirements, limits)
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
        prefix = _prefix(page)
        candidates = [row for row in declarations[title[1]] if not prefix or row[0].startswith(prefix + "/")]
        if len(candidates) == 1:
            sections[page, d["section"]] = candidates[0]
        elif candidates:
            limits.update(row[3] + "_unverified" for row in candidates)
    return sections


def _missing_options(functions, facts, public, limits):
    """Compare each documented call separately. An example is not a contract."""
    headings = _headings(facts, functions, public, calls=True)
    if not headings:
        return
    keys_by_section = _prose_mentions(facts, headings, set().union(
        *(options for rows in functions.values() for _, _, options in rows)))
    count = 0
    for page, entries in headings.items():
        calls, keys, stack = {}, set(), []
        for line, d in sorted(entries, key=lambda item: item[0]):
            while stack and stack[-1][0] >= d["level"]:
                stack.pop()
            skip = d.get("section_role") or (bool(stack) and stack[-1][1])
            stack.append((d["level"], bool(skip)))
            if skip:
                continue
            title = d["title"].strip("`")
            if title.isidentifier():
                keys.add(title)
            elif (call := _TITLE.fullmatch(title)) and call[1] in functions:
                calls.setdefault(call[1], []).append((line, d["section"]))
        if not calls or not keys:
            continue
        prefix = _prefix(page)
        for member, places in calls.items():
            sources = [(path, at, options & keys) for path, at, options in functions[member]
                       if (not prefix or path.startswith(prefix + "/")) and options & keys]
            if not sources:
                continue
            if len(places) != 1 or len({path for path, _, _ in sources}) > 1:
                limits.add("function_options_unverified")
                continue
            line, section = places[0]
            present = keys_by_section.get((page, section), set())
            for path, at, options in sources:
                missing = sorted(options - present)
                if not missing:
                    continue
                if count >= 8:
                    limits.add("function_options_budget")
                    return
                count += 1
                if len(missing) > 8:
                    limits.add("function_options_budget")
                yield dict(file=page, line=line, action="review_function_options", edited_name=member,
                           target=path, target_line=at, missing_keys=missing[:8])


def _prose_mentions(facts, pages, keys):
    # Only keep matching lines. Long code examples and unrelated paragraphs need no index.
    lines, mentions = {}, {}
    for f in facts:
        if f["kind"] != "doc.mention" or f["file"] not in pages:
            continue
        key = f["detail"]["name"]
        if key not in keys:
            if key.startswith("{") and key.endswith("}"):
                key = key[1:-1].strip()
            match = re.fullmatch(r"([a-zA-Z]\w{1,63})\s*[:=]\s*(?:true|false)", key)
            if not match or match[1] not in keys:
                continue
            key = match[1]
        lines.setdefault((f["file"], f["line"]), set()).add(key)
    if not lines:
        return mentions
    for f in facts:
        if f["kind"] != "doc.unit" or f["file"] not in pages:
            continue
        d = f["detail"]
        if d["type"] in {"paragraph", "warning", "quote", "item", "table"}:
            for line in range(f["line"], d["end"] + 1):
                if names := lines.get((f["file"], line)):
                    mentions.setdefault((f["file"], d["section"]), set()).update(names)
    return mentions


def _headings(facts, wanted, public, *, calls=False):
    pages = set()
    for f in facts:
        if f["kind"] != "doc.unit" or f["detail"]["type"] != "heading":
            continue
        title = f["detail"]["title"].strip("`")
        if calls:
            if "(" not in title or not (match := _TITLE.fullmatch(title)):
                continue
            title = match[1]
        if title in wanted and public(f["file"]):
            pages.add(f["file"])
    headings = {}
    if pages:
        for f in facts:
            if f["file"] in pages and f["kind"] == "doc.unit" and f["detail"]["type"] == "heading":
                headings.setdefault(f["file"], []).append((f["line"], f["detail"]))
    return headings


def _bind_requirements(related, facts, public, requirements, limits):
    headings = _headings(facts, related, public)
    for page, entries in headings.items():
        prefix = _prefix(page)
        stack, groups = [], {}
        for at, d in sorted(entries, key=lambda item: item[0]):
            while stack and stack[-1][0] >= d["level"]:
                stack.pop()
            title = d["title"].strip("`")
            caller = stack[-1][1] if stack else None
            skip = d.get("section_role") or (bool(stack) and stack[-1][2])
            if caller and not skip:
                # Share the set so sibling options after this heading count as well.
                peers = groups.setdefault((stack[-1][3], d["level"]), set())
                if title in related:
                    matches = [row[:3] for row in related[title] if caller in row[3]
                               and (not prefix or row[0].startswith(prefix + "/"))]
                    if len(matches) == 1:
                        requirements[page, d["section"]] = (*matches[0], peers)
                    elif matches:
                        limits.add("option_requirement_unverified")
                if title.isidentifier():
                    peers.add(title)
            call = _TITLE.fullmatch(title) if "(" in title else None
            stack.append((d["level"], call[1] if call else caller, bool(skip), at))


def missing_condition(source, member, peers):
    """Check each requirement independently. Naming the new option in a later sentence is insufficient."""
    for sentence in re.split(r"(?<=[.!?;])\s+|[。！？；]", source):
        modal = _REQUIRES.search(sentence)
        if not modal or _NEGATIVE.search(sentence):
            continue
        conditions = set(_CODE.findall(sentence[:modal.start()]))
        methods = set(_CODE.findall(sentence[modal.end():]))
        if len(conditions & peers) >= 2 and methods and member not in conditions:
            return True
    return False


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
