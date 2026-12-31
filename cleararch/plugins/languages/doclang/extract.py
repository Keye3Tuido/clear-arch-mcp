"""DocLang facts carry spans and fingerprints. The original files remain the only text store."""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _common as common
import markup

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_CONTAINER_FENCE = re.compile(r"^ {0,3}(?:>\s*|[-+*]\s+|\d+[.)]\s+)+(`{3,}|~{3,})")
_TITLE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)\s*$")
_ANCHOR = re.compile(r"""<(?:a|h[1-6]|span)\b[^>]*?\s(?:id|name)=["']([^"']+)["']""", re.I)
_STEP = re.compile(r"^\s*(?:\d+[.)、](?!\d)\s*|第[一二三四五六七八九十\d]+步[：:\s])")
_SAFETY = re.compile(r"^(?:>\s*)?(?:[*_!#\s]*)(?:warning|caution|danger|prerequisite|注意|警告|危险|前提|前置条件)\b", re.I)
_LIST = re.compile(r"^\s*[-*+]\s+")
_RAW_TAG = re.compile(r"^\s*<(pre|code|script|style|textarea|template|svg|math)\b", re.I)
_DIRECTIVE = re.compile(r"^\s*(?:[:]{3,}|\$\$|\{%|\{\{[<%])")
_REF_START = re.compile(r"^ {0,3}\[[^\]\n]+\]:[ \t]*$")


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


def _parts(lines):
    """Split at lookup and editing boundaries, never inside literal regions."""
    i = 0
    while i < len(lines):
        start, line = i, lines[i]
        i += 1
        if not line.strip():
            continue
        if start == 0 and line.strip() in ("---", "+++"):
            close = next((n for n in range(i, len(lines)) if lines[n].strip() == line.strip()), None)
            if close is not None:
                i = close + 1
                yield start, i, "metadata", None
                continue
            # An unclosed header could contain configuration or template syntax.
            yield start, len(lines), "opaque", None
            return
        if end := _opaque_end(line):
            if not end.search(line.lstrip()[2:]):
                while i < len(lines):
                    i += 1
                    if end.search(lines[i - 1]):
                        break
            yield start, i, "opaque", None
            continue
        if fence := _FENCE.match(line) or _CONTAINER_FENCE.match(line):
            marker = fence[1]
            prefix = r"^\s*(?:>\s*)*" if fence.re is _CONTAINER_FENCE else r"^ {0,3}"
            closing = re.compile(prefix + re.escape(marker[0]) + "{" + str(len(marker)) + r",}\s*$")
            while i < len(lines):
                i += 1
                if closing.match(lines[i - 1]):
                    break
            yield start, i, "literal", None
            continue
        if line.startswith(("    ", "\t")):
            while i < len(lines) and lines[i].startswith(("    ", "\t")):
                i += 1
            yield start, i, "literal", None
            continue
        masked, pending = markup.visible(line)
        if masked != line:
            # A raw region may open or close in the middle of otherwise visible prose.
            visible = [masked]
            while pending and i < len(lines):
                part, pending = markup.visible(lines[i], pending)
                visible.append(part)
                i += 1
            if len(visible) == 1 and (m := _TITLE.match(masked)):
                yield start, i, "heading", (len(m[1]), re.sub(r"\s+#+$", "", m[2]))
            elif any(part.strip() for part in visible):
                yield start, i, "mixed", "\n".join(visible)
            else:
                yield start, i, "comment", None
            continue
        if m := _TITLE.match(line):
            yield start, i, "heading", (len(m[1]), re.sub(r"\s+#+$", "", m[2]))
            continue
        if i < len(lines) and (schema := markup.table_schema(line, lines[i])):
            yield start, i, "table", None
            yield i, i + 1, "table", None
            i += 1
            while i < len(lines) and "|" in lines[i]:
                yield i, i + 1, "table", markup.table_definition(lines[i], schema)
                i += 1
            continue
        if i < len(lines) and (underline := _SETEXT.match(lines[i])) and not _LIST.match(line):
            i += 1
            yield start, i, "heading", (1 if underline[1][0] == "=" else 2, line.strip())
            continue
        if i < len(lines) and _REF_START.match(line) and (ref := markup.reference(line + lines[i].lstrip())):
            offset = len(lines[i]) - len(lines[i].lstrip()) + ref[2] - len(line)
            i += 1
            yield start, i, "destination", (*ref[:2], offset)
            continue
        if ref := markup.reference(line):
            yield start, i, "destination", ref
            continue
        if _STEP.match(line):
            kind = "step"
        elif _SAFETY.match(line):
            kind = "warning"
        elif _LIST.match(line):
            kind = "item"
        elif line.lstrip().startswith("|"):
            kind = "table"
        elif line.lstrip().startswith(">"):
            kind = "quote"
        else:
            kind = "paragraph"
        if kind == "paragraph":
            while i < len(lines) and lines[i].strip():
                nxt = lines[i]
                if (nxt.startswith(("    ", "\t", "|", ">", "<!--")) or _FENCE.match(nxt) or _TITLE.match(nxt)
                        or "<" in nxt and markup.visible(nxt)[0] != nxt
                        or _LIST.match(nxt) or _STEP.match(nxt) or _SAFETY.match(nxt) or markup.reference(nxt)
                        or _REF_START.match(nxt) or _RAW_TAG.match(nxt) or _DIRECTIVE.match(nxt)
                        or (i + 1 < len(lines) and (_SETEXT.match(lines[i + 1])
                                                    or markup.table_schema(nxt, lines[i + 1])))):
                    break
                i += 1
            if i > start + 1 and markup.repeated_fields(lines, start, i):
                for n in range(start, i):
                    yield n, n + 1, "claim", None
                continue
        yield start, i, kind, None


