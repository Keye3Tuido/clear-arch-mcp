"""Source-aligned Markdown blocks. Container prefixes never change repair columns."""
import re

import markup

_TITLE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)\s*$")
_STEP = re.compile(r"^\s*(?:\d+[.)、](?!\d)\s*|第[一二三四五六七八九十\d]+步[：:\s])")
_SAFETY = re.compile(r"^(?:>\s*)?(?:[*_!#\s]*)(?:warning|caution|danger|prerequisite|注意|警告|危险|前提|前置条件)\b", re.I)
_LIST = re.compile(r"^\s*[-*+]\s+")
_MARKER = re.compile(r" {0,3}([-+*]|\d{1,9}[.)])([ \t]+)")
_RAW_TAG = re.compile(r"^\s*<(pre|code|script|style|textarea|template|svg|math)\b", re.I)
_HTML_BLOCK = re.compile(
    r"^ {0,3}</?(?:address|article|aside|blockquote|body|caption|center|details|dialog|div|dl|fieldset|"
    r"figcaption|figure|footer|form|header|html|main|nav|ol|section|summary|table|tbody|td|th|thead|tr|ul)"
    r"(?=[\s/>]|$)", re.I)
_DIRECTIVE = re.compile(r"^\s*(?:[:]{3,}|\$\$|\{%|\{\{[<%])")
_API_DIRECTIVE = re.compile(r"^::: +[^\W\d]\w*(?:\.[^\W\d]\w*)+\s*$")
_REF_START = re.compile(r"^ {0,3}\[[^\]\n]+\]:[ \t]*$")
_QUOTE = re.compile(r" {0,3}>[ \t]?")
_FENCE = re.compile(r"^ {0,3}(`{3,}(?![^`]*`)|~{3,})")


def _opaque_end(line):
    """Preserve extension blocks as one unit, including blanks and internal markup."""
    if tag := _RAW_TAG.match(line):
        return re.compile(r"</" + tag[1] + r"\s*>", re.I)
    if not _DIRECTIVE.match(line):
        return None
    if line.lstrip().startswith("$$"):
        return re.compile(r"\$\$")
    if line.lstrip().startswith(":::"):
        return re.compile(r"^\s*:{3,}\s*$")
    return re.compile(r"\{(?:%|\{[<%])\s*(?:end|/)")


def _prefix(line, parents):
    """Return the consumed columns and count of matching list indents and quote markers."""
    pos = 0
    for depth, width in enumerate(parents):
        if width == 0:
            quote = _QUOTE.match(line, pos)
            if not quote:
                return pos, depth
            pos = quote.end()
        else:
            begin, consumed = pos, 0
            while consumed < width and pos < len(line) and line[pos] in " \t":
                consumed += 4 - consumed % 4 if line[pos] == "\t" else 1
                pos += 1
            if consumed < width:
                return begin, depth
    return pos, len(parents)


def _open(line, parents):
    pos, count = _prefix(line, parents)
    parents = parents[:count]
    marker = ""
    while pos < len(line):
        if quote := _QUOTE.match(line, pos):
            parents.append(0)
            pos = quote.end()
        elif item := _MARKER.match(line, pos):
            if item[1][0].isdigit():
                marker = "step"
            elif not marker:
                marker = "item"
            width = item.start(2) - pos
            padding = len(line[pos:item.end()].expandtabs(4)) - width
            parents.append(width + (padding if padding <= 4 else 1))
            pos = item.end() if padding <= 4 else item.start(2) + 1
        else:
            break
    return parents, marker, pos


def _inside(line, parents):
    pos, matched = _prefix(line, parents)
    if matched == len(parents):
        return line[pos:]
    if not line.strip() and 0 not in parents[matched:]:
        return ""
    return None


def _interrupt(text):
    return (text.startswith(("|", "<!--")) or _FENCE.match(text) or _TITLE.match(text)
            or _QUOTE.match(text) or ("<" in text and markup.visible(text)[0] != text)
            or _LIST.match(text) or _STEP.match(text) or _SAFETY.match(text) or markup.reference(text)
            or _REF_START.match(text) or _RAW_TAG.match(text) or _DIRECTIVE.match(text))


