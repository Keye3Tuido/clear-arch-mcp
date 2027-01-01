"""Arch4Docs facts carry spans and fingerprints. The original files remain the only text store."""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _common as common
import blocks
import claims
import markup

_INERT = {"metadata", "comment", "literal", "opaque"}
_SPAN = r"[1-9]\d{0,6}(?::[1-9]\d{0,6})?"
_RANGES = _SPAN + r"(?:," + _SPAN + r"){0,31}"
_INCLUDE = re.compile(
    r" {0,3}\{\*[ \t]+(?:\./)?((?:[\w-][\w.-]*/)*[\w-][\w.-]*\.\w{1,12})"
    rf"(?:[ \t]+ln\[(0|{_RANGES})\])?(?:[ \t]+hl\[({_RANGES})\])?"
    r"[ \t]+\*\}[ \t]*")
_OPTION_SUBJECT = re.compile(
    r"(?:(?:note|warning|注意|警告)[:：]\s*)?(?:this (?:option|setting|parameter)\b|[此该本](?:选项|设置|参数))", re.I)
_RUNTIME = re.compile(
    r"(?:(?P<project>[\w.-]{1,64})[ \t]+)?(?:requires?|needs?|要求|需要)[ \t]+Python[ \t]+"
    r"(?P<version>\d{1,2}\.\d{1,3})(?:\+|[ \t]*(?:版本)?或(?:以上|更高))(?:[ \t]*版本)?[。.]?", re.I)


_FIELD = re.compile(r"(type|values|类型|取值|可选值)\s*[:：]\s*\x60([^\x60]{1,256})\x60\\?", re.I)
_ATOM = re.compile(r"string|number|boolean|true|false|null|undefined|-?\d+(?:\.\d+)?|'[^'\\|]*'|\"[^\"\\|]*\"")


_GIT_REF = re.compile(
    r"""(?:\bgit\+(?:https?|ssh)://[^\s"'@]+(?:@[^\s"'@]+)?@|"""
    r"""\bgit\s*=\s*["'](?:https?|ssh)://[^\s"']+["']\s*,\s*rev\s*=\s*["'])"""
    r"""[0-9a-fA-F]{4,39}(?=["'#\s,]|$)""")


_PY_TAB = re.compile(r"""(?:/{3,} tab\s*\|\s*|={3,}\s*["'])Python (\d\.\d{1,3})\+?["']?""")
_PY_OUTPUT = re.compile(r"platform [\w.-]+ -- Python (\d\.\d{1,3})\.\d+, pytest-\d")
_PY_VARIANT = re.compile(r"(?:For Python|针对 Python|对于 Python) (\d\.\d{1,3})[，,].{0,80}"
                         r"(?:example|variant|instead|示例|替代)", re.I)
_PY_SYNTAX = re.compile(r"\x60[^\x60]{1,96}\x60 (?:in|on) Python (\d\.\d{1,3})\+")


def _python_examples(lines, start, end, kind):
    for i in range(start, end):
        line = lines[i].strip()
        if len(line) > 512 or "Python " not in line:
            continue
        if kind == "literal":
            if match := _PY_OUTPUT.match(line):
                yield i + 1, match[1], "test_output"
        elif match := _PY_TAB.fullmatch(line):
            yield i + 1, match[1], "tab"
        elif match := _PY_VARIANT.match(line):
            yield i + 1, match[1], "variant"
        elif match := _PY_SYNTAX.search(line):
            yield i + 1, match[1], "syntax"


def _git_examples(lines, start, end):
    """Index positions only, including complete fences inside extension blocks."""
    fence, active, pending = "", False, []
    remaining = 65  # One extra coordinate makes truncation visible to the planner.
    for i in range(start, end):
        row = lines[i].strip()
        if not fence:
            if opener := re.fullmatch(r"(`{3,}|~{3,})\s*([\w-]*)", row):
                fence = opener[1]
                active = opener[2].lower() in ("toml", "requirements", "requirements-txt")
        elif len(row) >= len(fence) and not row.strip(fence[0]):
            yield from pending
            remaining -= len(pending)
            if not remaining:
                return
            fence, pending = "", []
        elif active and len(pending) < remaining and _GIT_REF.search(row.partition("#")[0]):
            pending.append(i + 1)


