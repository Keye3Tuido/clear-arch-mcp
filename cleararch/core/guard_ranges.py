"""Review explicit numeric guards against matching ranges in public prose."""
import re


_IF = re.compile(r"(\s*)if\s*\(([^()]+)\)\s*\{")
_TEST = re.compile(r"([A-Za-z_]\w*)\s*(>=?|<=?|!==)\s*(0|[1-9]\d{0,8})")
_THROW = re.compile(r"throw\s+new\s+([A-Za-z_]\w*)\s*\(\s*([A-Za-z_]\w*)\s*\);?")
_STATUS = re.compile(r"\bstatus[\s_-]*codes?\b|状态码", re.I)
_EXCEPT = re.compile(r"\b(?:except(?:ing)?|excluding|other than|but not)\b|除外|不含|不包括|排除", re.I)


def _interval(expression, subject):
    terms = [part.strip() for part in expression.split("&&")]
    flag = terms.pop(0) if terms[0].isidentifier() else None
    bounds, excluded = {}, set()
    for part in terms:
        test = _TEST.fullmatch(part)
        if not test or test[1] != subject:
            return
        op, value = test[2], int(test[3])
        if op == "!==":
            excluded.add(value)
        elif op[0] in bounds:
            return
        else:
            bounds[op[0]] = value, op.endswith("=")
    if len(bounds) != 2 or not excluded:
        return
    low, left = bounds[">"]
    high, right = bounds["<"]
    if low >= high or any(n < low + (not left) or n > high - (not right) for n in excluded):
        return
    label = ("[" if left else "(") + f"{low}, {high}" + ("]" if right else ")")
    if (subject in ("statusCode", "status_code") and left and not right and low % 100 == 0
            and 100 <= low <= 500 and high == low + 100):
        label = f"{low // 100}xx"
    return dict(interval=label, excluded=sorted(excluded), prerequisite=flag)


def extract(rows):
    """Only accept a complete, adjacent throw block passing the tested variable."""
    if not rows[0][0].endswith((".js", ".mjs", ".cjs", ".ts")):
        return
    for i, (path, line, raw) in enumerate(rows[:-2]):
        if "!==" not in raw or not (guard := _IF.fullmatch(raw.rstrip())):
            continue
        if any("/*" in s or "*/" in s or "`" in s for _, _, s in rows[:i] if not s.lstrip().startswith("//")):
            continue
        _, at, body = rows[i + 1]
        _, end, close = rows[i + 2]
        if at != line + 1 or end != line + 2 or close.rstrip() != guard[1] + "}":
            continue
        if not body.startswith(guard[1]) or not (effect := _THROW.fullmatch(body.strip())):
            continue
        if scope := _interval(guard[2], effect[2]):
            yield dict(target=path, target_line=line, evidence_line=at, edited_name=effect[2],
                       exception=effect[1], **scope)


def locations(guards, facts, current, limits):
    if not guards:
        return {}
    labels = {g["interval"] for g in guards}
    pages = set()
    remaining = 128
    for f in facts:
        d, page = f["detail"], f["file"]
        if (f["kind"] == "doc.mention" and d["name"].strip("'\"") in labels and current(page)):
            if not remaining:
                limits.add("behavior_budget")
                return {}
            remaining -= 1
            pages.add(page)
    result, ignored = {}, set()
    remaining = 512
    for f in facts:
        d, page = f["detail"], f["file"]
        if page not in pages or f["kind"] != "doc.unit":
            continue
        if d.get("section_role"):
            ignored.add((page, d["section"]))
        if d["type"] not in ("paragraph", "warning", "quote") or (page, d["section"]) in ignored:
            continue
        if not remaining:
            limits.add("behavior_budget")
            return {}
        remaining -= 1
        result.setdefault(page, []).append((f["line"], d["end"], d["section"]))
    return result


def evidence(page, lines, spans, guards, limits):
    passages = []
    for start, end, section in spans:
        if end - start > 16:
            limits.add("behavior_budget")
            continue
        text = "\n".join(lines[start - 1:end])
        if len(text) > 2048:
            limits.add("behavior_budget")
            continue
        passages.append((start, section, text))
    for g in guards:
        label = g["interval"]
        hits, covered = {}, set()
        for start, section, text in passages:
            if not any("`" + q + label + q + "`" in text for q in ("", "'", '"')):
                continue
            if not (_STATUS.search(text) if label.endswith("xx") else "`" + g["edited_name"] + "`" in text):
                continue
            hits.setdefault(section, start)
            if (_EXCEPT.search(text) and "`" + g["exception"] + "`" in text
                    and all(f"`{n}`" in text for n in g["excluded"])):
                covered.add(section)
        if len(hits) == 1 and not covered:
            yield page, next(iter(hits.values())), g, "guard_range"
