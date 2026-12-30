"""Parser for the YAML subset used by ``arch.yml`` and ``plugin.yml``.

The core must run on the standard library alone, so it cannot depend on a YAML package.
Supported: block mappings and sequences, ``- key: value`` items, single-line flow
collections (``{a: 1}``, ``[x, y]``), single- and double-quoted strings, ``#`` comments,
and plain scalars (int, float, true/false, null/~). Anchors, tags, multi-document
streams, block scalars (``|``, ``>``) and multi-line flow collections are rejected with
an error naming the line, so an unsupported file never parses into a wrong value.
"""
from __future__ import annotations

import re
from typing import Any


class YamlError(ValueError):
    def __init__(self, message: str, line: int | None = None):
        super().__init__(f"line {line}: {message}" if line else message)
        self.line = line


_INT = re.compile(r"[-+]?(0|[1-9][0-9]*)$")
_FLOAT = re.compile(r"[-+]?([0-9]+\.[0-9]*|\.[0-9]+)([eE][-+]?[0-9]+)?$")


def loads(text: str) -> Any:
    lines = _logical_lines(text)
    if not lines:
        return None
    value, i = _block(lines, 0, lines[0][1])
    if i != len(lines):
        raise YamlError("unexpected indentation", lines[i][0])
    return value


# ---------------------------------------------------------------- lines

def _strip_comment(s: str) -> str:
    quote = None
    i = 0
    while i < len(s):
        ch = s[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 2  # skip the escaped character, so \" does not close the string
                continue
            if ch == quote:
                quote = None
        elif ch in "'\"" and (i == 0 or s[i - 1] in " \t[{,:-"):
            quote = ch
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i]
        i += 1
    return s


def _logical_lines(text: str) -> list[tuple[int, int, str]]:
    """Return (line_no, indent, content) for every non-blank, non-comment line."""
    out = []
    for no, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise YamlError("tabs are not allowed for indentation", no)
        body = _strip_comment(raw).rstrip()
        if not body.strip():
            continue
        stripped = body.lstrip()
        if stripped in ("---", "...") or stripped.startswith(("&", "*", "!", "%")):
            raise YamlError("anchors, tags, directives and multiple documents are not supported", no)
        out.append((no, len(body) - len(stripped), stripped))
    return out


# ---------------------------------------------------------------- block structure

def _is_seq_item(content: str) -> bool:
    return content == "-" or content.startswith("- ")


def _block(lines, i, indent):
    if _is_seq_item(lines[i][2]):
        return _sequence(lines, i, indent)
    return _mapping(lines, i, indent)


def _sequence(lines, i, indent):
    items = []
    while i < len(lines) and lines[i][1] == indent and _is_seq_item(lines[i][2]):
        no, _, content = lines[i]
        rest = content[1:].lstrip()
        if not rest:
            if i + 1 < len(lines) and lines[i + 1][1] > indent:
                value, i = _block(lines, i + 1, lines[i + 1][1])
            else:
                value, i = None, i + 1
        elif _split_key(rest, no) is not None and rest[0] not in "{[\"'":
            # "- key: value" starts a mapping whose keys align with "key".
            child = indent + (len(content) - len(rest))
            lines = lines[:i] + [(no, child, rest)] + lines[i + 1:]
            value, i = _mapping(lines, i, child)
        else:
            value, i = _inline(rest, no), i + 1
        items.append(value)
    if i < len(lines) and lines[i][1] > indent:
        raise YamlError("unexpected indentation", lines[i][0])
    return items, i


def _mapping(lines, i, indent):
    result: dict[str, Any] = {}
    while i < len(lines) and lines[i][1] == indent and not _is_seq_item(lines[i][2]):
        no, _, content = lines[i]
        split = _split_key(content, no)
        if split is None:
            raise YamlError(f"expected 'key: value', got {content!r}", no)
        key, rest = split
        if key in result:
            raise YamlError(f"duplicate key {key!r}", no)
        i += 1
        if rest:
            if rest[0] in "|>":
                raise YamlError("block scalars (| and >) are not supported", no)
            result[key] = _inline(rest, no)
        elif i < len(lines) and lines[i][1] > indent:
            result[key], i = _block(lines, i, lines[i][1])
        elif i < len(lines) and lines[i][1] == indent and _is_seq_item(lines[i][2]):
            result[key], i = _sequence(lines, i, indent)
        else:
            result[key] = None
    if i < len(lines) and lines[i][1] > indent:
        raise YamlError("unexpected indentation", lines[i][0])
    return result, i


