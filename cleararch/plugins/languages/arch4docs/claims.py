"""Bounded, source-aligned evidence for comparing statements."""
import hashlib
import re


_DIGITS = "零一二三四五六七八九"
_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?|[零一二两三四五六七八九十百千万亿]+")
_WINDOW = re.compile(
    r"每天|每日|每个自然日|每自然日|一天|每周|每月|每年|每小时|"
    r"(?:每隔?|滚动|过去|最近)\s*(?:24|二十四)\s*小时(?:内)?|"
    r"\b(?:daily|weekly|monthly|yearly|hourly|per (?:day|week|month|year|hour)|"
    r"(?:every|rolling|last) 24 hours?)\b", re.I)
_MEASURE = re.compile(
    r"\s*(次|个|份|件|名|人|页|条|项|台|本|张|笔|米|千克|公斤|毫升|毫秒|秒|分钟|小时|天|周|月|年|字节|%|％|"
    r"[a-zA-Z]{1,24}\b)")
_LIMIT = re.compile(
    r"最多|至少|不超过|不得超过|不低于|上限|下限|限额|限制|限时|配额|逾期|保留|期限|有效期|"
    r"\b(?:up to|at most|at least|no more than|within|maximum|minimum|limit|retain|expires?)\b", re.I)
_CADENCE = {
    **dict.fromkeys(("daily", "per day", "一天", "每日", "每天", "每个自然日", "每自然日"), "day"),
    **dict.fromkeys(("weekly", "per week", "每周"), "week"),
    **dict.fromkeys(("monthly", "per month", "每月"), "month"),
    **dict.fromkeys(("yearly", "per year", "每年"), "year"),
    **dict.fromkeys(("hourly", "per hour", "每小时"), "hour"),
}


def _number(token):
    if token.isascii():
        if len(token) > 16:
            return None
        whole, _, fraction = token.partition(".")
        return (str(int(whole)) + "." + fraction.rstrip("0")).rstrip(".")
    if token == "两":
        return "2"
    if len(token) == 1 and token in _DIGITS:
        return str(_DIGITS.index(token))
    if re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", token):
        tens, _, ones = token.partition("十")
        return str(10 * (_DIGITS.index(tens) if tens else 1) + (_DIGITS.index(ones) if ones else 0))
    return None


def quantity(text):
    """Leave qualifiers and negations in the template. Never infer an actor or a deadline."""
    if not 5 <= len(text) <= 384 or re.search(r"[`<>\[\]{}|:=：#\n]", text):
        return None
    window = _WINDOW.search(text)
    if not window and not _LIMIT.search(text):
        return None
    if window and _WINDOW.search(text, window.end()):
        return None
    matches = [m for m in _NUMBER.finditer(text)
               if not window or not window.start() <= m.start() < window.end()]
    if len(matches) != 1:
        return None
    match, = matches
    measure = _MEASURE.match(text, match.end())
    value = _number(match[0])
    if not measure or value is None or text[:match.start()].endswith((".", "-", "+", "/", "第")):
        return None
    # Keep all other characters, including the unit and exact time wording, in the comparison key.
    template = text[:match.start()] + "\x00" + text[match.end():]
    evidence = {"template": hashlib.sha256(template.encode()).hexdigest()[:24],
                "value": value, "literal": match[0], "measure": measure[1]}
    if window:
        evidence["window"] = window[0]
        evidence["cadence"] = _CADENCE.get(window[0].casefold(), "day")
    return evidence


# A match describes one local assertion, never the authority of its containing
# section. Capture every qualifier as a span. Unsupported syntax stays in the unit.
_WORDS = "zero one two three four five six seven eight nine ten eleven twelve".split()
_EN_NUMBER = r"(?:[0-9]{1,12}(?:\.[0-9]{1,3})?|" + "|".join(_WORDS) + ")"
_ZH_NUMBER = r"(?:[0-9]{1,12}(?:\.[0-9]{1,3})?|[零一二两三四五六七八九十]{1,3})"
_ZH_PERIOD = r"每天|每日|每个自然日|每自然日|每周|每月|每年|每小时|(?:每隔?|滚动|过去|最近)\s*(?:24|二十四)\s*小时(?:内)?"
_TRIGGER = r"若(?!干)|如果|当(?!前|然|地|天|年|事)"
_ZH_RULE = re.compile(
    r"(?:(?P<trigger>" + _TRIGGER + r")(?P<condition>[^，,。；]{1,48})[，,]\s*)?"
    r"(?P<actor>[\u4e00-\u9fffA-Za-z]{1,32}?)?(?P<period>" + _ZH_PERIOD + r")"
    r"(?P<bound>最多|至多|至少|最少|不超过|不得超过|不少于|不低于|恰好)"
    r"(?P<modal>可以|可|允许|需|必须)?(?P<action>[\u4e00-\u9fff]{1,10}?)\s*"
    r"(?P<literal>" + _ZH_NUMBER + r")\s*(?P<unit>次|个|份|件|名|人|页|条|项|台|本|张|笔)"
    r"(?P<object>[\u4e00-\u9fffA-Za-z]{1,24})?"
    r"(?:[，,]\s*(?P<exception>[^，,。；]{1,48})除外)?")
