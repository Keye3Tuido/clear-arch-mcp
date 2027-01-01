"""Review explicit compatibility changes against current migration guides."""
import re


_ID = r"[a-zA-Z_][a-zA-Z0-9_]{1,79}"
_ALIAS = re.compile(rf"this\.({_ID})\s*=\s*this\.({_ID});?")
_EXPORT = re.compile(rf"export\s*\{{\s*({_ID})\s+as\s+({_ID})\s*\}};?")
_LABEL = re.compile(r"deprecated(?: old name)?\.?", re.I)
_TAG = re.compile(r"/\*\*\s*@deprecated(?:\s+since\s+(v?\d{1,4}(?:\.\d{1,4}){0,2}))?\s*\*/")
_METHOD = re.compile(rf"\s*(?:public\s+)?({_ID})\s*(?:<[^<>]{{1,120}}>)?\s*\(")
_NOTICE = re.compile(r"\s*(?:\*\s+)?(?:@deprecated(?=\s|$)|__deprecated__:|\*\*deprecated\*\*:)", re.I)
_PAST = {"withdrawn deprecations", "previously deprecated", "已撤销的弃用声明", "已撤回的弃用声明"}
_GUIDE = {"deprecated", "deprecations", "deprecated features", "deprecated api", "弃用", "已弃用", "不再推荐使用的功能"}


def _alias(text):
    if match := _ALIAS.fullmatch(text):
        return match[1], match[2]
    if match := _EXPORT.fullmatch(text):
        return match[2], match[1]


def observe(rows, path, line, added, removed, limits):
    """A marker removed from an unchanged alias warrants review, not a reinstatement claim."""
    if (not path.endswith((".js", ".mjs", ".cjs", ".ts", ".tsx")) or len(added) > 512
            or path.endswith((".test-d.ts", ".spec-d.ts"))):
        return
    body, _, comment = added.partition("//")
    before, _, old_comment = removed.partition("//")
    if tag := _TAG.fullmatch(added.strip()):
        if "@deprecated" in removed:
            return
        event = ("tag", tag[1])
    elif _NOTICE.match(added) and not _NOTICE.match(removed):
        event = ("member", added)
    elif _LABEL.fullmatch(comment.strip()):
        event = ("alias", None)
    elif not comment and body.strip() == before.strip() and _LABEL.fullmatch(old_comment.strip()):
        event = ("marker_removed", None)
    else:
        return
    if len(rows) >= 32:
        limits.add("deprecation_budget")
        return
    if event[0] in ("tag", "member"):
        rows.append((path, line, event, None))
    elif (pair := _alias(body.strip())) and pair[0] != pair[1]:
        rows.append((path, line, event, pair))


def review(rows, facts, public, read, hints, limits):
    rows = [row for row in rows if row[2][0] != "member"]
    if not rows:
        return
    guides, past = {}, {}
    for fact in facts:
        if fact["kind"] != "doc.unit" or fact["detail"]["type"] != "heading":
            continue
        name, data = fact["file"], fact["detail"]
        if data["level"] == 1 and data["title"].strip().casefold() in _GUIDE and public(name):
            guides[name] = (fact["line"], [])
        elif data["level"] == 1:
            guides.pop(name, None)
        elif name in guides:
            if data["level"] <= past.get(name, 0):
                past.pop(name)
            if data["title"].strip().casefold() in _PAST or data.get("section_role") == "history":
                past.setdefault(name, data["level"])
            elif name not in past:
                guides[name][1].append((fact["line"], data["title"]))
    files, seen = {}, set()
    for path, line, (kind, since), pair in rows:
        if kind == "tag":
            if path not in files:
                if len(files) >= 4:
                    limits.add("deprecation_budget")
                    continue
                files[path] = read(path).decode("utf-8-sig", "replace").splitlines()
            lines = files[path]
            if (not 0 < line < len(lines) or not (tag := _TAG.fullmatch(lines[line - 1].strip()))
                    or tag[1] != since):
                limits.add("deprecation_unverified")
                continue
            match = _METHOD.match(lines[line])
            if (not match or match[1] in {"if", "for", "switch", "while", "catch"}
                    or not path.endswith((".ts", ".tsx")) and "{" not in lines[line]):
                limits.add("deprecation_unverified")
                continue
            member = match[1]
            if member in hints or len(hints) < 64:
                hints.setdefault(member, set()).add("call")
            else:
                limits.add("deprecation_budget")
        else:
            member = pair[0]
        token = re.compile(r"(?<![\w$])" + re.escape(member) + r"(?![\w$])")
        # In a workspace, prefer guides from the same subtree over unrelated packages.
        for page, (heading, titles) in guides.items():
            if "/" in page and not page.startswith(("docs/", "doc/")):
                prefix = page.split("/docs/")[0] if "/docs/" in page else page.rsplit("/", 1)[0]
                if not path.startswith(prefix + "/"):
                    continue
            existing = next((at for at, title in titles if token.search(title)), None)
            if bool(existing) != (kind == "marker_removed"):
                continue
            key = page, member, kind, since, pair
            if key in seen:
                continue
            if len(seen) >= 32:
                limits.add("deprecation_budget")
                return
            seen.add(key)
            result = dict(file=page, line=existing or heading, action="review_deprecation",
                          target=path, target_line=line, edited_name=member, signal=kind)
            if pair:
                result["alias_of"] = pair[1]
            if since:
                result["since"] = since
            yield result


def linked_reviews(rows, facts, public, read, files, limits, bind):
    """Follow resolved incoming links even after the option page itself has changed."""
    members, ambiguous = {}, set()
    for path, line, (kind, text), _pair in rows:
        if kind != "member":
            continue
        if path not in files:
            if len(files) >= 4:
                limits.add("deprecation_budget")
                continue
            files[path] = read(path).decode("utf-8-sig", "replace").splitlines()
        name = bind(files[path], line, text)
        if not name:
            if not files[path] or line >= len(files[path]):
                limits.add("deprecation_unverified")
            continue
        if name in members:
            ambiguous.add(name)
        members[name] = path, line
    if not members:
        return
    headings = {}
    for f in facts:
        d, page = f["detail"], f["file"]
        if f["kind"] != "doc.unit" or d["type"] != "heading" or d.get("section_role") in ("history", "example"):
            continue
        name = d["title"].strip("`")
        if name not in members or not public(page):
            continue
        path, _ = members[name]
        if page.startswith(("packages/", "libs/", "apps/")) and not path.startswith(
                "/".join(page.split("/")[:2]) + "/"):
            continue
        if name in headings:
            ambiguous.add(name)
        headings[name] = page, f["line"]
    targets = {dest: name for name, dest in headings.items() if name not in ambiguous}
    if not targets:
        return
    seen = set()
    for f in facts:
        d, page = f["detail"], f["file"]
        if f["kind"] != "doc.link" or d.get("status") != "resolved" or not d.get("fragment"):
            continue
        dest = d["target"], d.get("target_line")
        if dest not in targets or page == dest[0] or not public(page):
            continue
        name = targets[dest]
        path, line = members[name]
        for key in (dest, (page, f["line"])):
            if (key, name) in seen:
                continue
            if len(seen) >= 32:
                limits.add("deprecation_budget")
                return
            seen.add((key, name))
            yield dict(file=key[0], line=key[1], action="review_deprecation", edited_name=name,
                       target=path, target_line=line, signal="member" if key == dest else "incoming",
                       definition=dest[0], definition_line=dest[1])