def _canonical_atom(atom):
    if atom.startswith('"'):
        return "'" + atom[1:-1] + "'"
    if atom[0] in "-0123456789":
        whole, _, fraction = atom.lstrip("-").partition(".")
        number = ((whole.lstrip("0") or "0") + "." + fraction.rstrip("0")).rstrip(".")
        return "-" + number if atom.startswith("-") and number != "0" else number
    return atom


def _parameter_fields(body):
    """Require the whole paragraph to consist of labelled, inline-code fields."""
    if len(body) > 768 or "\x60" not in body or body.count("\n") > 2:
        return
    fields = {}
    default = False
    for index, row in enumerate(body.split("\n")):
        if not (match := _FIELD.fullmatch(row.strip())):
            if default or not re.fullmatch(r"(?:default|默认值?)\s*[:：]\s*\x60[^\x60]+\x60\\?", row.strip(), re.I):
                return
            default = True
            continue
        key = "type" if match[1].casefold() in ("type", "类型") else "values"
        if key in fields:
            return
        fields[key] = index, match[2]
    if "type" in fields:
        return fields


def _range_mismatch(rows):
    """Compare explicit unions only. A narrower list of values is legitimate."""
    if "values" not in rows:
        return
    fields = {}
    for key, (index, text) in rows.items():
        atoms = {atom.strip() for atom in text.split("|")}
        if not all(_ATOM.fullmatch(atom) for atom in atoms):
            return
        fields[key] = index, {_canonical_atom(atom) for atom in atoms}
    at, allowed = fields["type"]
    other, values = fields["values"]
    if "boolean" in allowed:
        allowed.update(("true", "false"))
    if "boolean" in values:
        values.update(("true", "false"))
        values.remove("boolean")
    for atom in values - allowed:
        if atom[0] in "'\"" and "string" in allowed:
            continue
        if atom[0] in "-0123456789" and "number" in allowed:
            continue
        return [at, other]


_NODE_ENGINE = r"Node(?:\.js)?"
_NODE_PROJECT = r"(?P<project>(?:@[\w.-]{1,64}/)?[\w.-]{1,128})"
_NODE_VERSION = r"v?(?P<version>[1-9][0-9]{0,2})"
_NODE_DIRECT = r"(?:" + _NODE_PROJECT + r"\s+)?(?:(?:requires?|needs?)\s+|(?:需要|要求)\s*)" + _NODE_ENGINE + r"\s+"
_NODE_REQUIREMENTS = (
    re.compile(_NODE_DIRECT + r"(?:>=|at least|至少)\s*" + _NODE_VERSION + r"[。.]?", re.I),
    re.compile(_NODE_DIRECT + _NODE_VERSION + r"(?:\+|\s*(?:或以上版本|or later))[。.]?", re.I),
    re.compile(r"(?:The )?current version of " + _NODE_PROJECT
               + r" is (?:fully )?supported on (?:Long Term Support|LTS) versions of " + _NODE_ENGINE
               + r", and requires at least (?:" + _NODE_ENGINE + r" )?" + _NODE_VERSION + r"\.?", re.I),
    re.compile(r"当前版本的\s*" + _NODE_PROJECT + r"\s*在\s*LTS\s*版本的\s*Node\.js\s*上(?:完全)?支持。"
               r"(?:并且)?至少需要\s*" + _NODE_VERSION + r"。?", re.I),
)


def _python_requirement_item(body):
    match = re.fullmatch(r" {0,3}[-*+][ \t]+Python[ \t]+(?:(\d{1,2}\.\d{1,3})\+|"
                         r"\((\d{1,2}\.\d{1,3}(?:, *\d{1,2}\.\d{1,3}){1,15})\))[ \t]*", body)
    if not match:
        return
    if match[1]:
        return match[1], False
    values = match[2].split(",")
    versions = [tuple(map(int, v.split("."))) for v in values]
    if versions == sorted(set(versions)):
        return values[0], True


def _node_requirement(body):
    if len(body) > 512 or "node" not in body.lower():
        return None
    first, _, note = body.partition("\n")
    if note and not re.fullmatch(r"\([^()\n]*\)|（[^（）\n]*）", note):
        return None
    for pattern in _NODE_REQUIREMENTS:
        if match := pattern.fullmatch(first):
            return [match["version"], (match["project"] or "").casefold()]


def _prose(body, kind, detail):
    if kind == "mixed" or (kind in {"quote", "step", "warning"} and detail is not None):
        return detail
    if kind == "heading" and "<" in body:
        return markup.visible(body)[0]
    return body