def _paragraph(lines, scan, start, parents, quoted):
    """Indentation alone cannot interrupt an open paragraph. Mask quote markers inside links."""
    i = start + 1
    masked = [lines[start]] if quoted else None
    wrapping = any(c in lines[start] for c in ("[", "<", "`"))
    while i < len(lines) and lines[i].strip():
        nxt = _inside(lines[i], parents)
        # A link in a list or quote may continue without the next container marker.
        if nxt is None and wrapping:
            nxt = lines[i]
        if not nxt or not nxt.strip():
            break
        view = scan[i][-len(nxt):]
        if re.match(r"^ {0,3}<!--", nxt) or _HTML_BLOCK.match(nxt) or (_interrupt(view) and not (
                wrapping and re.match(r"^ {0,3}(?!1[.)])\d+[.)]\s", view))):
            break
        if not parents and i + 1 < len(lines) and (_SETEXT.match(lines[i + 1])
                                                  or markup.table_schema(nxt, lines[i + 1])):
            break
        if quoted:
            masked.append(nxt.rjust(len(lines[i])))
        i += 1
    return i, "\n".join(masked) if quoted else None


def _destination(lines, start, parents, line, offset):
    """Reference labels and destinations can each wrap. Keep the target's original column."""
    i = start + 1
    if not line.lstrip().startswith("["):
        return None
    while "]" not in line and len(line) <= 1003 and i < len(lines):
        nxt = _inside(lines[i], parents)
        if not nxt or not nxt.strip():
            return None
        offset = len(lines[i]) - len(nxt) - len(line) - 1
        line += " " + nxt
        i += 1
    if i < len(lines) and _REF_START.match(line) and (nxt := _inside(lines[i], parents)):
        offset = len(lines[i]) - len(nxt.lstrip()) - len(line)
        line += nxt.lstrip()
        i += 1
    if ref := markup.reference(line):
        return i, (*ref[:2], ref[2] + offset)
    return None


def parts(lines):
    # Lazy continuation lines have no repeated list or quote prefix. Preserve their
    # source address without treating them as standalone assertions.
    previous, stop, note = "", 0, False
    for start, end, kind, detail in _blocks(lines):
        # Only continue an explicit admonition across plain, indented paragraphs.
        # A nested block or fence ends recognition, including after a blank line.
        header = kind in {"paragraph", "warning"} and re.fullmatch(
            r"!!! (?:note|hint|warning|caution|tip)\s*", lines[start], re.I)
        if header or (note and kind == "literal" and start > stop):
            first = start + 1 if header else start
            note = all(re.match(r"    \w", lines[n]) and "<" not in lines[n]
                       for n in range(first, end))
            if note or header:
                kind = "warning"
        else:
            note = False
        if kind == "quote" and re.fullmatch(r" {0,3}> ?(?:NOTE|TIP|注意)[:：]\s*", lines[start], re.I):
            kind = "warning"
        if (kind == "paragraph" and start == stop
                and previous in {"item", "step", "warning", "quote", "continuation"}):
            kind = "continuation"
        yield start, end, kind, detail
        previous, stop = kind, end


