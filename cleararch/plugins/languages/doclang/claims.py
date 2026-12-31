"""Bounded, literal evidence for comparing single-quantity statements."""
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