_EN_RULE = re.compile(
    r"(?:(?P<trigger>if) (?P<condition>[^,.;]{1,48}), )?"
    r"(?:(?P<actor>[a-z][a-z -]{0,39}?) )?(?P<modal>may|must|can) (?P<action>[a-z]{2,24}) "
    r"(?P<bound>up to|at most|at least|no more than|no less than|exactly) "
    r"(?P<literal>" + _EN_NUMBER + r") (?P<object>[a-z][a-z -]{0,35}?) "
    r"(?P<period>daily|weekly|monthly|yearly|hourly|per (?:calendar )?(?:day|week|month|year|hour)|"
    r"every 24 hours|per rolling 24 hours)(?:, except (?P<exception>[^,.;]{1,48}))?", re.I)
_EN_VALUE = r"(?P<literal>" + _EN_NUMBER + r") (?P<unit>milliseconds?|seconds?|minutes?|hours?|days?|bytes?)"
_DEFAULT = re.compile(
    r"(?:the )?(?P<cue>default) (?P<object>[a-z][a-z -]{0,64}?) (?P<bound>is) " + _EN_VALUE, re.I)
_ZH_DEFAULT = re.compile(
    r"(?P<object>[\u4e00-\u9fffA-Za-z]{1,32}?)(?P<bound>默认值为|默认为)\s*"
    r"(?P<literal>" + _ZH_NUMBER + r")\s*(?P<unit>秒|毫秒|分钟|小时|天|字节|次|份)")
_EXAMPLE = re.compile(r"(?:例如|比如|假设|示例)[，,:：]?\s*|(?:for example,|suppose|example:)\s+", re.I)
EXEMPT_CUE = re.compile(r"不受|\bexempt from\b", re.I)
_ZH_EXEMPT = re.compile(
    r"(?P<actor>[\u4e00-\u9fffA-Za-z]{1,32}?)(?P<cue>不受)(?P<reference>上述限制|以上限制|该限制)")
_EN_EXEMPT = re.compile(
    r"(?P<actor>[a-z][a-z -]{0,39}?) (?P<cue>are exempt from|is exempt from) "
    r"(?P<reference>the above limits?|this limit|these limits)", re.I)
_ZH_METRIC = re.compile(
    r"(?P<object>[\u4e00-\u9fffA-Za-z]{1,32}?)(?P<cue>当前为|当前支持|不得超过|必须至少|保证至少支持|保证至少|承诺至少|为)"
    r"\s*(?P<literal>" + _ZH_NUMBER + r")\s*(?P<unit>秒|毫秒|分钟|小时|天|字节|次|份)")
_EN_METRIC = re.compile(
    r"(?:the )?(?P<object>[a-z][a-z -]{0,64}?) "
    r"(?P<cue>is currently|must not exceed|must be at least|is guaranteed to be at least|is) "
    + _EN_VALUE, re.I)
_METRICS = {
    **dict.fromkeys(("当前为", "当前支持", "is currently"), ("fact", "eq")),
    **dict.fromkeys(("不得超过", "must not exceed"), ("constraint", "le")),
    **dict.fromkeys(("必须至少", "must be at least"), ("constraint", "ge")),
    **dict.fromkeys(("保证至少", "保证至少支持", "承诺至少", "is guaranteed to be at least"), ("commitment", "ge")),
}
_OPS = {
    **dict.fromkeys(("最多", "至多", "不超过", "不得超过", "up to", "at most", "no more than"), "le"),
    **dict.fromkeys(("至少", "最少", "不少于", "不低于", "at least", "no less than"), "ge"),
    "恰好": "eq", "exactly": "eq",
}
_UNSAFE = re.compile(
    r"不|未|无|非|禁止|仅|除外|如果|并且|或|且|可能|据说|大约|至少|最多|至多|至[零一二两三四五六七八九十]|"
    r"\b(?:not|never|only|unless|except|if|or|and|without|maybe|no|may|must|can)\b", re.I)
