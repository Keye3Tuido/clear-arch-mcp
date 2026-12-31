"""Match changed public JSDoc return contracts to their old manual sentences."""
import re


_TAG = re.compile(r"\s*(?:\*\s*)?@returns?\s+(.{1,480})")
_DECL = re.compile(r"\s*(?:(?:public|static|export|default|async|function)\s+){0,5}"
                   r"([a-zA-Z]\w{1,63})\s*(?:<[^;{}()]{1,180}>)?\s*\(")
_TITLE = re.compile(r"\.?([a-zA-Z]\w{1,63})(?:\([^()]{0,180}\))?")
_PREFIX = re.compile(r"^(?:returns?\s+|返回\s*)", re.I)


def _key(text):
    return _PREFIX.sub("", " ".join(text.split())).rstrip(".。")


def observe(rows, path, line, before, after, limits):
    if (not path.endswith((".js", ".mjs", ".cjs", ".ts", ".tsx"))
            or path.endswith((".test-d.ts", ".spec-d.ts")) or max(len(before), len(after)) > 512):
        return
    old, new = _TAG.fullmatch(before), _TAG.fullmatch(after)
    if not old or not new:
        return
    key = _key(old[1])
    if len(key) < 16 or key == _key(new[1]) or not _key(new[1]):
        return
    if len(rows) >= 24:
        limits.add("return_contract_budget")
        return
    rows.append((path, line, key, after))


def _member(lines, line, after):
    if not 0 < line < len(lines) or lines[line - 1] != after:
        return
    for prior in reversed(lines[max(0, line - 33):line - 1]):
        if "*/" in prior or "@private" in prior or "@internal" in prior:
            return
        if prior.strip().startswith("/**"):
            break
    else:
        return
    for i in range(line, min(line + 16, len(lines) - 1)):
        if lines[i].strip() == "*/":
            match = _DECL.match(lines[i + 1][:512])
            if match and match[1] not in {"if", "for", "while", "switch", "catch", "constructor"}:
                return match[1]
            return
        if any(s in lines[i] for s in ("/*", "*/", "@private", "@internal")):
            return


def bind(rows, facts, read, public, limits):
    if not rows:
        return {}
    files, declarations = {}, {}
    for path, line, key, after in rows:
        if path not in files:
            if len(files) >= 4:
                limits.add("return_contract_budget")
                continue
            files[path] = read(path).decode("utf-8-sig", "replace").splitlines()
        member = _member(files[path], line, after)
        if member:
            declarations.setdefault(member, []).append((path, line, key))
        else:
            limits.add("return_contract_unverified")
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
            limits.add("return_contract_unverified")
    return sections


def matches(text, key):
    # The first letter can change case after "Returns". Preserve case in identifiers.
    for sentence in re.split(r"(?<=[.!?])\s+|(?<=[。！？])", text):
        body = _key(sentence)
        if body and body[0].lower() == key[0].lower() and body[1:] == key[1:]:
            return True
    return False