def _split_key(content: str, no: int):
    """Split 'key: rest' outside quotes and brackets. Return None when it is not a key line."""
    if content[0] in "\"'":
        end = content.find(content[0], 1)
        if end < 0:
            raise YamlError("unterminated quoted key", no)
        after = content[end + 1:]
        if after == ":" or after.startswith(": "):
            return content[1:end], after[1:].strip()
        return None
    if content[0] in "{[":
        return None
    for j, ch in enumerate(content):
        if ch == ":" and (j + 1 == len(content) or content[j + 1] == " "):
            key = content[:j].strip()
            return (key, content[j + 1:].strip()) if key else None
    return None


# ---------------------------------------------------------------- inline values

def _inline(s: str, no: int) -> Any:
    if s[0] in "{[":
        parser = _Flow(s, no)
        value = parser.value()
        parser.skip_ws()
        if parser.pos != len(s):
            raise YamlError(f"unexpected text after flow collection: {s[parser.pos:]!r}", no)
        return value
    if s[0] in "\"'":
        parser = _Flow(s, no)
        value = parser.quoted()
        if s[parser.pos:].strip():
            raise YamlError(f"unexpected text after quoted string: {s[parser.pos:]!r}", no)
        return value
    return _scalar(s)


def _scalar(s: str) -> Any:
    s = s.strip()
    if s in ("", "~", "null", "Null", "NULL"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if _INT.match(s):
        return int(s)
    if _FLOAT.match(s):
        return float(s)
    return s


class _Flow:
    def __init__(self, s: str, no: int):
        self.s, self.pos, self.no = s, 0, no

    def error(self, msg: str):
        return YamlError(msg + " (multi-line flow collections are not supported)", self.no)

    def skip_ws(self):
        while self.pos < len(self.s) and self.s[self.pos] == " ":
            self.pos += 1

    def peek(self):
        self.skip_ws()
        return self.s[self.pos] if self.pos < len(self.s) else ""

    def value(self):
        ch = self.peek()
        if not ch:
            raise self.error("unexpected end of line")
        if ch == "{":
            return self.mapping()
        if ch == "[":
            return self.sequence()
        if ch in "\"'":
            return self.quoted()
        return _scalar(self.plain(",]}"))

    def plain(self, stops: str) -> str:
        start = self.pos
        while self.pos < len(self.s) and self.s[self.pos] not in stops:
            if self.s[self.pos] == ":" and ":" in stops and (
                self.pos + 1 == len(self.s) or self.s[self.pos + 1] in " ,]}"):
                break
            self.pos += 1
        return self.s[start:self.pos].strip()

    def quoted(self) -> str:
        q = self.s[self.pos]
        self.pos += 1
        out = []
        while self.pos < len(self.s):
            ch = self.s[self.pos]
            if q == "'" and ch == "'":
                if self.s[self.pos + 1:self.pos + 2] == "'":
                    out.append("'")
                    self.pos += 2
                    continue
                self.pos += 1
                return "".join(out)
            if q == '"' and ch == "\\":
                nxt = self.s[self.pos + 1:self.pos + 2]
                out.append({"n": "\n", "t": "\t", '"': '"', "\\": "\\"}.get(nxt, "\\" + nxt))
                self.pos += 2
                continue
            if q == '"' and ch == '"':
                self.pos += 1
                return "".join(out)
            out.append(ch)
            self.pos += 1
        raise self.error("unterminated quoted string")

    def sequence(self):
        self.pos += 1
        items = []
        if self.peek() == "]":
            self.pos += 1
            return items
        while True:
            items.append(self.value())
            ch = self.peek()
            self.pos += 1
            if ch == "]":
                return items
            if ch != ",":
                raise self.error("expected ',' or ']'")

    def mapping(self):
        self.pos += 1
        result = {}
        if self.peek() == "}":
            self.pos += 1
            return result
        while True:
            ch = self.peek()
            if not ch:
                raise self.error("unexpected end of line")
            key = self.quoted() if ch in "\"'" else self.plain(":,}")
            if self.peek() != ":":
                raise self.error(f"expected ':' after key {key!r}")
            self.pos += 1
            if key in result:
                raise YamlError(f"duplicate key {key!r}", self.no)
            nxt = self.peek()
            result[key] = None if nxt and nxt in ",}" else self.value()
            ch = self.peek()
            self.pos += 1
            if ch == "}":
                return result
            if ch != ",":
                raise self.error("expected ',' or '}'")