_BREAK = re.compile(r"[。！？!?；;]|\.(?=\s|$)|\Z")
_GUARD = re.compile(
    r"(?P<trigger>" + _TRIGGER + r"|只要|只有|除非|(?:only if|if|when|unless)\b)\s*"
    r"(?P<condition>[^，,]{2,150}(?:,\s+(?:for example|such as)\s+[^，,]{2,90})?)"
    r"[，,]\s*(?P<consequence>.{2,220}?)"
    r"(?:[，,]\s*(?P<otherwise>(?:否则|otherwise\b).{1,100}))?", re.I | re.S)
# Without punctuation require a separate subject and a finite predicate.
_IMPLICIT = re.compile(
    r"(?P<trigger>if)\s+(?P<condition>[^，,]{2,150}?)\s+"
    r"(?P<consequence>(?:then\s+)?(?:you'll|[\w-]+\s+"
    r"(?:should|must|will|need to|probably don't))\s+.{2,220})", re.I | re.S)
_MODAL = re.compile(
    r"(?P<actor>[\w -]{1,72}?)\s*(?P<modal>必须|不得|禁止|不允许|不能|不应|应当|可以|只能|"
    r"\b(?:must not|should not|may not|cannot|must|should|may|can)\b)\s*"
    r"(?P<predicate>[^，,]{2,180})", re.I)


def _record(kind, identity, match, start, **data):
    topic = repr(("metric" if kind == "default" else kind, *identity)).encode()
    return {"kind": kind, "topic": hashlib.sha256(topic).hexdigest()[:24],
            "span": [start, start + match.end()],
            "fields": {k: [start + match.start(k), start + match.end(k)]
                       for k, v in match.groupdict().items() if v}, **data}


def marked_conditions(body, spans, warning=False):
    """Only expose conditional candidates in formatted prose, never numeric inference."""
    if len(body) > 4096 or ("," not in body and "，" not in body and "if" not in body.lower()):
        return []
    folded = body.lower()
    if not any(word in folded for word in ("如果", "若", "当", "只有", "只要", "除非", "if", "when", "unless")):
        return []
    mask = list(body)
    for a, b, *_ in spans:
        mask[a:b] = "■" * (b - a)
    text = "".join(mask)
    if warning and body.startswith("!!!") and any(
            not re.match(r"    \w", line) or "<" in line for line in body.splitlines()[1:]):
        return []
    if warning and body.lstrip().startswith(">"):
        if not all(re.match(r" {0,3}> ?\w", line) for line in body.splitlines()):
            return []
        for marker in re.finditer(r"(?m)^ {0,3}> ?", body):
            mask[marker.start():marker.end()] = " " * len(marker[0])
        text = "".join(mask)
    prefix = re.match(r"\s*(?:(?:note|tip|warning|caution|注意|警告)\s*[:：]|"
                      r"!!! (?:note|hint|tip|warning|caution)[ \t]*\n)\s*", text, re.I) if warning else None
    cursor = prefix.end() if prefix else 0
    return propositions(text, start=cursor, original=body)


def _qualitative(sentence, start, original=None):
    """Record surface form. A modal can express ability, permission or speculation."""
    if re.search(r"[`<>{}\[\]*|]|\.\.|…|[:：]$", sentence):
        return None
    if m := _IMPLICIT.fullmatch(sentence):
        premise = m["condition"]
        if (re.match(r"(?:you(?:'re| are) using |you want to use )", premise, re.I)
                and re.match(r"(?:you|they)\b", m["consequence"], re.I)
                or re.fullmatch(r"(?:not )?\w+ed", premise, re.I)
                or m["consequence"].lower().startswith("then ")):
            if (re.search(r"\b(?:if|whether|that|which|who|or|and|you'll|should|must|will|need to)\b", premise, re.I)
                    or re.search(r"\s+(?:you'll|(?:you|they) (?:should|must|will|need to))\b",
                                 m["consequence"], re.I)):
                return None
            a, b = m.span("condition")
            condition = premise if original is None else original[start + a:start + b]
            return _record("conditional", (condition,), m, start, boundary="inferred")
    if m := _GUARD.fullmatch(sentence):
        # Keep the original identifiers in the key even when the punctuation is masked.
        a, b = m.span("condition")
        condition = m["condition"] if original is None else original[start + a:start + b]
        return _record("conditional", (condition,), m, start)
    if original is not None:
        return None
    if _LIMIT.search(sentence) or re.match(r"如果|若|只有|除非|只要|当|(?:if|when|unless)\b", sentence, re.I):
        return None
    if m := _MODAL.fullmatch(sentence):
        if (_UNSAFE.search(m["actor"]) or re.search(r"\b(who|which|that)\b", m["actor"], re.I)
                or re.match(r"不|未|非|(?:never|not)\b", m["predicate"], re.I)):
            return None
        return _record("modal", (m["actor"], m["predicate"]), m, start)
    return None