def _scopes(lines, parts):
    """Bind claims to local context, including conditions and sequence, without storing prose.

    A parent's introduction applies to its children. A change to a sibling section does
    not invalidate this section. Blank line shifts alone keep semantic evidence usable.
    """
    local = {-1: hashlib.sha256()}
    section = -1
    for start, end, kind, _ in parts:
        if kind == "heading":
            section = start
            local[section] = hashlib.sha256()
        digest = local[section]
        digest.update(kind.encode())
        digest.update(b"\0")
        digest.update("\n".join(lines[start:end]).encode())
        digest.update(b"\0")
    return {n: h.hexdigest()[:24] for n, h in local.items()}


def _facts(path, digest, content):
    lines = content.splitlines()
    yield {"file": path, "line": 1, "kind": "doc.file", "detail": {"hash": digest, "lines": len(lines)}}
    parts = list(_parts(lines))
    contexts = _scopes(lines, parts)
    refs, anchors, stack, counters = {}, set(), [], {}
    for _, _, kind, detail in parts:
        if kind == "destination":
            refs.setdefault(detail[0], detail[1])
    for start, end, kind, detail in parts:
        body = "\n".join(lines[start:end])
        fingerprint = hashlib.sha256(body.encode()).hexdigest()[:24]
        unit = {"end": end, "type": kind, "content": fingerprint}
        if kind == "heading":
            level, title = detail
            explicit = re.search(r"\s*\{#([^}]+)\}\s*$", title)
            if explicit:
                title = title[:explicit.start()]
                unit["explicit_id"] = explicit[1]
            base = explicit[1] if explicit else markup.slug(title)
            anchor, n = base, counters.get(base, 0)
            while anchor in anchors:
                n += 1
                anchor = f"{base}-{n}"
            anchors.add(anchor)
            counters[base] = n
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, anchor, contexts[start]))
            unit.update(title=title[:256], level=level)
        unit["section"] = stack[-1][1] if stack else ""
        # A moved paragraph may still belong to the same section. The same words
        # under a different heading are not sufficient to reuse a semantic decision.
        identity = repr((kind, contexts[-1], stack, fingerprint))
        unit["hash"] = hashlib.sha256(identity.encode()).hexdigest()[:24]
        yield {"file": path, "line": start + 1, "kind": "doc.unit", "detail": unit}
        if kind in ("metadata", "comment", "literal", "opaque"):
            continue
        if kind == "mixed":
            body = detail
        elif kind == "heading" and "<" in body:
            body = markup.visible(body)[0]
        if kind == "table" and detail:
            yield {"file": path, "line": start + 1, "kind": "doc.definition", "detail": detail}
        if kind == "destination":
            yield {"file": path, "line": end, "kind": "doc.link",
                   "detail": {"syntax": "reference", "role": "destination", "raw": detail[1],
                              "column": detail[2] + 1}}
            continue
        for line, text in enumerate(body.split("\n"), start + 1):
            for m in _ANCHOR.finditer(text):
                yield {"file": path, "line": line, "kind": "doc.anchor", "detail": {"name": m[1]}}
            if kind not in ("quote", "heading", "table", "mixed"):
                for fact, data in markup.concepts(text):
                    yield {"file": path, "line": line, "kind": "doc." + fact, "detail": data}
        previous, line, line_start = 0, start + 1, 0
        for offset, ref in markup.links(body, refs):
            if offset < previous:
                previous, line, line_start = 0, start + 1, 0
            line += body.count("\n", previous, offset)
            line_start = max(line_start, body.rfind("\n", previous, offset) + 1)
            if ref["syntax"] != "reference" and body.startswith(ref["raw"], offset):
                ref["column"] = offset - line_start + 1
            previous = offset
            yield {"file": path, "line": line, "kind": "doc.link", "detail": ref}