def _scopes(lines, parts, refs):
    """Bind claims to local context, including conditions and sequence, without storing prose.

    A parent's introduction applies to its children. A change to a sibling section does
    not invalidate this section. Blank line shifts alone keep semantic evidence usable.
    """
    local = {-1: hashlib.sha256()}
    fields = {-1: {}}
    titles = {-1: ""}
    section = -1
    last, ordinal, parsed = {}, {}, {}
    for start, end, kind, detail in parts:
        if kind == "heading":
            section = start
            local[section] = hashlib.sha256()
            last.clear()
        body = "\n".join(lines[start:end])
        if kind == "heading":
            titles[section] = body
            fields[section] = {} if not re.search(r"[\[<`{]", body) else None
        elif (group := fields[section]) is not None:
            field = markup.scalar_field(body) if kind == "paragraph" and end == start + 1 else None
            if field and field[0] not in group:
                group[field[0]] = field[1]
            else:
                fields[section] = None
        # Identical statements may describe different cases. A line number can later
        # belong to the wrong occurrence. Only duplicate units need a discriminator.
        key = kind, body
        if key in last:
            ordinal[start] = ordinal.setdefault(last[key], 1) + 1
        last[key] = start
        digest = local[section]
        digest.update(kind.encode())
        digest.update(b"\0")
        digest.update(body.encode())
        digest.update(b"\0")
        if refs and "[" in body and kind not in _INERT and kind != "destination":
            # A reference label can be defined after its use, even in a sibling section.
            # Include only the actual destinations consumed by this section.
            parsed[start] = markup.inline_facts(body, _prose(body, kind, detail), refs)
            for pos, link in parsed[start][1]:
                if link["syntax"] == "reference" and link["role"] != "unresolved":
                    digest.update(f"ref:{pos}\0{link['raw']}\0".encode())
    shapes = {n: hashlib.sha256(repr((titles[n], list(group.values()))).encode()).hexdigest()[:24]
              for n, group in fields.items() if group and len(group) >= 2}
    return {n: h.hexdigest()[:24] for n, h in local.items()}, ordinal, parsed, shapes


_CALL_FORM = re.compile(r"(?<![`\\])`([a-zA-Z_]\w{0,63})?\.([a-zA-Z_]\w{1,63})"
                        r"(?:<[a-zA-Z_]\w{0,63}>\(\)|\(([a-zA-Z_]\w{0,63})\))`(?!`)")