def _period_kind(period):
    if not period:
        return "absent"
    if "自然日" in period or "calendar" in period:
        return "calendar"
    if "滚动" in period or "rolling" in period:
        return "rolling"
    if ("小时" in period and period != "每小时") or "24 hours" in period:
        return "lookback" if period.startswith(("过去", "最近")) else "interval"
    return "unspecified"


_AUDIENCE = re.compile(
    r"(?:(?:企业|个人|普通|免费|付费|注册|高级|匿名|试用|内部|外部)?(?:用户|会员|成员|客户)|管理员|访客|读者|学生|教师|员工)"
    r"|(?:(?:enterprise|free|paid|registered|premium|anonymous|trial|internal|external) )?"
    r"(?:users|members|customers|administrators|admins|guests|readers|students|teachers|employees)", re.I)


_PREMISE = re.compile(
    r"(?:(?:" + _TRIGGER + r"|仅当|只有|只要|除非|假如)[\w -]{2,72}"
    r"|[\u4e00-\u9fffA-Za-z0-9]{3,72}(?:之后|以后|后|之前|(?<![超延计耗定])时)"
    r"|(?:only if|if|when|unless|after|before|provided that) [\w' -]{2,72})", re.I)


def premise(raw, line, title=None):
    """A location is a review hint, not a proof of the condition's logical direction."""
    label = (raw if title is None else title).strip()
    if title is None and not label.endswith((":", "：")):
        return None
    label = label.rstrip(":：").rstrip()
    if _PREMISE.fullmatch(label) and (a := raw.find(label)) >= 0:
        return ["lead" if title is None else "heading", line, a, a + len(label)]
    return None


def attach_lead(parts, body, cursor, lead):
    """Do not carry a lead past examples, gaps or a truncated paragraph."""
    for part in parts:
        a, b = part["span"]
        if part.get("role") == "example" or body[cursor:a].strip(" \t\n.!。！;；"):
            return None
        part["lead"] = lead
        cursor = b
    return None if body[cursor:].strip(" \t\n.!。！;；") else lead


def heading_actor(title, raw, line, parent):
    """Only transparent subheadings inherit. An unknown title may introduce another audience."""
    label = title.strip()
    if re.fullmatch(r"限额|配额|使用限制|限制|权限|limits|quotas|permissions|usage limits", label, re.I):
        return parent
    if _AUDIENCE.fullmatch(label) and (offset := raw.find(label)) >= 0:
        return label, line, offset
    return None