def extract(request):
    root = Path(request["root"]).resolve()
    cached = request.get("doclang_cache")
    updates = {}
    for path in request["files"]:
        fragment = {"files": [path]}
        try:
            src = (root / path).resolve()
            src.relative_to(root)
            if src != root / path:
                raise ValueError("linked source")
            raw = request["doclang_preview"].encode() if "doclang_preview" in request else src.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if cached is not None and cached.get(path) == [digest, len(raw)]:
                continue
            content = raw.decode("utf-8-sig")
            if "\x00" in content:
                raise ValueError("binary data")
            fragment["facts"] = list(_facts(path, digest, content))
            updates[path] = [digest, len(raw), fragment]
        except (OSError, RuntimeError, ValueError) as exc:
            fragment["notes"] = [{"file": path, "line": 0,
                                  "message": f"DocLang could not verify document ({exc}); preserve original."}]
            updates[path] = [None, 0, fragment]
    if cached is not None:
        return {"doclang_cache_updates": updates}
    return {"api": 1, **{k: [v for _, _, f in updates.values() for v in f.get(k, [])]
                         for k in ("files", "facts", "notes")}}


def resolve(request):
    root = Path(request["root"]).resolve()
    src = Path(request["from"])
    results = []
    for spec in request["specs"]:
        item = {"spec": spec}
        raw = spec.removeprefix("!").removeprefix("[[").removesuffix("]]").split("|", 1)[0]
        path = unquote(raw.split("#", 1)[0].split("?", 1)[0])
        if re.match(r"^[a-zA-Z][\w+.-]*:|^//", path):
            item["external"] = [spec]
        else:
            base = root if path.startswith("/") else root / src.parent
            target = base / path.lstrip("/") if path else root / src
            if "[[" in spec and not target.suffix:
                target = target.with_suffix(".md")
            found = common.rel(root, target)
            if found:
                item["file"] = found
        results.append(item)
    return {"results": results}


if __name__ == "__main__":
    req = common.read_request()
    common.emit(resolve(req) if sys.argv[1:] == ["resolve"] else extract(req))
