"""Review documented inputs when a diff changes how their values are accepted."""
import re


_FILE = r"""(?P<quote>['"])(?P<name>[.a-zA-Z0-9_-]{4,72})(?P=quote)"""
_JOIN = re.compile(r"([\w.]+)\.joinpath\(" + _FILE + r"\)")
_CHILD = re.compile(r"([\w.]+)\s*/\s*" + _FILE)
_ASSERT = re.compile(r"\s*assert\s+\w+\._?([a-z]\w{2,60})\s+(?:is\b|==|!=)")
_READ = re.compile(r"""(.+?)\.read_(text|bytes)\((?:['"][\w-]+['"])?\)(?:\.strip\(\))?""")
_ENV = re.compile(r"""os\.(?:getenv|environ\.get)\((['"])([A-Z][A-Z_0-9]{3,70})\1\)""")
_ASSIGN = re.compile(r"(\s*)(?:(\w+)\s*=\s*|return\s+)(.+)")
_USE = re.compile(r"\b(?:read|reads|use[ds]?|using|reuse[ds]?|ignore[ds]?|accept(?:s|ed)?|load(?:s|ed)?|"
                  r"select(?:s|ed)?|require[ds]?|default|fallback|override[ds]?|if|unless|when)\b|"
                  r"读取|使用|采用|忽略|生效|默认|回退|覆盖|如果|仅当", re.I)
_NEGATED_WRITE = re.compile(r"\b(?:not|never)\s+(?:write|save|create)\b|不(?:会)?(?:写入|保存|创建)", re.I)


def _file(expr):
    if expr.startswith("(") and expr.endswith(")"):
        expr = expr[1:-1]
    match = _JOIN.fullmatch(expr) or _CHILD.fullmatch(expr)
    if match and "." in match["name"] and ".." not in match["name"]:
        return match[1], match["name"]


def _reads(lines):
    for i, raw in enumerate(lines):
        statement = _ASSIGN.fullmatch(raw.rstrip())
        if not statement:
            continue
        indent, name, expression = statement.groups()
        if env := _ENV.fullmatch(expression):
            key = ("environment", "os", env[2])
        elif read := _READ.fullmatch(expression):
            path = _file(read[1])
            if not path and read[1].isidentifier():
                # Follow only an adjacent local path, optionally guarded by an early return.
                for distance in (1, 3):
                    if i < distance:
                        continue
                    binding = _ASSIGN.fullmatch(lines[i - distance].rstrip())
                    if not binding or (binding[1], binding[2]) != (indent, read[1]):
                        continue
                    if distance == 3 and not (lines[i - 2].startswith(indent + "if " + read[1] + ".")
                                              and lines[i - 1].lstrip().startswith("return ")):
                        continue
                    path = _file(binding[3])
                    break
            if not path:
                continue
            key = ("file", *path)
        else:
            continue
        if not name:
            yield key, i, "return", i
        elif i + 1 < len(lines) and lines[i + 1].startswith(indent + "if "):
            test = lines[i + 1].strip()
            if (test.endswith(":") and not any(c in test for c in "'\"#")
                    and re.search(rf"(?<![\w.]){re.escape(name)}\b", test)):
                yield key, i, re.sub(rf"\b{re.escape(name)}\b", "$", test), i + 1


def compare(before, rows):
    if not before or not rows or not rows[0][0].endswith(".py"):
        return
    path, first, _ = rows[0]
    if not any(".read_" in s or "os.getenv(" in s or "os.environ.get(" in s for s in before):
        return
    if any(n != first + i for i, (_, n, _) in enumerate(rows)):
        return
    after = [s for _, _, s in rows]
    if any('"""' in line or "'''" in line for line in before + after):
        return
    old = list(_reads(before))
    new = list(_reads(after))
    for key, at, check, end in new:
        previous = [s for k, _, s, _ in old if k == key]
        if len(previous) != 1 or previous[0] == check or sum(k == key for k, *_ in new) != 1:
            continue
        change = "added" if previous[0] == "return" else "removed" if check == "return" else "changed"
        yield key[2], dict(target=path, target_line=first + at, evidence_line=first + end,
                           edited_name=key[2], input_kind=key[0], condition_change=change)


def asserted_fields(rows, limits):
    fields = {}
    for path, line, text in rows:
        if len(text) <= 512 and (match := _ASSERT.match(text)) and "_" in match[1]:
            if len(fields) >= 32:
                limits.add("behavior_budget")
                return {}
            fields.setdefault(match[1].upper(), (path, line))
    return fields


def locations(facts, inputs, current, limits, assertions):
    if not inputs:
        return {}
    result, ignored, overrides = {}, set(), {}
    active = None
    remaining = 96
    for f in facts:
        page, at, d = f["file"], f["line"], f["detail"]
        if f["kind"] == "doc.unit":
            active = None
            if d.get("section_role"):
                ignored.add((page, d["section"]))
            if (d["type"] in ("paragraph", "warning", "item", "quote") and d.get("prose_spans")
                    and (page, d["section"]) not in ignored):
                active = page, at, d
        elif active and f["kind"] == "doc.mention" and active[0] == page and at <= active[2]["end"]:
            name = d["name"]
            info = inputs.get(name)
            field = None
            if not info and assertions and name.isupper() and "_" in name:
                suffixes = [k for k in assertions if name.endswith("_" + k)]
                if len(suffixes) == 1:
                    field = suffixes[0]
            if not (info or field) or not current(page):
                continue
            if not remaining:
                limits.add("behavior_budget")
                return {}
            remaining -= 1
            if info:
                result.setdefault(page, []).append((at, active[1], active[2], info))
            else:
                overrides.setdefault(page, []).append((at, active[1], active[2], field, assertions[field]))
    for page, spans in result.items():
        # A test field cannot introduce a page. It can point to an override on an already matched page.
        for name in sorted({item[3]["edited_name"] for item in spans}):
            tokens = set(re.findall(r"[A-Z0-9]{4,}", name.upper()))
            matches = [(at, start, unit, source) for at, start, unit, field, source in overrides.get(page, ())
                       if tokens.intersection(field.split("_")) and _same_package(page, source[0], inputs[name]["target"])]
            if len(matches) == 1:
                at, start, unit, (test, line) = matches[0]
                spans.append((at, start, unit, dict(inputs[name], test_file=test, test_line=line)))
    return result


def _same_package(*paths):
    roots = {tuple(p.split("/")[:2]) for p in paths if p.startswith(("packages/", "apps/", "libs/"))}
    return len(roots) <= 1


def evidence(page, lines, locations, prose, edited, limits):
    found, touched = {}, set()
    for line, start, unit, info in locations:
        name = info["edited_name"]
        if not _same_package(page, info["target"]):
            continue
        if unit["end"] - start > 12:
            limits.add("behavior_budget")
            continue
        text = "\n".join(lines[start - 1:unit["end"]])
        if len(text) > 2048:
            limits.add("behavior_budget")
            continue
        body = prose(text, unit["prose_spans"], captions=False)
        if not _USE.search(body) or _NEGATED_WRITE.search(body):
            continue
        if "test_line" in info:
            if name not in found or not re.search(r"\b(if|when|unless)\b|如果|当|除非", body, re.I):
                continue
            primary, _ = found[name]
            found[name] = line, dict(info, related_lines=[primary])
        if any((page, n) in edited for n in range(start, unit["end"] + 1)):
            touched.add((name, line))
        found.setdefault(name, (line, info))
    for name, (at, info) in found.items():
        if (name, at) not in touched:
            yield page, at, info, "input_condition"