def _clause(sentence, start, example, heading):
    if m := _ZH_EXEMPT.fullmatch(sentence) or _EN_EXEMPT.fullmatch(sentence):
        if (_UNSAFE.search(m["actor"]) or _WINDOW.search(m["actor"])
                or re.match(_TRIGGER + r"|只要|只有|除非|假如|(?:when|whether|supposing)\b", m["actor"], re.I)
                or re.search(r"是否|或许|也许|\b(?:might|possibly|perhaps)\b", m["actor"], re.I)):
            return None
        return _record("exemption", (m["actor"],), m, start, role="constraint")
    match = (_ZH_RULE.fullmatch(sentence) or _EN_RULE.fullmatch(sentence)
             or _DEFAULT.fullmatch(sentence) or _ZH_DEFAULT.fullmatch(sentence)
             or _ZH_METRIC.fullmatch(sentence) or _EN_METRIC.fullmatch(sentence))
    if not match:
        return _qualitative(sentence, start)
    fields = {k: v for k, v in match.groupdict().items() if v}
    cue = fields.get("cue", "").casefold()
    if cue in ("为", "is") and not example:
        return None
    identity = [fields.get(k, "") for k in ("actor", "action", "object")]
    inherited = "period" in fields and not identity[0]
    if inherited:
        if not heading or example:
            return None
        identity[0] = heading[0]
    if (any(_UNSAFE.search(t) or _WINDOW.search(t) for t in identity)
            or _NUMBER.search(fields.get("action", ""))
            or any("\n" in field for field in fields.values())):
        return None
    literal = fields["literal"].lower()
    value = str(_WORDS.index(literal)) if literal in _WORDS else _number(literal)
    if value is None or fields.get("action") in {"可", "可以", "允许", "必须"}:
        return None
    # Equality of an actor/action/object is only a retrieval key. Period,
    # exception, comparator, unit and section must still be compared separately.
    if "bound" not in fields:
        role, operator = _METRICS.get(cue, ("example", "eq"))
        action = "支持" if cue.endswith("支持") else ""
        return _record("metric", (action, fields["object"]), match, start,
                       role=role, operator=operator, value=value, period_kind="absent")
    operator = _OPS.get(fields["bound"].lower(), "default")
    if operator == "default":
        return _record("default", ("", fields["object"]), match, start,
                       operator=operator, value=value, period_kind="absent")
    item = _record("limit", identity, match, start, operator=operator, value=value,
                   period_kind=_period_kind(fields["period"].lower()))
    if inherited:
        label, line, offset = heading
        item["actor_heading"] = [line, offset, offset + len(label)]
    return item


def propositions(body, example_line=None, heading=None, start=0, *, original=None):
    """Keep offsets into the LF-normalized unit, never a second copy of its text."""
    if len(body) > 4096 or not (original is not None or example_line or EXEMPT_CUE.search(body) or re.search(
            r"默认|每|滚动|过去|最近|如果|只要|只有|若|除非|当|必须|不得|禁止|允许|不能|不应|可以|只能|"
            r"当前|保证|承诺|例如|假设|比如|示例|"
            r"\b(?:default|if|when|unless|may|must|should|can|cannot|currently|guaranteed|example|suppose)\b", body, re.I)):
        return []
    result = []
    for stop in _BREAK.finditer(body, start):
        clause = body[start:stop.start()]
        pos = start + len(clause) - len(clause.lstrip())
        start = stop.end()
        if stop[0] in ("?", "？") or not 5 <= len(clause) <= 384:
            if clause.strip() or stop[0] in ("?", "？"):
                heading = None
            continue
        sentence = clause.strip()
        prefix = _EXAMPLE.match(sentence)
        skip = prefix.end() if prefix else 0
        if original is not None:
            item = _qualitative(sentence[skip:], pos + skip, original)
        else:
            item = _clause(sentence[skip:], pos + skip, bool(prefix or example_line), heading)
        # Only a continuous run of limits for the same audience can share a heading.
        if heading:
            actor = item["fields"].get("actor") if item else None
            if (not item or item["kind"] != "limit" or prefix or example_line
                    or (actor and body[slice(*actor)] != heading[0])):
                heading = None
        if item:
            if prefix:
                item["fields"]["example"] = [pos, pos + skip]
                item["span"][0] = pos
            if example_line:
                item["example_line"] = example_line
            if prefix or example_line:
                item["role"] = "example"
            result.append(item)
            if len(result) == 8:
                break
    return result


def track_limits(pending, parts, body, line):
    """Consume each contiguous run once. Keep only source coordinates, never a resolved edge."""
    if not parts:
        pending.clear()
        return
    cursor = 0
    for ordinal, part in enumerate(parts):
        a, b = part["span"]
        if body[cursor:a].strip(" \t\n.!。！;；"):
            pending.clear()
        cursor = b
        if part.get("role") == "example":
            pending.clear()
        elif part["kind"] == "limit" or (part["kind"] == "metric" and part["role"] == "constraint"):
            pending.pop("first", None)
            pending.setdefault("limits", []).append([line, ordinal, line + body.count("\n", 0, a)])
        elif part["kind"] == "exemption":
            # Store a run of L limits and E exemptions in O(L + E) coordinates.
            if "first" in pending:
                part["exemption_group"] = pending["first"]
            else:
                part["candidate_limits"] = pending.pop("limits", [])
                if part["candidate_limits"]:
                    pending["first"] = [line, ordinal]
        else:
            pending.clear()
    if body[cursor:].strip(" \t\n.!。！;；"):
        pending.clear()
