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
_TAG_START = r"</?[a-zA-Z][\w-]*(?=[\s/>])"
_TAG = re.compile(_TAG_START + r"""(?:[^<>"']|"[^"]*"|'[^']*')*>""")
_MEDIA = re.compile(r"<(?:a|img|source|audio|video|iframe|object|track|embed|link|area|image)(?=[\s/>])", re.I)
# Consume complete attributes, including uninteresting ones. A title can itself
# contain an example such as 'src=sample.png' or an entire tag.
_ATTR = re.compile(r"""\s([a-zA-Z_:][\w:.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")
_RESOURCES = {"href", "src", "srcset", "poster", "data", "xlink:href"}
_SCHEME = r"(?:https?://|mailto:|file://)"
_URL = re.compile(_SCHEME + r"""[^\s<>\[\]`"'，。；！？]+""", re.I)
_START = re.compile(r"!?\[|" + _TAG_START + "|" + _SCHEME, re.I)
_HIDDEN = re.compile(r"`+|<!--|<(pre|code|script|style|textarea|template|svg|math)\b|" + _TAG_START, re.I)
_BRACKETS = re.compile(r"\\.|[\[\]<]")
_DELIMITER = re.compile(r"""\\.|[()]|(?<=\s)["']|<""")
_COMMENT_END = re.compile("-->")
_ENTITY = re.compile(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~])")
_TERM = re.compile(r"`([^`\n]{1,120})`|\*\*([^*\n]{1,120})\*\*")
_KEY = re.compile(
    r"^\s*(?:[-*+]\s+)?(?:`([^`]{1,100})`|\*\*([^*]{1,100})\*\*|"
    r"([^\W\d][\w.\-]{0,63}?))\s*(?:(:=|:(?!:)|：|=|指的是|定义为|是指|表示|指|means\b|is defined as\b)"
    r"|((?:的)?默认(?:值)?(?:为|是|[:：])?|defaults? to\b|default\s*[:=]))\s*(\S.*)$", re.I)
_VALUE = re.compile(r"^(?:`([^`]{1,100})`|([-+]?\d+(?:\.\d+)?(?:[ \t]*(?:%|[a-zA-Z]+|毫秒|秒|分钟|小时|天|次|字节))?"
                    r"|true|false|null|on|off))(?=$|[\s.,;，。；）)])", re.I)


def label_key(s):
    return " ".join(s.split()).casefold()


# Only a reader can decide that sibling values vary independently. This grammar
# limits which parts of the context that decision can allow to change.
_FIELD = re.compile(
    r"([^\W\d][\w.-]{0,63}?)[ \t]*(?:[:：=]|(?:的)?默认(?:值)?(?:为|是|[:：])?|"
    r"defaults? to\b|为|保留)[ \t]*([-+]?[0-9]{1,24}(?:\.[0-9]{1,12})?)"
    r"[ \t]*(?:%|ms|s|min|h|bytes?|days?|毫秒|秒|分钟|小时|天|次|字节)?[.。]?[ \t]*", re.I)
_GUARD = re.compile(
    r"version|deadline|before|after|since|until|except|unless|effective|date|phase|"
    r"^(?:if|when|only|v\d)|版本|截至|生效|截止|适用|有效期|仅|若|则|条件|例外|除|步骤|阶段|不|未|非", re.I)


def scalar_field(text):
    """Return a label and the exact text on both sides of the replaceable number."""
    if len(text) <= 192 and (m := _FIELD.fullmatch(text)) and not _GUARD.search(m[1]):
        return label_key(m[1]), (text[:m.start(2)], text[m.end(2):])
    return None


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


def visible(line, pending=None, *, scan=None):
    """Mask HTML comments and raw elements without shifting the offsets of adjacent links."""
    if pending is None and "<" not in line:
        return line, None
    if scan is None:
        scan = _html_view(line)
    cursor, chunks = 0, []
    while cursor < len(line):
        if not pending:
            m = _HIDDEN.search(scan, cursor)
            if not m:
                break
            if m[0].startswith("`"):
                end = line.find(m[0], m.end())
                i = m.end() if end < 0 else end + len(m[0])
                chunks.append(line[cursor:i])
                cursor = i
                continue
            if escaped(line, m.start()) or not m[1] and m[0] != "<!--":
                tag = _TAG.match(line, m.start())
                i = tag.end() if tag else m.end()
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


def html_only(text):
    """Preserve tag positions in raw blocks while masking unrendered Markdown."""
    pieces, pos = [], 0
    for element in _TAG.finditer(text):
        pieces.extend((re.sub(r"[^\n]", " ", text[pos:element.start()]), element[0]))
        pos = element.end()
    pieces.append(re.sub(r"[^\n]", " ", text[pos:]))
    return "".join(pieces)


def escaped(text, pos):
    start = pos
    while start and text[start - 1] == "\\":
        start -= 1
    return (pos - start) % 2


def anchors(text, refs):
    """A quoted attribute containing an example tag cannot define a destination."""
    for tag in _TAG.finditer(_html_view(text, refs)):
        if escaped(text, tag.start()) or tag[0].startswith("</"):
            continue
        # An element may expose both a modern ID and a legacy anchor name.
        allowed = ("id", "name") if tag[0][1:2].lower() == "a" and tag[0][2].isspace() else ("id",)
        seen = set()
        for attr in _ATTR.finditer(tag[0]):
            if attr[1].lower() in allowed:
                name = html.unescape(attr[2] or attr[3] or attr[4] or "")
                if name and name not in seen:
                    seen.add(name)
                    yield tag.start(), name


def inline_text(s, *, literals=None):
    """Mask complete code spans, keeping newlines and source positions for diagnostics and repairs."""
    if "`" not in s:
        return s
    runs = list(re.finditer(r"`+", s))
    # A closer must have exactly as many backticks as its opener. Precompute the next
    # such run so unmatched openers cannot repeatedly scan the rest of the paragraph.
    next_run, ends = {}, {}
    for m in reversed(runs):
        size = m.end() - m.start()
        if size in next_run:
            ends[m.start()] = next_run[size]
        next_run[size] = m.end()
    parts, pos = [], 0
    for m in runs:
        a = m.start()
        if a < pos or a not in ends:
            continue
        if escaped(s, a):
            continue
        if literals is not None:
            literals.append((a, ends[a]))
        parts.extend((s[pos:a], re.sub(r"[^\n]+", lambda v: "\ufffc" * len(v[0]), s[a:ends[a]])))
        pos = ends[a]
    return "".join(parts) + s[pos:]


def _labels(s):
    """Pair all link text brackets once, including long captions and nested images."""
    positions, stack, i = {}, [], 0
    if "[" not in s or "]" not in s:
        return positions
    while (m := _BRACKETS.search(s, i)):
        i = m.end()
        if m[0] == "[":
            stack.append(m.start())
        elif m[0] == "]" and stack:
            positions[stack.pop()] = m.start()
        elif m[0] == "<" and (tag := _TAG.match(s, m.start())):
            i = tag.end()
    return positions


def _destination_end(s, start):
    """Bound nesting, not title length. Punctuation in a quoted title is literal."""
    depth, i = 1, start + 1
    first = i
    while first < len(s) and s[first].isspace():
        first += 1
    while (m := _DELIMITER.search(s, i)):
        i = m.end()
        if m[0] == ")":
            depth -= 1
            if not depth:
                return m.start()
        elif m[0] == "(":
            depth += 1
            if depth > 33:
                return -1
        elif depth == 1 and (m[0] in "\"'" or m[0] == "<" and m.start() == first):
            quote = ">" if m[0] == "<" else m[0]
            while (end := s.find(quote, i)) >= 0:
                i = end + 1
                if not escaped(s, end):
                    break
            else:
                return -1
    return -1


def _html_view(s, refs=None):
    """HTML in a link title or image description is literal, even when it resembles a comment."""
    if "<" not in s or "[" not in s or "]" not in s:
        return s
    labels = _labels(inline_text(s))
    spans = []
    for start, close in labels.items():
        image = start > 0 and s[start - 1] == "!" and not escaped(s, start - 1)
        i = close + 1
        if s[i:i + 1] == "(":
            end = _destination_end(s, i)
            if end >= 0:
                spans.append((start + 1 if image else i + 1, end))
        elif image and refs:
            label = s[i + 1:labels[i]] if i in labels else ""
            if label_key(label or s[start + 1:close]) in refs:
                spans.append((start + 1, close))
    if not spans:
        return s
    pieces, pos = [], 0
    for left, right in sorted(spans):
        if right <= pos:
            continue
        pieces.append(s[pos:left])
        pieces.append(s[max(left, pos):right].replace("<", "\ufffc"))
        pos = right
    return "".join(pieces) + s[pos:]


def block_scan(lines):
    """Keep tag-like text in wrapped Markdown titles from opening HTML blocks."""
    if not any("<" in line for line in lines):
        return lines
    scan, start, tag, label = list(lines), 0, False, False
    for i in range(len(lines) + 1):
        if i < len(lines) and lines[i].strip():
            tag |= "<" in lines[i]
            label |= "[" in lines[i]
            continue
        if tag and label:
            scan[start:i] = _html_view("\n".join(lines[start:i])).split("\n")
        start, tag, label = i + 1, False, False
    return scan


def _inline(s, labels, start, refs):
    close = labels.get(start)
    if close is None:
        return None
    i = close + 1
    if s[i:i + 1] == "(":
        end = _destination_end(s, i)
        if end < 0:
            return None
        arg = s[i + 1:end].strip()
        if arg.startswith("<") and ">" in arg:
            target = arg[1:arg.index(">")]
        else:
            target = re.split(r"\s+(?=[\"'(])", arg, maxsplit=1)[0]
        return end + 1, target, s[start + 1:close], "inline", s.find(target, i + 1, end)
    if s[i:i + 1] == "[":
        end = labels.get(i)
        if end is None:
            return None
        caption = s[start + 1:close]
        key = label_key(s[i + 1:end] or caption)
        return end + 1, refs.get(key), caption if key in refs else key, "reference", start
    if not refs or close - start > 1000:
        return None
    caption = s[start + 1:close]
    key = label_key(caption)
    if key in refs:
        return i, refs[key], caption, "reference", start
    return None


def inline_facts(raw, body, refs):
    """Keep just the source offsets needed to search prose without parsing Markdown again.

    Two offsets mask a literal. Four offsets mark the outer link and the
    caption within it. Captions participate in phrase searches only.
    """
    spans = []
    visible = inline_text(body, literals=spans)
    found = list(links(body, refs, spans, visible=visible))
    if len(raw) != len(body):
        return visible, found, None
    if body != raw:
        # Quote prefixes and HTML comments already have position-preserving masks.
        start = None
        for i, (before, after) in enumerate(zip(raw, body)):
            if before != after:
                if start is None:
                    start = i
            elif start is not None:
                spans.append((start, i))
                start = None
        if start is not None:
            spans.append((start, len(body)))
    return visible, found, spans if len(spans) <= 1024 else None


def links(s, refs, spans, *, nested=False, visible=None):
    """Yield (offset, detail). Literal code and escaped punctuation cannot create edges."""
    if visible is None:
        visible = inline_text(s)
    labels = _labels(visible)
    i, last_dependency = 0, -1
    while (m := _START.search(visible, i)):
        start, i = m.span()
        token = m[0]
        if escaped(s, start):
            if token == "![":
                i -= 1  # Escaping the exclamation mark leaves a normal link.
            continue
        begin = s.rfind("\n", max(0, start - 129), start) + 1
        prefix = s[begin:start] if start - begin <= 128 else ""
        following = (last_dependency >= 0 and start - last_dependency <= 24 and
                     re.fullmatch(r"[ \t]*(?:,|，|、|和|与|and)[ \t]*", s[last_dependency:start], re.I))
        role = "uses" if following or _REQUIRES.fullmatch(prefix) else "navigation"
        if token.startswith("<"):
            tag = _TAG.match(s, start)
            if tag:
                i = tag.end()
                spans.append((start, i, i, i))
                if not _MEDIA.match(tag[0]):
                    continue
                for attr in _ATTR.finditer(tag[0]):
                    if attr[1].lower() not in _RESOURCES:
                        continue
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
            continue
        if (url := _URL.match(s, start)):
            i = url.end()
            spans.append((start, i))
            raw = url[0].rstrip(",.;:!?")
            excess = raw.count(")") - raw.count("(")
            if excess > 0:
                raw = raw[:len(raw) - min(excess, len(raw) - len(raw.rstrip(")")))]
            yield start, {"raw": raw, "syntax": "url", "role": "external"}
            continue
        if (wiki := _WIKI.match(s, start)):
            i = wiki.end()
            caption = 3 if wiki[3] is not None else 2
            spans.append((start, i) if wiki[1] else (start, i, *wiki.span(caption)))
            if role == "uses":
                last_dependency = i
            yield wiki.start(2) + len(wiki[2]) - len(wiki[2].lstrip()), {
                "raw": wiki[2].strip(), "syntax": "wiki", "role": "embed" if wiki[1] else role}
            continue
        link = _inline(s, labels, i - 1, refs)
        if link:
            i, target, caption, syntax, position = link
            if token == "![":
                spans.append((start, i))
            else:
                left, right = start + 1, labels[start]
                spans.append((start, i, left, right))
            if not nested and token == "[" and ("![" in caption or "<" in caption):
                children = []
                for pos, child in links(caption, refs, children, nested=True):
                    yield start + len(token) + pos, child
                spans.extend(tuple(start + 1 + n for n in span) for span in children)
            if target is None:
                yield start, {"raw": caption, "role": "unresolved", "syntax": syntax}
            else:
                if role == "uses" and not token.startswith("!"):
                    last_dependency = i
                yield position, {"raw": html.unescape(_ENTITY.sub(r"\1", target)),
                                 "role": "asset" if token.startswith("!") else role, "syntax": syntax}


_CONDITION = re.compile(r"(?:仅适用于|适用于|仅限于?|only for |for |in )(.+)", re.I)
_LABEL = re.compile(r"\w+(?:[ .-]\w+)*")
_COMPLEX = re.compile(r"\b(?:and|or|except|unless|otherwise|but|if|not|excluding|example)\b|"
                      r"除|或|且|但|不|若|以及|之外|并非|无效", re.I)


def _simple_label(text):
    return 0 < len(text) <= 64 and _LABEL.fullmatch(text) and not _COMPLEX.search(text)


def _qualifier(tail):
    if len(tail) <= 80:
        text = re.sub(r"^[,，][ \t]*|[.。]$", "", tail.strip(" \t"))
        if (m := _CONDITION.fullmatch(text)) and _simple_label(m[1]):
            return text
    return None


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
            if value[1]:
                data["literal"] = True
            tail = match[6][value.end():]
            if tail.strip(" \t.。"):
                data["qualified"] = True
                if qualifier := _qualifier(tail):
                    data["qualifier"] = qualifier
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
    scope = [(i, s) for i, s in enumerate(names) if s in {
        "version", "scope", "environment", "版本", "范围", "环境", "条件", "适用范围"}]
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
        if v[1]:
            data["literal"] = True
        if scope:
            data["qualified"] = True
            if (len(scope) + 2 == size and len({s for _, s in scope}) == len(scope)
                    and all(_simple_label(row[i]) for i, _ in scope)):
                data["qualifier"] = ", ".join(f"{s}={row[i]}" for i, s in sorted(scope, key=lambda e: e[1]))
    return data
