"""Locate test evidence for documented options and competing inputs."""
import re


_FLAG = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]{1,48})(?:=[\w.-]{1,48})?(?![\w=-])")
_PRIORITY = re.compile(r"\b(?:overrides?|precedence|takes? priority|wins? over|trumps?)\b|优先于|覆盖", re.I)
_TITLE = re.compile(r"""^\s*(?:it|test)\(\s*(['"])(.{1,300}?)\1\s*,.*=>\s*\{\s*$""")
_CHECK = re.compile(r"^\s*(?:t\.(?:is|deepEqual)|assert\.(?:strictEqual|equal|deepStrictEqual)|expect)\(")


def input_topics(tests, facts, public):
    """Only request new files with an unambiguous public environment variable as their stem."""
    names = {}
    for path in tests:
        stem = re.sub(r"(?:\.(?:test|spec))?\.\w+$", "", path.split("/")[-1])
        name = stem.upper().replace("-", "_")
        if re.fullmatch(r"[A-Z][A-Z0-9]{1,31}_[A-Z0-9_]{1,32}", name):
            names[name] = None if name in names else path
    if not names:
        return {}
    mentions, excluded = {}, set()
    for f in facts:
        page, line, d = f["file"], f["line"], f["detail"]
        if f["kind"] == "doc.unit" and d["type"] == "heading" and d.get("section_role"):
            excluded.add((page, d["section"]))
        elif f["kind"] == "doc.mention":
            token = d["name"]
            if token.partition("=")[0] in names or _FLAG.fullmatch(token):
                mentions.setdefault((page, line), []).append(token)
    grouped = {}
    for f in facts:
        page, line, d = f["file"], f["line"], f["detail"]
        if f["kind"] != "doc.unit" or d["type"] not in ("paragraph", "item") or d.get("section_role"):
            continue
        key = page, d["section"]
        if key in excluded:
            continue
        for token in mentions.get((page, line), ()):
            grouped.setdefault(key, {}).setdefault(token, line)
    result = {}
    for (page, _), tokens in grouped.items():
        if not public(page):
            continue
        flags = {t: at for t, at in tokens.items() if t.startswith("--")}
        if not flags:
            continue
        for name in {t.partition("=")[0] for t in tokens if not t.startswith("--")}:
            path = names.get(name)
            if not path or len({"/".join(p.split("/")[:2]) for p in (path, page)
                                if p.startswith(("packages/", "apps/", "libs/"))}) > 1:
                continue
            at = min(n for t, n in tokens.items() if t.partition("=")[0] == name)
            result[path] = None if path in result else (name, page, at, flags)
    return {p: item for p, item in result.items() if item}


def unchanged_case(before, after):
    """Compare the title or the complete equality arguments across test runner changes."""
    if max(len(before), len(after)) > 512:
        return False
    old, new = _TITLE.match(before), _TITLE.match(after)
    if old and new:
        return old[2] == new[2]
    left, right = _CHECK.match(before), _CHECK.match(after)
    return (left and right and "expect" not in left[0] + right[0]
            and before[left.end():] == after[right.end():])


def precedence(rows, topics, reviews, unchanged):
    """Require a documented input pair in both a priority title and a following assertion."""
    pending = None
    reported = {}
    last = None
    for path, at, text in rows:
        yield path, at, text
        if last != (path, at - 1):
            pending = None
        last = path, at
        if path not in topics or len(text) > 512:
            pending = None
            continue
        name, page, line, flags = topics[path]
        if m := _TITLE.match(text):
            pending = None
            if path not in reported and _PRIORITY.search(m[2]) and re.search(r"\b" + name + r"\b", m[2]):
                matched = {flag[0]: flag[1] for flag in _FLAG.finditer(m[2]) if flag[0] in flags}
                if matched:
                    pending = path, at, matched
            continue
        if not pending or pending[0] != path or not pending[1] < at <= pending[1] + 8:
            continue
        if not _CHECK.match(text):
            pending = None
            continue
        if not re.search(r"[{,]\s*" + name + r"\s*:", text):
            continue
        for token, flag in pending[2].items():
            if re.search(r"""(['"])""" + re.escape(token) + r"\1", text):
                if (path, pending[1]) in unchanged and (path, at) in unchanged:
                    continue
                if path not in reported:
                    reported[path] = dict(action="review_input_precedence", file=page, line=line,
                                          edited_name=name, flags=[], target=path, target_line=pending[1],
                                          assertion_lines=[], related_lines=[])
                    reviews.append(reported[path])
                row = reported[path]
                if flag not in row["flags"]:
                    row["flags"].append(flag)
                row["assertion_lines"].append(at)
                if flags[token] != line and flags[token] not in row["related_lines"]:
                    row["related_lines"].append(flags[token])
                break


