"""Point to neighboring tests of different operations under a documented option."""
import re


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