def _facts(path, digest, content):
    lines = content.splitlines()
    generic = {m[2] for m in _CALL_FORM.finditer(content) if not m[3]} if ">()" in content else set()
    yield {"file": path, "line": 1, "kind": "doc.file", "detail": {"hash": digest, "lines": len(lines)}}
    parts = list(blocks.parts(lines))
    refs, anchors, stack, counters = {}, set(), [], {}
    for _, _, kind, detail in parts:
        if kind == "destination":
            refs.setdefault(detail[0], detail[1])
    contexts, ordinal, parsed, shapes = _scopes(lines, parts, refs)
    heading_path = []
    option = None
    history_level = None
    dependency_list = False
    requirements = False
    scopes = []
    lead = None
    pending_limits = {} if claims.EXEMPT_CUE.search(content) else None
    section = -1
    for start, end, kind, detail in parts:
        body = "\n".join(lines[start:end])
        fingerprint = hashlib.sha256(body.encode()).hexdigest()[:24]
        unit = {"end": end, "type": kind, "content": fingerprint}
        if history_level is None and kind in ("paragraph", "continuation", "item", "literal", "step") and "Python " in body:
            examples = []
            for entry in _python_examples(lines, start, end, kind):
                examples.append(entry)
                if len(examples) == 17:
                    break
            if examples:
                unit["python_examples"] = examples
        if (kind in ("literal", "opaque") and history_level is None and "git" in body
                and ("git+" in body or "rev" in body)
                and (kind == "literal" or body.lstrip().startswith(("{{", "{%", ":::")))):
            if pins := list(_git_examples(lines, start, end)):
                unit["short_git_refs"] = pins
        # API indexes often list bare class names. This is a lookup hint only.
        if kind == "item" and len(body) <= 140 and (
                item := re.fullmatch(r"\s*[-+*]\s+([^\W\d]\w*(?:\.[^\W\d]\w*)*)\s*", body)):
            identifier = item[1]
            if "." in identifier or "_" in identifier or any(c.isupper() for c in identifier[1:]):
                unit["identifier"] = identifier
        if kind == "heading":
            section = start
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
                heading_path.pop()
                scopes.pop()
            stack.append((level, anchor, contexts[start]))
            heading_path.append((level, fingerprint, anchor))
            example, parent, conditions = scopes[-1] if scopes else (None, None, ())
            if re.fullmatch(r"示例|例子|举例|假设|examples?|sample", title.strip(), re.I):
                example = start + 1
            if condition := claims.premise(lines[start], start + 1, title):
                conditions = (*conditions, condition)
            scopes.append((example, claims.heading_actor(title, lines[start], start + 1, parent), conditions))
            if history_level is None or level <= history_level:
                history_level = level if re.match(
                    r"(?:history|changelog|release notes|previous versions)\b|历史|发布记录|更新日志", title, re.I) else None
            requirements = not example and history_level is None and title.casefold() in {
                "requirements", "system requirements", "python requirements", "环境要求", "运行要求", "系统要求"}
            dependency_list = not example and history_level is None and title.casefold() in {
                "dependencies", "required dependencies", "direct dependencies", "依赖", "依赖项", "直接依赖"}
            label = title.strip("\x60")
            option = label if not example and re.fullmatch(r"[a-zA-Z]\w{2,63}", label) else None
            unit.update(title=title[:256], level=level)
        elif option and kind in {"paragraph", "warning"} and _OPTION_SUBJECT.match(body):
            # Preserve only the nearest heading, never a resolved pronoun binding.
            unit["option_subject"] = option
        if kind == "item" and (key := re.match(
                r" {0,3}[-*+][ \t]+(\*\*|__|)\x60([a-zA-Z]\w{1,63})\x60\1[ \t]*[:：]", body)):
            unit["option_key"] = key[2]
        if option and kind == "item" and (field := re.match(
                r" {0,3}[-*+][ \t]+\x60([a-zA-Z]\w{1,63}(?:\.[a-zA-Z]\w{1,63}){1,4})\x60(?=\s|$|[:：])", body)):
            if field[1].startswith(option + "."):
                unit["option_path"] = field[1]
        if dependency_list and kind == "item" and (package := re.match(
                r" {0,3}[-*+]\s+\x60([a-zA-Z0-9][a-zA-Z0-9._-]{0,63})\x60(?=\s|$|[:：])", body)):
            unit["package"] = re.sub(r"[-_.]+", "-", package[1].lower())
        if requirements and kind == "item" and (entry := _python_requirement_item(body)):
            unit["runtime"] = [entry[0], ""]
            if entry[1]:
                unit["runtime_list"] = True
        if kind == "paragraph" and history_level is None and (not scopes or not scopes[-1][0]):
            if fields := _parameter_fields(body):
                if fields["type"][0] == 0:
                    unit["type_fields"] = True
                if mismatch := _range_mismatch(fields):
                    unit["range_mismatch"] = mismatch
            if runtime := _RUNTIME.fullmatch(body):
                unit["runtime"] = [runtime["version"], (runtime["project"] or "").casefold()]
            elif node := _node_requirement(body):
                unit["runtime"] = node
                unit["runtime_name"] = "Node.js"
        if kind == "heading" and (history_level is not None or example):
            unit["section_role"] = "history" if history_level is not None else "example"
        unit["section"] = stack[-1][1] if stack else ""
        # A moved paragraph may still belong to the same section. The same words
        # under a different heading are not sufficient to reuse a semantic decision.
        identity = repr((kind, contexts[-1], stack, fingerprint))
        if start in ordinal:
            identity += f":occurrence:{ordinal[start]}"
        unit["hash"] = hashlib.sha256(identity.encode()).hexdigest()[:24]
        if kind == "paragraph" and section in shapes:
            # Preserve the preamble, ancestors, heading, labels, units, order,
            # and this whole field. Only the other numeric slots may vary.
            shared = (contexts[-1], stack[:-1], stack[-1][:2]) if stack else ()
            field = repr(("field-v1", shared, shapes[section], fingerprint))
            unit["field_hash"] = hashlib.sha256(field.encode()).hexdigest()[:24]
        previous, lead = lead, None
        if kind not in _INERT and kind != "destination":
            prose = _prose(body, kind, detail)
            visible, links, spans = (parsed[start] if start in parsed else markup.inline_facts(body, prose, refs))
            # A type argument is not a runtime argument. Retain the callable and
            # relative position only, including in quoted notes without mentions.
            if (generic and kind in ("paragraph", "quote", "heading", "item", "warning") and "`" in body
                    and len(body) <= 2048 and history_level is None and not (scopes and scopes[-1][0])):
                calls = [[m[1] or "", m[2], m[3] or "", n] for n, text in enumerate(body.splitlines())
                         for m in _CALL_FORM.finditer(text) if m[2] in generic]
                if calls:
                    unit["call_forms"] = calls[:8]
            if spans is None or spans:
                unit["prose_spans"] = spans
            if spans is not None and kind in ("paragraph", "continuation", "warning"):
                example, actor, conditions = scopes[-1] if scopes else (None, None, ())
                intro, offset = None, 0
                if spans or kind != "paragraph":
                    propositions = [] if example else claims.marked_conditions(body, spans, kind == "warning")
                else:
                    if quantity := claims.quantity(body):
                        unit["quantity"] = quantity
                    intro = claims.premise(lines[start], start + 1) if not example else None
                    if intro:
                        offset = len(lines[start]) + 1
                        if end == start + 1:
                            lead = intro
                    propositions = [] if lead else claims.propositions(body, example, actor, offset)
                if propositions:
                    unit["propositions"] = propositions
                    if kind == "paragraph" and (candidate := intro or previous):
                        lead = claims.attach_lead(propositions, body, offset, candidate)
                    if conditions and not example:
                        unit["premises"] = conditions
                    if heading_path:
                        unit["heading_scope"] = hashlib.sha256(repr(heading_path).encode()).hexdigest()[:24]
        if pending_limits is not None:
            claims.track_limits(pending_limits, unit.get("propositions"), body, start + 1)
        yield {"file": path, "line": start + 1, "kind": "doc.unit", "detail": unit}
        if kind == "paragraph" and "{*" in body:
            for n in range(start, end):
                if len(lines[n]) <= 768 and (match := _INCLUDE.fullmatch(lines[n])):
                    include = {"role": "embed", "syntax": "include", "raw": match[1], "column": match.start(1) + 1}
                    if match[2]:
                        include["selected_lines"] = match[2]
                    if match[3]:
                        include["highlight"] = match[3]
                    yield {"file": path, "line": n + 1, "kind": "doc.link", "detail": include}
        if kind in _INERT:
            continue
        # A quoted heading is addressable, but must not start a new document
        # section or change the authority of the paragraphs that follow it.
        if kind == "quote" and (heading := re.fullmatch(
                r" {0,3}>[ \t]{0,3}#{1,6}[ \t]+([^<>\n]+)", lines[start])):
            anchor = markup.slug(re.sub(r"\s+#+$", "", heading[1]))
            if anchor:
                yield {"file": path, "line": start + 1, "kind": "doc.anchor", "detail": {"name": anchor}}
        if kind == "table" and detail:
            yield {"file": path, "line": start + 1, "kind": "doc.definition", "detail": detail}
        if kind == "destination":
            yield {"file": path, "line": end, "kind": "doc.link",
                   "detail": {"syntax": "reference", "role": "destination", "raw": detail[1],
                              "column": detail[2] + 1}}
            continue
        body = prose
        if "<" in visible:
            previous, line = 0, start + 1
            for offset, name in markup.anchors(visible, refs):
                line += visible.count("\n", previous, offset)
                previous = offset
                yield {"file": path, "line": line, "kind": "doc.anchor", "detail": {"name": name}}
        if kind not in ("quote", "continuation", "heading", "table", "mixed"):
            for line, text in enumerate(body.split("\n"), start + 1):
                for fact, data in markup.concepts(text):
                    yield {"file": path, "line": line, "kind": "doc." + fact, "detail": data}
        previous, line, line_start = 0, start + 1, 0
        for offset, ref in links:
            if (kind == "heading" and ref["syntax"] == "wiki" and ref["raw"].isidentifier()
                    and title.strip() == "[[" + ref["raw"] + "]]"):
                ref["notation"] = True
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
    cached = request.get("arch4docs_cache")
    updates = {}
    for path in request["files"]:
        fragment = {"files": [path]}
        try:
            src = (root / path).resolve()
            src.relative_to(root)
            if src != root / path:
                raise ValueError("linked source")
            raw = request["arch4docs_preview"].encode() if "arch4docs_preview" in request else src.read_bytes()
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
                                  "message": f"Arch4Docs could not verify document ({exc}); preserve original."}]
            updates[path] = [None, 0, fragment]
    if cached is not None:
        return {"arch4docs_cache_updates": updates}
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