def topics(tests, facts, public):
    paths = {}
    for path in tests:
        stem = re.sub(r"(?:\.(?:test|spec))?\.\w+$", "", path.split("/")[-1])
        if re.fullmatch(r"[A-Za-z]\w{3,48}", stem):
            paths[stem] = path if stem not in paths else None
    if not paths:
        return {}
    headings = {}
    for f in facts:
        d = f["detail"]
        if f["kind"] != "doc.unit" or d["type"] != "heading" or d.get("section_role"):
            continue
        name = d["title"].strip("\x60")
        if paths.get(name) and public(f["file"]):
            headings[name] = (f["file"], f["line"]) if name not in headings else None
    return {paths[name]: (name, *pos) for name, pos in headings.items() if pos
            and len({"/".join(p.split("/")[:2]) for p in (paths[name], pos[0])
                     if p.startswith(("packages/", "apps/", "libs/"))}) <= 1}


_CASE = re.compile(r"""^(\s*)(?:it|test)\((['"])(.{1,256})\2,\s*(?:async )?\(\)\s*=>\s*\{\s*$""")
_METHOD = re.compile(r"^(\w+)\.(\w+)\(.*\);?$")
_ASSERT = re.compile(r"^assert\.(?:deepStrictEqual|strictEqual|deepEqual|equal)\(([^,]+),\s*(.+)\);?$")


def _operation(topic, body):
    # Match setup and observed expression literally. Never infer outcomes from the title.
    if not body or not re.search(r"\b" + re.escape(topic) + r":\s*true\b", body[0]):
        return
    for action, check in zip(body, body[1:]):
        m, a = _METHOD.fullmatch(action), _ASSERT.fullmatch(check)
        if m and a and m[1] != "assert" and re.match(r"const " + re.escape(m[1]) + r"\s*=", body[0]):
            if re.search(r"\b" + re.escape(m[1]) + r"\b", a[1]):
                yield body[0], m[2], a[1], a[2]


def observe(rows, matches, reviews):
    previous = current = None
    last = None
    reported = set()
    for path, line, text in rows:
        yield path, line, text
        if path not in matches or path in reported:
            continue
        if last != (path, line - 1) or len(text) > 512:
            previous = current = None
        last = path, line
        if len(text) > 512:
            continue
        if m := _CASE.fullmatch(text):
            current = line, m[1], m[3], []
            continue
        if not current:
            if text.strip() and not text.lstrip().startswith("//"):
                previous = None
            continue
        start, indent, title, body = current
        if line - start > 32:
            previous = current = None
            continue
        if text.rstrip() not in (indent + "});", indent + "})"):
            if text.strip():
                body.append(text.strip())
            continue
        topic, page, at = matches[path]
        ops = list(_operation(topic, body))
        words = re.findall(r"[a-zA-Z]{4,}", title.lower())
        phrases = set(zip(words, words[1:]))
        if previous and previous[1] & phrases:
            prior, _, earlier = previous
            for setup, method, subject, expected in ops:
                for other, first, observed, value in earlier:
                    if setup == other and subject == observed and method != first and expected != value:
                        reviews.append(dict(action="review_test_operations", file=page, line=at,
                                            edited_name=topic, target=path, target_line=prior,
                                            related_line=start, operations=[first, method]))
                        reported.add(path)
                        break
                if path in reported:
                    break
        previous, current = (start, phrases, ops), None