def _blocks(lines):
    scan = markup.block_scan(lines)
    # A paired extension fence takes precedence over a standalone API directive.
    last_close = next((n for n in reversed(range(len(lines)))
                       if re.fullmatch(r"\s*:{3,}\s*", lines[n])), -1)
    i, parents = 0, []
    while i < len(lines):
        start, raw = i, lines[i]
        i += 1
        if not raw.strip():
            continue
        parents, marker, offset = _open(raw, parents)
        line = raw[offset:]
        quoted = 0 in parents
        if start == 0 and not parents and line.strip() in ("---", "+++"):
            close = next((n for n in range(i, len(lines)) if lines[n].strip() == line.strip()), None)
            if close is None:
                yield start, len(lines), "opaque", None
                return
            i = close + 1
            yield start, i, "metadata", None
            continue
        if line.startswith(("    ", "\t")):
            while i < len(lines):
                nxt = _inside(lines[i], parents)
                if not nxt or not nxt.startswith(("    ", "\t")):
                    break
                i += 1
            yield start, i, "literal", None
            continue
        if fence := _FENCE.match(line):
            delimiter = fence[1]
            closing = re.compile(r"^ {0,3}" + re.escape(delimiter[0]) + "{" + str(len(delimiter)) + r",}\s*$")
            while i < len(lines) and (nxt := _inside(lines[i], parents)) is not None:
                i += 1
                if closing.match(nxt):
                    break
            yield start, i, "literal", None
            continue
        if not parents and start > last_close and _API_DIRECTIVE.fullmatch(line):
            # Only indented options belong to this directive. Do not import the
            # named object or guess the anchors produced by a documentation build.
            while i < len(lines) and (not lines[i].strip() or lines[i].startswith(("    ", "\t"))):
                i += 1
            yield start, i, "opaque", None
            continue
        if end := _opaque_end(line):
            if not end.search(line.lstrip()[2:]):
                while i < len(lines) and (nxt := _inside(lines[i], parents)) is not None:
                    i += 1
                    if end.search(nxt):
                        break
            yield start, i, "opaque", None
            continue
        if _HTML_BLOCK.match(line):
            # Within a raw HTML block only tags are active, up to the first blank.
            html, pending = markup.visible(raw)
            visible = [html]
            while i < len(lines) and (nxt := _inside(lines[i], parents)) and nxt.strip():
                html, pending = markup.visible(lines[i], pending)
                visible.append(html)
                i += 1
            yield start, i, "mixed", markup.html_only("\n".join(visible))
            continue
        if ref := _destination(lines, start, parents, line, offset):
            i, detail = ref
            yield start, i, "destination", detail
            continue
        masked, pending = markup.visible(raw, scan=raw if line.lstrip().startswith("<!--") else scan[start])
        if masked != raw:
            visible = [masked]
            while pending and i < len(lines) and _inside(lines[i], parents) is not None:
                part, pending = markup.visible(lines[i], pending, scan=scan[i])
                visible.append(part)
                i += 1
            if line.lstrip().startswith("<!--"):
                visible[-1] = markup.html_only(visible[-1])
            elif not _TITLE.match(line) and not pending:
                # An inline comment or code element does not end its paragraph.
                end, mask = _paragraph(lines, scan, i - 1, parents, quoted)
                visible.extend(mask.split("\n")[1:] if mask else lines[i:end])
                i = end
            if not parents and len(visible) == 1 and (m := _TITLE.match(masked)):
                yield start, i, "heading", (len(m[1]), re.sub(r"\s+#+$", "", m[2]))
            elif any(part.strip() for part in visible):
                yield start, i, "mixed", "\n".join(visible)
            else:
                yield start, i, "comment", None
            continue
        if not parents and (m := _TITLE.match(line)):
            yield start, i, "heading", (len(m[1]), re.sub(r"\s+#+$", "", m[2]))
            continue
        if not parents and i < len(lines) and (schema := markup.table_schema(line, lines[i])):
            yield start, i, "table", None
            yield i, i + 1, "table", None
            i += 1
            while i < len(lines) and "|" in lines[i]:
                yield i, i + 1, "table", markup.table_definition(lines[i], schema)
                i += 1
            continue
        if not parents and i < len(lines) and (underline := _SETEXT.match(lines[i])) and not _LIST.match(line):
            i += 1
            yield start, i, "heading", (1 if underline[1][0] == "=" else 2, line.strip())
            continue
        if marker == "step" or _STEP.match(line):
            kind = "step"
        elif _SAFETY.match(line):
            kind = "warning"
        elif quoted:
            kind = "quote"
        elif marker:
            kind = marker
        elif line.lstrip().startswith("|"):
            yield start, i, "table", None
            continue
        elif parents:
            kind = "continuation"
        else:
            kind = "paragraph"
        i, view = _paragraph(lines, scan, start, parents, quoted)
        if kind == "paragraph" and i > start + 1 and markup.repeated_fields(lines, start, i):
            for n in range(start, i):
                yield n, n + 1, "claim", None
            continue
        yield start, i, kind, view
