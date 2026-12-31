"""Local Markdown syntax only. Keep destinations intact for resolution after graph merge."""
from __future__ import annotations

import html
import re
import unicodedata

# A link is navigation unless the author explicitly uses it as an input.
_REQUIRES = re.compile(
    r"^\s*(?:[-+*]\s+)?(?:requires?|depends on|prerequisites?|uses?|依赖于?|依据|依照|前置条件|前提|引用定义)"
    r"(?:\s*[:：]\s*|\s+)$", re.I)
_WIKI = re.compile(r"(!?)\[\[([^\[\]|\n]+)(?:\|([^\[\]\n]*))?\]\]")
_REFERENCE = re.compile(r"^ {0,3}\[([^\]\n]+)\]:[ \t]*(?:<([^>\n]*)>|(\S+))")
_MEDIA = r"<(?:a|img|source|audio|video|iframe|object|track|embed|link|area|image)\b"
_HTML = re.compile(_MEDIA + r"""(?:[^>"']|"[^"]*"|'[^']*')*>""", re.I)
_ATTR = re.compile(r"""(?:^|\s)(href|src|srcset|poster|data|xlink:href)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)
_SCHEME = r"(?:https?://|mailto:|file://)"
_URL = re.compile(_SCHEME + r"""[^\s<>\[\]`"'，。；！？]+""", re.I)
_START = re.compile(r"`+|!?\[|" + _MEDIA + "|" + _SCHEME, re.I)
_HIDDEN = re.compile(r"`+|<!--|<(pre|code|script|style|textarea|template|svg|math)\b", re.I)
_COMMENT_END = re.compile("-->")
_ENTITY = re.compile(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~])")
_TERM = re.compile(r"`([^`\n]{1,120})`|\*\*([^*\n]{1,120})\*\*")
_KEY = re.compile(
    r"^\s*(?:[-*+]\s+)?(?:`([^`]{1,100})`|\*\*([^*]{1,100})\*\*|"
    r"([^\W\d][\w.\-]{0,63}?))\s*(?:(:=|:|：|=|指的是|定义为|是指|表示|指|means\b|is defined as\b)"
    r"|((?:的)?默认(?:值)?(?:为|是|[:：])?|defaults? to\b|default\s*[:=]))\s*(\S.*)$", re.I)
_VALUE = re.compile(r"^(?:`([^`]{1,100})`|([-+]?\d+(?:\.\d+)?(?:[ \t]*(?:%|[a-zA-Z]+|毫秒|秒|分钟|小时|天|次|字节))?"
                    r"|true|false|null|on|off))(?=$|[\s.,;，。；）)])", re.I)


def label_key(s):
    return " ".join(s.split()).casefold()


def slug(s):
    """Preserve non-Latin letters. Explicit anchors take precedence at lookup."""
    title = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", s)
    title = html.unescape(re.sub(r"<[^>]+>", "", title)).strip().lower()
    return "".join("-" if c.isspace() else c for c in title
                   if c in "_-" or c.isspace() or unicodedata.category(c)[0] in "LMN")


def reference(text):
    match = _REFERENCE.match(text)
    if match and not match[1].startswith("^"):
        group = 2 if match[2] is not None else 3
        return label_key(match[1]), match[group], match.start(group)
    return None


def visible(line, pending=None):
    """Mask HTML comments and raw elements without shifting the offsets of adjacent links."""
    if pending is None and "<" not in line:
        return line, None
    cursor, chunks = 0, []
    while cursor < len(line):
        if not pending:
            m = _HIDDEN.search(line, cursor)
            if not m:
                break
            if m[0].startswith("`"):
                end = line.find(m[0], m.end())
                i = m.end() if end < 0 else end + len(m[0])
                chunks.append(line[cursor:i])
                cursor = i
                continue
            chunks.append(line[cursor:m.start()])
            cursor = m.start()
            pending = re.compile(r"</" + m[1] + r"\s*>", re.I) if m[1] else _COMMENT_END
        end = pending.search(line, cursor)
        # Code is visible text. Keep a non-space separator so "Use <code>x</code> [ref]"
        # cannot become a dependency prefix just because a literal was masked.
        filler = " " if pending is _COMMENT_END else "\ufffc"
        if not end:
            chunks.append(filler * (len(line) - cursor))
            return "".join(chunks), pending
        chunks.append(filler * (end.end() - cursor))
        pending = None
        cursor = end.end()
    return "".join(chunks) + line[cursor:], pending


def _balanced(s, start, opening, closing):
    """Match nested labels and destinations with a finite scan on malformed input."""
    stop = min(len(s), start + 4096)
    if s.find(closing, start + 1, stop) < 0:
        return -1
    depth = 1
    i = start + 1
    while i < stop:
        if s[i] == "\\":
            i += 2
            continue
        if s[i] == closing:
            depth -= 1
            if not depth:
                return i
        elif s[i] == opening:
            depth += 1
        i += 1
    return -1


def _inline(s, start, refs):
    close = _balanced(s, start, "[", "]")
    if close < 0:
        return None
    caption, i = s[start + 1:close], close + 1
    if s[i:i + 1] == "(":
        end = _balanced(s, i, "(", ")")
        if end < 0:
            return None
        arg = s[i + 1:end].strip()
        if arg.startswith("<") and ">" in arg:
            target = arg[1:arg.index(">")]
        else:
            target = re.split(r"\s+(?=[\"'(])", arg, maxsplit=1)[0]
        return end + 1, target, caption, "inline", s.find(target, i + 1, end)
    if s[i:i + 1] == "[":
        end = s.find("]", i + 1, i + 4096)
        if end < 0:
            return None
        key = label_key(s[i + 1:end] or caption)
        return end + 1, refs.get(key), caption if key in refs else key, "reference", start
    key = label_key(caption)
    if key in refs:
        return i, refs[key], key, "reference", start
    return None


def links(s, refs, *, nested=False):
    """Yield (offset, detail). Literal code and escaped punctuation cannot create edges."""
    i, last_dependency = 0, -1
    while (m := _START.search(s, i)):
        start, i = m.span()
        token = m[0]
        if start and s[start - 1] == "\\" and (start < 2 or s[start - 2] != "\\"):
            continue
        if token.startswith("`"):
            end = s.find(token, i)
            if end >= 0:
                i = end + len(token)
            continue
        begin = s.rfind("\n", max(0, start - 129), start) + 1
        prefix = s[begin:start] if start - begin <= 128 else ""
        following = (last_dependency >= 0 and start - last_dependency <= 24 and
                     re.fullmatch(r"[ \t]*(?:,|，|、|和|与|and)[ \t]*", s[last_dependency:start], re.I))
        role = "uses" if following or _REQUIRES.fullmatch(prefix) else "navigation"
        if token.startswith("<"):
            tag = _HTML.match(s, start)
            if tag:
                for attr in _ATTR.finditer(tag[0]):
                    group = next(n for n in (2, 3, 4) if attr[n] is not None)
                    value, position = attr[group], start + attr.start(group)
                    if attr[1].lower() == "srcset":
                        # Preserve commas inside data URLs. Descriptors follow whitespace.
                        for candidate in re.finditer(r"(?:^|,)\s*([^\s,][^\s]*)", value):
                            yield position + candidate.start(1), {"raw": html.unescape(candidate[1].rstrip(",")),
                                          "syntax": "html", "role": "asset"}
                        continue
                    yield position, {"raw": html.unescape(value), "syntax": "html",
                                  "role": role if attr[1].lower() == "href" else "asset"}
                i = tag.end()
            continue
        if (url := _URL.match(s, start)):
            i = url.end()
            raw = url[0].rstrip(",.;:!?")
            excess = raw.count(")") - raw.count("(")
            if excess > 0:
                raw = raw[:len(raw) - min(excess, len(raw) - len(raw.rstrip(")")))]
            yield start, {"raw": raw, "syntax": "url", "role": "external"}
            continue
        if (wiki := _WIKI.match(s, start)):
            i = wiki.end()
            if role == "uses":
                last_dependency = i
            yield wiki.start(2) + len(wiki[2]) - len(wiki[2].lstrip()), {
                "raw": wiki[2].strip(), "syntax": "wiki", "role": "embed" if wiki[1] else role}
            continue
        link = _inline(s, i - 1, refs)
        if link:
            i, target, caption, syntax, position = link
            if not nested and "![" in caption:
                for pos, child in links(caption, refs, nested=True):
                    yield start + len(token) + pos, child
            if target is None:
                yield start, {"raw": caption, "role": "unresolved", "syntax": syntax}
            else:
                if role == "uses" and not token.startswith("!"):
                    last_dependency = i
                yield position, {"raw": html.unescape(_ENTITY.sub(r"\1", target)),
                                 "role": "asset" if token.startswith("!") else role, "syntax": syntax}


def concepts(text):
    """Explicit, local term definitions and mentions are evidence, never proof of authority."""
    defined = None
    match = _KEY.match(text)
    if match:
        defined = next(v for v in match.groups()[:3] if v).strip()
        if defined.endswith(("并非", "不是", "不", "未", "非")) or label_key(defined) in {
                                   "http", "https", "mailto", "requires", "uses", "depends on",
                                   "依赖", "依赖于", "前提", "前置条件", "依据", "依照", "引用定义"}:
            return
        value = _VALUE.match(match[6])
        data = {"name": defined, "aspect": "default" if match[5] else "definition"}
        if value:
            data["value"] = value[1] or value[2]
            if match[6][value.end():].strip(" \t.。"):
                data["qualified"] = True
        yield "definition", data
    for m in _TERM.finditer(text):
        term = (m[1] or m[2]).strip()
        if term and term != defined:
            yield "mention", {"name": term}


def repeated_fields(lines, start, end):
    """A compact parameter list may repeat a key without blank lines between its values."""
    seen = set()
    for n in range(start, end):
        kind, data = next(concepts(lines[n]), (None, None))
        if kind != "definition" or "value" not in data or data.get("qualified"):
            return False
        seen.add((data["name"], data["aspect"]))
    return len(seen) < end - start


def cells(s):
    """Conservative Markdown tables. Ambiguous cell boundaries are left to the reader."""
    if "|" not in s:
        return []
    row = s.strip().removeprefix("|").removesuffix("|")
    return [part.strip().replace(r"\|", "|") for part in re.split(r"(?<!\\)\|", row)]


def table_schema(header, divider):
    if "|" not in header or "|" not in divider:
        return None
    names = [label_key(s.strip("`*")) for s in cells(header)]
    marks = cells(divider)
    if len(names) < 2 or len(names) != len(marks) or not all(re.fullmatch(r":?-+:?", s) for s in marks):
        return None
    term = next((i for i, s in enumerate(names) if s in {
        "name", "term", "option", "field", "key", "parameter", "参数", "参数名", "术语", "名称", "字段", "选项"}), None)
    default = next((i for i, s in enumerate(names) if s in {"default", "default value", "默认", "默认值"}), None)
    definition = any(s in {"meaning", "definition", "description", "定义", "说明", "含义"} for s in names)
    scope = any(s in {"version", "scope", "environment", "版本", "范围", "环境", "条件", "适用范围"} for s in names)
    return len(names), term if definition or default is not None else None, default, scope


def table_definition(text, schema):
    size, term, default, scope = schema
    row = cells(text)
    if len(row) != size or term is None:
        return None
    name = row[term].strip("`* ")
    if not name or len(name) > 100 or not re.fullmatch(r"[\w. /-]+", name):
        return None
    data = {"name": name, "aspect": "definition" if default is None else "default"}
    if default is not None and (v := _VALUE.fullmatch(row[default])):
        data["value"] = v[1] or v[2]
        if scope:
            data["qualified"] = True
    return data
