"""Match public JSDoc contracts and option requirements to manual sections."""
import re


_NOTE = re.compile(r"\s*(?:\*\s*)?(?:Note|Warning|Caution|Important|注意|警告|重要)\s*[:：]\s*(.+)", re.I)
_ALERT = re.compile(r"\[!(?:NOTE|WARNING|CAUTION|IMPORTANT)\]", re.I)
_PROPERTY = re.compile(r"\s*(?:(?:public|readonly|static)\s+){0,3}([a-zA-Z]\w{1,63})\??\s*:")
_TYPED_HEADING = re.compile(r"`([a-zA-Z]\w{1,63})`\s+\((Number|String|Boolean|Object|Array)\)")
_MEMBER = re.compile(r"\s*(?:public\s+)?(?:(?:get|set|readonly)\s+)?([a-zA-Z_]\w{1,79})\s*(?:\??:|\()")
_TAG = re.compile(r"\s*(?:\*\s*)?@returns?\s+(.{1,480})")
_DECL = re.compile(r"\s*(?:(?:public|static|export|default|async|function)\s+){0,5}"
                   r"([a-zA-Z]\w{1,63})\s*(?:<[^;{}()]{1,180}>)?\s*\(")
_TITLE = re.compile(r"\.?([a-zA-Z]\w{1,63})(?:\([^()]{0,180}\))?")
_PREFIX = re.compile(r"^(?:returns?\s+|返回\s*)", re.I)
_EXPORT = re.compile(r"export\s+(?:default\s+)?(?:declare\s+)?(?:async\s+)?function\s+([a-zA-Z]\w{1,63})\s*[(<]")
_CONDITION = re.compile(r"\b(?:except|unless|only|never|rejects?|throws?|errors?|aborts?|stops?|skips?|"
                        r"fails?|cancelled|canceled|otherwise|instead)\b|仅|失败|中止|停止|除非|抛出|取消|否则", re.I)


_REQUIRES = re.compile(r"\b(?:requires?|must|needs?)\b|必须|需要", re.I)
_NEGATIVE = re.compile(r"\b(?:not|no|never|without|doesn['’]t)\b|无需|不必|不需要", re.I)
_CODE = re.compile(r"`([a-zA-Z]\w{1,63})`")
_CALLED = re.compile(r"`([a-zA-Z]\w{1,63})\(\)`")
_ACCESS = re.compile(r"`([a-zA-Z]\w{1,63})(?:\.\w{1,64}){1,3}`")


_OPTIONS = re.compile(r"`[a-zA-Z]\w{1,63}`(?:\s*(?:,|、|和|或|\band\b|\bor\b)\s*"
                      r"(?:(?:and|or)\s+)?`[a-zA-Z]\w{1,63}`){0,7}\s*(?:\boptions?\b|选项)")
_ORDER = {"return_contract": 0, "property_note": 1, "option_requirement": 2, "function_options": 3}


def _record(rows, path, line, key, text, kind, limits):
    if len(rows) == 24:
        # A large option edit must not displace a return annotation.
        last = max(range(len(rows)), key=lambda i: _ORDER[rows[i][-1]])
        displaced = rows[last][-1]
        if _ORDER[displaced] <= _ORDER[kind]:
            limits.add(kind + "_budget")
            return
        limits.add(displaced + "_budget")
        rows.pop(last)
    rows.append((path, line, key, text, kind))


def requirement(rows, path, line, text, limits):
    """A changed option comment explicitly names both a caller and another option's members."""
    if (not path.endswith((".ts", ".tsx")) or path.endswith((".test-d.ts", ".spec-d.ts"))
            or len(text) > 1024 or text.count("`") < 6 or not _REQUIRES.search(text) or _NEGATIVE.search(text)
            or any(tag in text for tag in ("@example", "```", "~~~", "*/", "/*"))):
        return
    callers = frozenset(_CALLED.findall(text))
    owners = set(_CODE.findall(text)) & set(_ACCESS.findall(text))
    if callers and len(owners) == 1:
        _record(rows, path, line, (owners.pop(), callers), text, "option_requirement", limits)


def function_options(rows, path, line, text, limits):
    if (not path.endswith((".ts", ".tsx", ".js", ".mjs")) or path.endswith((".test-d.ts", ".spec-d.ts"))
            or len(text) > 1024 or "`" not in text or ("option" not in text and "选项" not in text)
            or text.lstrip(" *\t").startswith(("@", "/", "#", "throw ", "const ", "let ", "var ", "return "))
            or any(t in text for t in ("```", "~~~", "*/"))):
        return
    keys = frozenset(k for match in _OPTIONS.finditer(text) for k in _CODE.findall(match[0]))
    if keys:
        _record(rows, path, line, keys, text, "function_options", limits)


def _key(text):
    return _PREFIX.sub("", " ".join(text.split())).rstrip(".。")


def observe(rows, path, line, before, after, limits):
    if (not path.endswith((".js", ".mjs", ".cjs", ".ts", ".tsx"))
            or path.endswith((".test-d.ts", ".spec-d.ts")) or max(len(before), len(after)) > 1024):
        return
    if "@return" in after:
        kind, tag, normalize = "return_contract", _TAG, _key
    elif ":" in after or "：" in after:
        kind, tag, normalize = "property_note", _NOTE, str.strip
    else:
        return
    old, new = tag.fullmatch(before), tag.fullmatch(after)
    if not old or not new:
        return
    key, updated = normalize(old[1]), normalize(new[1])
    if len(key) < 16 or key == updated or not updated:
        return
    _record(rows, path, line, key, after, kind, limits)


def _member(lines, line, after, kind):
    if not 0 < line < len(lines) or lines[line - 1] != after or "@private" in after or "@internal" in after:
        return
    lookback = 64 if kind == "property_prose" else 32
    for index in range(line - 2, max(-1, line - lookback - 2), -1):
        prior = lines[index]
        if "*/" in prior or "@private" in prior or "@internal" in prior:
            return
        if kind not in ("return_contract", "property_prose") and any(t in prior for t in ("@example", "```", "~~~")):
            return
        if prior.strip().startswith("/**"):
            break
    else:
        return
    if kind == "property_prose":
        # An alert or a note can resume prose after a completed fenced example.
        prior_lines = lines[index:line - 1]
        if any("@example" in s or "```" in s or "~~~" in s for s in prior_lines):
            fences = [s.lstrip(" *\t") for s in prior_lines if "```" in s]
            after_note = (any(s.strip().startswith("**Note:** ") for s in prior_lines[-2:])
                          and sum("@example" in s for s in prior_lines) == 1)
            if ((not _ALERT.fullmatch(prior_lines[-1].lstrip(" *>\t")) and not after_note) or len(fences) != 2
                    or not fences[0].startswith("```") or fences[1] != "```" or "~~~" in "".join(prior_lines)):
                return
    for i in range(line, min(line + 48, len(lines) - 1)):
        if lines[i].strip() == "*/":
            if kind == "grouped_condition":
                declaration = re.fullmatch(r"export (?:type (\w+) =|interface (\w+))\s*\{\s*", lines[i + 1])
                if declaration:
                    return declaration[1] or declaration[2], i + 2
                return
            if kind == "property_prose" and (symbol := re.match(
                    r"export const ([a-zA-Z]\w{1,63}):\s*unique symbol;", lines[i + 1][:512])):
                return symbol[1], i + 2
            if kind == "function_options" or (kind == "property_prose" and lines[i + 1].lstrip().startswith("export ")):
                match = re.match(r"\s*export\s+(?:default\s+)?(?:async\s+)?function\s+([a-zA-Z]\w{1,63})\s*[(<]",
                                 lines[i + 1][:512])
                return (match[1], i + 2) if match else None
            pattern = _DECL if kind == "return_contract" else _PROPERTY
            if kind == "deprecation":
                pattern = _MEMBER
            match = pattern.match(lines[i + 1][:512])
            if match and match[1] not in {"if", "for", "while", "switch", "catch", "constructor"}:
                return match[1], i + 2
            return
        if any(s in lines[i] for s in ("/*", "*/", "@private", "@internal")):
            return


def grouped_condition(rows, path, line, text, limits):
    """Preserve A and (B or C) as a review cue, not a truth table for the program."""
    if (not path.endswith((".ts", ".tsx")) or path.endswith((".test-d.ts", ".spec-d.ts"))
            or len(text) > 1024 or text.count("`") < 6):
        return
    for sentence in re.split(r"(?<=[.!?。！？])\s*", text.strip(" *\t")):
        keys = _CODE.findall(sentence)
        if len(keys) != 3 or len(set(keys)) != 3 or sentence.count("`") != 6:
            continue
        if (_NEGATIVE.search(sentence) or re.search(
                r"\b(?:unless|except|otherwise|neither|nor)\b|n['’]t\b|不|除非|否则|[?？]", sentence, re.I)):
            continue
        pieces = _CODE.split(sentence)[::2]
        operators = [re.findall(r"\b(?:and|or|either)\b|并且|或者|且|或", part.lower()) for part in pieces]
        english = (operators == [[], ["and", "either"], ["or"], []]
                   and re.search(r"\bonly (?:if|when)\b", pieces[0], re.I))
        chinese = (not operators[0] and not operators[3] and operators[1] in (["并且"], ["且"])
                   and operators[2] in (["或者"], ["或"]) and "仅当" in pieces[0]
                   and pieces[1].rstrip().endswith(("（", "(")) and re.search(r"[）)]", pieces[3]))
        if not english and not chinese:
            continue
        if len(rows) >= 8:
            limits.add("condition_budget")
            return
        rows.append((path, line, text, sentence, keys))


def _object_fields(block):
    if (len(block) < 7 or not re.fullmatch(r"```(?:ts|js|json|javascript|typescript)?", block[0].strip())
            or block[1].strip() != "{" or block[-2].strip() != "}" or block[-1].strip() != "```"):
        return {}
    fields = {}
    for n, row in enumerate(block[2:-2], 2):
        if row.count("{") != row.count("}") or "/*" in row or "`" in row:
            return {}
        if key := re.match(r'^\s*("?)([a-zA-Z]\w{1,63})\1\s*:', row):
            if key[2] in fields:
                return {}
            fields[key[2]] = n
    return fields


def grouped_reviews(rows, facts, read, files, public, limits):
    if not rows:
        return
    pages = {}
    for path, line, text, sentence, keys in rows:
        if path not in files:
            if len(files) >= 4:
                limits.add("condition_budget")
                continue
            files[path] = read(path).decode("utf-8-sig", "replace").splitlines()
        source = files[path]
        if not source:
            limits.add("condition_unverified")
            continue
        member = _member(source, line, text, "grouped_condition")
        if not member:
            continue
        name, declaration = member
        fields = set()
        comment = False
        for row in source[declaration:declaration + 128]:
            if comment or row.lstrip().startswith("/*"):
                comment = "*/" not in row
                continue
            if row.lstrip().startswith("}"):
                break
            if "{" in row and "}" not in row:
                break
            if key := _PROPERTY.match(row):
                fields.add(key[1])
        if not fields.issuperset(keys):
            continue
        section = name.removesuffix("Options").casefold()
        if not section:
            continue
        hits = []
        for fact in facts:
            d, page, start = fact["detail"], fact["file"], fact["line"]
            if (fact["kind"] != "doc.unit" or d["type"] != "literal" or d.get("section") != section
                    or d["end"] - start > 128 or not public(page)):
                continue
            if page not in pages:
                if len(pages) >= 4:
                    limits.add("condition_budget")
                    return
                pages[page] = read(page).decode("utf-8-sig", "replace").splitlines()
            lines = pages[page]
            if not lines:
                limits.add("condition_unverified")
                continue
            offsets = _object_fields(lines[start - 1:d["end"]])
            if not offsets.keys() >= set(keys):
                continue
            if hits:
                hits.clear()
                break
            nearby = []
            for row in lines[d["end"]:d["end"] + 16]:
                if row.lstrip().startswith(("#", "```", "~~~")):
                    break
                nearby.append(row.strip())
            if sentence in " ".join(nearby):
                hits.clear()
                break
            hits.append(dict(file=page, line=d["end"], action="review_grouped_condition",
                             target=path, target_line=line, edited_name=name, required_key=keys[0],
                             alternative_keys=keys[1:], field_lines=[start + offsets[k] for k in keys]))
        if len(hits) == 1:
            yield hits[0]


def deprecated_member(lines, line, text):
    if "*/" not in text:
        if member := _member(lines, line, text, "deprecation"):
            return member[0]


def _sentences(text):
    # Compare visible labels only. Link destinations have their own change checks.
    text = re.sub(r"(?<!!)\[([^\]\n]{1,128})\]\([^()\n]{1,512}\)", r"\1", text)
    text = " ".join(s.lstrip(" \t*>").removeprefix("- ") for s in text.splitlines()).replace("`", "").strip()
    return [" ".join(s.split()) for s in re.split(r"(?<=[.!?])\s+|(?<=[。！？])", text)
            if s and s.endswith((".", "?", "!", "。", "？", "！"))]


def property_change(rows, path, line, before, after, limits, size):
    if (not path.endswith(".ts") or path.endswith((".test-d.ts", ".spec-d.ts"))
            or max(len(before), len(after)) > 1024
            or after.lstrip(" *\t").startswith(("@", "/", "```", "~~~")) or _NOTE.fullmatch(after)):
        return
    intro = not before and size > 1 and after.rstrip().endswith((":", "："))
    if not path.endswith(".d.ts"):
        # Admit untagged prose additions only. The declaration and a matching
        # sentence from the same section must still be verified below.
        prose = re.match(r"^\s*(?:\*\s*)?[^\W\d_]", after) and (
            intro or after.rstrip().endswith((".", "。", "！", "？")))
        if before or not (prose or _CONDITION.search(after) and _CODE.search(after)):
            return
    if not intro and len(after.strip(" *\t")) < (8 if after.rstrip().endswith(("。", "？", "！")) else 24):
        return
    old, new = _sentences(before), _sentences(after)
    if not new and not intro:
        return
    if before and (not old or set(old) == set(new)):
        return
    if len(rows) >= 24:
        limits.add("property_prose_budget")
        return
    rows.append((path, line, before, after, size))


def _previous_sentences(lines, line):
    # The nearest paragraph may be represented as a table or a type in the manual.
    for text in reversed(lines[max(0, line - 9):line - 1]):
        if any(s in text for s in ("/*", "*/", "```", "~~~")) or text.lstrip(" *\t").startswith("@"):
            break
        if len(text) <= 1024:
            yield from _sentences(text.strip().removeprefix("**Note:** "))


def _inserted_sentences(lines, line, size, limits):
    result = {}
    if (size > 1 and lines[line - 1].endswith((":", "："))
            and any(s.strip() == "@example" for s in lines[line:min(line + 2, line + size - 1)])):
        return {lines[line - 1].strip().replace("`", ""): line}
    if size > 16:
        limits.add("property_prose_budget")
        return result
    remaining = 4096
    for at, text in enumerate(lines[line - 1:line - 1 + size], line):
        remaining -= len(text)
        if remaining < 0 or len(text) > 1024:
            limits.add("property_prose_budget")
            return {}
        if any(s in text for s in ("/*", "*/", "```", "~~~")) or text.lstrip(" *\t").startswith("@"):
            break
        for sentence in _sentences(text):
            # A reading suggestion alone does not describe behavior.
            if not sentence.casefold().startswith(("see also ", "另见", "参见")):
                result.setdefault(sentence, at)
    return result


def _state_reviews(changes, facts, locations, items, ignored, public, limits):
    # Two consecutive entries must share an option destination and link to sibling API states.
    for name, path, line, state, added, verbs in changes:
        api = {page for page, groups in locations.items() for (_, member, item), (rows, _, _) in groups.items()
               if not item and member == name and any(r[:2] == (path, line) for r in rows)}
        if len(api) != 1:
            continue
        manual, = api
        candidates = {key for key, names in items.items() if name in names and key[0] != manual}
        if len(candidates) > 256:
            limits.add("property_prose_budget")
            continue
        headings, entries = {}, {}
        for f in facts:
            d, page, at = f["detail"], f["file"], f["line"]
            if f["kind"] == "doc.unit" and (page, d["section"]) not in ignored:
                if page == manual and d["type"] == "heading":
                    headings[at] = d["title"].strip("`")
                elif (page, at) in candidates and d["type"] == "item" and d["end"] == at and public(page):
                    entries[page, at] = (d["section"], set(), set())
        for f in facts:
            key, d = (f["file"], f["line"]), f["detail"]
            if key not in entries:
                continue
            if f["kind"] == "doc.mention":
                entries[key][1].add(d["name"])
            elif f["kind"] == "doc.link" and d.get("status") == "resolved" and d.get("target_line"):
                entries[key][2].add((d["target"], d["target_line"]))
        for (page, at), (section, names, links) in entries.items():
            if not {state, name} <= names or not any(p == manual and headings.get(i) == state for p, i in links):
                continue
            for near in (at - 1, at + 1):
                peer = entries.get((page, near))
                if not peer or peer[0] != section or added in peer[1]:
                    continue
                shared = links & peer[2]
                if len(shared) != 1 or any(p == manual and headings.get(i) == state for p, i in shared):
                    continue
                for p, i in sorted(peer[2]):
                    title = headings.get(i, "") if p == manual else ""
                    prefix = state.rpartition(".")[0] + ".is"
                    if title == state or title not in peer[1] or not title.startswith(prefix):
                        continue
                    if title[len(prefix):].casefold() in verbs:
                        yield dict(file=page, line=near, action="review_property_state", edited_name=name,
                                   target=path, target_line=line, state=title, new_option=added)
                        break


def property_locations(rows, facts, read, files, public, limits, reviews):
    """Require both the property name and a shared sentence, including for inserted paragraphs."""
    if not rows:
        return {}
    wanted, states = {}, []
    for path, line, before, after, size in rows:
        if path not in files:
            if len(files) >= 4:
                limits.add("property_prose_budget")
                continue
            files[path] = read(path).decode("utf-8-sig", "replace").splitlines()
        lines = files[path]
        if not lines:
            limits.add("property_prose_unverified")
            continue
        member = _member(lines, line, after, "property_prose")
        if not member:
            continue
        name, declaration = member
        old, new = _sentences(before), _sentences(after)
        missing = [s for s in old if s not in new]
        if before:
            added = {s: n for s, n in _inserted_sentences(lines, line, size, limits).items() if s not in old}
        else:
            old = list(_previous_sentences(lines, line))
            added = _inserted_sentences(lines, line, size, limits)
        anchors = [s for s in (missing or old) if len(s) >= 32 or len(s) >= 16 and s.endswith(("。", "？", "！"))]
        if anchors and (missing or added):
            default = None
            if missing and re.fullmatch(r"\s*(?:readonly\s+)?\w+\??:\s*number;?\s*", lines[declaration - 1]):
                value = re.search(r"\bDefault: `([0-9]{1,12})`\.", before)
                if value and value[0] in after:
                    default = value[1]
            wanted.setdefault(name, {}).setdefault((path, declaration), []).append(
                (path, line, anchors, added, bool(missing), default))
            if missing and added:
                shared = set(re.findall(r"`(\w+\.is[A-Z]\w*)`", before)) & set(re.findall(r"`(\w+\.is[A-Z]\w*)`", after))
                extra = set(re.findall(r"`([a-zA-Z]\w+)`", after)) - set(re.findall(r"`([a-zA-Z]\w+)`", before))
                verbs = set(re.findall(r"\bis ([a-z]+ed)\b", after)) - set(re.findall(r"\bis ([a-z]+ed)\b", before))
                if len(shared) == len(extra) == 1 and verbs:
                    states.append((name, path, line, shared.pop(), extra.pop(), verbs))
    if not wanted:
        return {}
    headings, items, ignored, numeric = {}, {}, set(), {}
    for f in facts:
        page, d = f["file"], f["detail"]
        if f["kind"] == "doc.unit" and d.get("section_role"):
            ignored.add((page, d["section"]))
        if f["kind"] == "doc.unit" and d["type"] == "heading":
            title = _TITLE.fullmatch(d["title"].strip("`")) or _TYPED_HEADING.fullmatch(d["title"])
            if not title and re.fullmatch(r"\w+(?:\.\w+)+", d["title"].strip("`")):
                title = _TITLE.fullmatch(d["title"].strip("`").rsplit(".", 1)[1])
            if title and title[1] in wanted:
                headings[page, d["section"]] = title[1]
                if title.re is _TYPED_HEADING and title[2] == "Number" and not d.get("section_role") and public(page):
                    numeric.setdefault(title[1], []).append((page, d["section"]))
        elif f["kind"] == "doc.mention" and d["name"] in wanted:
            items.setdefault((page, f["line"]), set()).add(d["name"])
    locations = {}
    remaining = 256
    for f in facts:
        page, at, d = f["file"], f["line"], f["detail"]
        if f["kind"] != "doc.unit" or d["type"] not in ("paragraph", "warning", "quote", "item"):
            continue
        section = page, d["section"]
        names = [(headings.get(section), 0)]
        if d["type"] == "item":
            names.extend((name, at) for name in sorted(items.get((page, at), ())) if name != headings.get(section))
        for name, item in names:
            if not name or section in ignored or not public(page):
                continue
            prefix = manual_prefix(page)
            candidates = [rows for (path, _), rows in wanted[name].items()
                          if not prefix or path.startswith(prefix + "/")]
            if len(candidates) != 1:
                continue
            if not remaining:
                limits.add("property_prose_budget")
                return locations
            remaining -= 1
            key = (section, name, item)
            unique_number = not item and numeric.get(name) == [section]
            locations.setdefault(page, {}).setdefault(key, (candidates[0], [], unique_number))[1].append((at, d["end"]))
    reviews.extend(_state_reviews(states, facts, locations, items, ignored, public, limits))
    return locations


def _phrases(sentence):
    words = re.findall(r"\w+", sentence.casefold())
    for i in range(len(words) - 4):
        group = tuple(words[i:i + 5])
        if sum(len(w) >= 5 for w in group) >= 2:
            yield group


def _former_wording(anchors, added, matches):
    """A numeric default alone is weak. Require a distinctive phrase lost in the edit."""
    new = {group for s in added for group in _phrases(s)}
    old = {group for s in anchors for group in _phrases(s)} - new
    hits = [s for s in matches if any(group in old for group in _phrases(s))]
    return hits[0] if len(hits) == 1 else None


def property_evidence(page, lines, locations, edits, limits):
    candidates, occurrences = [], {}
    for (_, name, item), (rows, spans, numeric) in locations.items():
        matches, revisions, defaults = {}, [], []
        for start, end in spans:
            if end - start > 16:
                limits.add("property_prose_budget")
                continue
            raw = "\n".join(lines[start - 1:end])
            if len(raw) > 2048:
                limits.add("property_prose_budget")
                continue
            if item and not raw.lstrip(" \t-*+").startswith("`" + name + "`"):
                continue
            if not item and re.match(r"^\s*[-*+]\s+`[a-zA-Z]\w*`\s+[-–—]\s+", raw):
                if not raw.lstrip(" \t-*+").startswith("`" + name + "`"):
                    continue
            revisions.extend(i for i in range(start, end + 1) if (page, i) in edits and lines[i - 1].strip())
            if raw.lstrip().startswith("> [!") and "\n" in raw:
                start += 1
                raw = raw.partition("\n")[2]
            if numeric and (value := re.fullmatch(r"Default: `([0-9]{1,12})`\.?", raw.strip())):
                defaults.append(value[1])
            if raw.rstrip().endswith((":", "：")):
                matches.setdefault(raw.strip().replace("`", ""), start)
            for sentence in _sentences(raw):
                matches.setdefault(sentence, start)
        for path, line, anchors, added, replaced, default in rows:
            anchor = next((s for s in anchors if s in matches), None)
            if not anchor and default and defaults == [default]:
                anchor = _former_wording(anchors, added, matches)
            if not anchor:
                continue
            key = path, line, anchor
            occurrences[key] = occurrences.get(key, 0) + 1
            missing = tuple(sorted({n for s, n in added.items() if s not in matches}))
            if replaced or missing:
                at = matches[anchor]
                # Adding a paragraph can also give the former last line its first newline.
                revision = next((i for i in reversed(revisions) if at <= i <= at + (0 if replaced else 2)), None)
                candidates.append((at, (path, line, name, revision, missing), key, replaced))
    for at, info, key, replaced in candidates:
        # A repeated lead-in cannot identify which overload received a new condition.
        if replaced or occurrences[key] == 1:
            yield at, info


def manual_prefix(page):
    prefix = "" if page.startswith(("docs/", "doc/", "documentation/")) else page.rpartition("/")[0]
    return prefix.split("/docs/")[0].removesuffix("/docs")


def observe_export(exports, path, line, row, limits):
    if path.endswith((".test-d.ts", ".spec-d.ts")) or not (m := _EXPORT.match(row[1:513])):
        return
    if len(exports) >= 32:
        limits.add("export_budget")
    else:
        # A changed signature, moved declaration or overload is not a new function.
        key = path, m[1]
        exports[key] = line if row[0] == "+" and key not in exports else None


def _export_key(sentence):
    return re.sub(r"^A ", "a ", _key(sentence))


def _export_terms(lines, at, limits):
    if at >= 3 and lines[at - 2].startswith("// eslint-disable-next-line "):
        at -= 1
    if at < 3 or lines[at - 2].strip() != "*/":
        return {}
    terms = {}
    for index in range(at - 3, max(-1, at - 67), -1):
        raw = lines[index]
        if raw.strip() == "/**":
            return terms
        if len(raw) > 1024:
            limits.add("export_budget")
            return {}
        if "*/" in raw or "@private" in raw or "@internal" in raw:
            return {}
        text = raw.lstrip(" *\t")
        if text.startswith(("@example", "```", "~~~")):
            terms.clear()
            continue
        tag = re.fullmatch(r"@(?:returns?|throws?|exception)\s+(.+)", text)
        if tag or (not text.startswith("@") and _CONDITION.search(text)):
            for sentence in _sentences(tag[1] if tag else text):
                terms.setdefault(_export_key(sentence), index + 1)
    limits.add("export_budget")
    return {}


def export_locations(exports, facts, read, files, public, limits):
    """Bind new functions to a local manual with two established API headings."""
    if not exports or "export_budget" in limits:
        return {}
    result = {}
    remaining = 8
    for path in sorted({p for (p, _), at in exports.items() if at}):
        if path not in files:
            if len(files) >= 4:
                limits.add("export_budget")
                break
            files[path] = read(path).decode("utf-8-sig", "replace").splitlines()
        lines = files[path]
        if not lines:
            limits.add("export_unverified")
            continue
        functions = {}
        comment = False
        for at, raw in enumerate(lines, 1):
            if comment or raw.lstrip().startswith("/*"):
                comment = "*/" not in raw
                continue
            if m := _EXPORT.match(raw[:512]):
                functions[m[1]] = at if m[1] not in functions else None
        peers = {n for n, at in functions.items() if at and (path, n) not in exports}
        if len(peers) < 2:
            continue
        for page, entries in _headings(facts, peers, public, calls=True).items():
            if page.rpartition("/")[0] != path.rpartition("/")[0]:
                continue
            calls = {}
            for line, d in entries:
                title = d["title"].strip("`")
                if not d.get("section_role") and "(" in title and (m := _TITLE.fullmatch(title)):
                    calls.setdefault(m[1], []).append((line, d))
            anchors = [calls[n][0] for n in peers if len(calls.get(n, ())) == 1]
            if len(anchors) < 2 or len({d["level"] for _, d in anchors}) > 1:
                continue
            for name, at in functions.items():
                if not at or exports.get((path, name)) != at or len(calls.get(name, ())) > 1:
                    continue
                terms = _export_terms(lines, at, limits)
                if not terms:
                    continue
                heading = calls.get(name)
                line, section = heading[0] if heading else max(anchors, key=lambda a: a[0])
                if not remaining:
                    limits.add("export_budget")
                    return result
                remaining -= 1
                result.setdefault(page, []).append((line, section["section"] if heading else None,
                                                     path, at, name, terms))
    return result


def export_evidence(page, lines, rows, facts, limits):
    wanted = {section for _, section, *_ in rows if section is not None}
    found = {section: set() for section in wanted}
    if wanted:
        remaining = 256
        for f in facts:
            d = f["detail"]
            if (f["file"] != page or f["kind"] != "doc.unit" or d["section"] not in wanted
                    or d["type"] not in ("paragraph", "quote", "warning", "item")):
                continue
            remaining -= 1
            if remaining < 0 or d["end"] - f["line"] > 16:
                limits.add("export_budget")
                return
            raw = "\n".join(lines[f["line"] - 1:d["end"]])
            if len(raw) > 4096:
                limits.add("export_budget")
                return
            if raw.lstrip().startswith("> [!") and "\n" in raw:
                raw = raw.partition("\n")[2]
            found[d["section"]].update(_export_key(s) for s in _sentences(raw))
    for line, section, path, at, name, terms in rows:
        missing = tuple(sorted({i for s, i in terms.items() if s not in found.get(section, ())}))
        if missing:
            yield page, line, (path, at, name, section is None, missing), "export_contract"


def bind(rows, facts, read, public, limits, requirements, reviews, files):
    if not rows:
        return {}
    declarations, related, functions = {}, {}, {}
    for path, line, key, after, kind in sorted(rows, key=lambda row: _ORDER[row[-1]]):
        if path not in files:
            if len(files) >= 4:
                limits.add(kind + "_budget")
                continue
            files[path] = read(path).decode("utf-8-sig", "replace").splitlines()
        binding = _member(files[path], line, after, kind)
        member = binding[0] if binding else None
        if kind == "function_options":
            if member:
                functions.setdefault(member, []).append((path, line, key))
            elif not files[path]:
                limits.add("function_options_unverified")
        elif not member:
            limits.add(kind + "_unverified")
        elif kind == "option_requirement":
            owner, callers = key
            if owner != member:
                related.setdefault(owner, []).append((path, line, member, callers))
        else:
            declarations.setdefault(member, []).append((path, line, key, kind))
    if functions:
        reviews.extend(_missing_options(functions, facts, public, limits))
    if related:
        _bind_requirements(related, facts, public, requirements, limits)
    if not declarations:
        return {}
    sections = {}
    for fact in facts:
        d, page = fact["detail"], fact["file"]
        if fact["kind"] != "doc.unit" or d["type"] != "heading" or d.get("section_role"):
            continue
        title = _TITLE.fullmatch(d["title"].strip("`"))
        if not title or title[1] not in declarations or not public(page):
            continue
        prefix = manual_prefix(page)
        candidates = [row for row in declarations[title[1]] if not prefix or row[0].startswith(prefix + "/")]
        if len(candidates) == 1:
            sections[page, d["section"]] = candidates[0]
        elif candidates:
            limits.update(row[3] + "_unverified" for row in candidates)
    return sections


_QUALIFIED = re.compile(r"\(\s*([a-zA-Z]\w{0,63})\s*:\s*([a-zA-Z]\w{0,63})\.([A-Z]\w{0,63})\s*\)\s*=>")
_CALLBACK = re.compile(r"\s*([a-zA-Z]\w{0,63})\??\s*:\s*(?:[\w<>.]+\s*\|\s*)?\(?"
                       r"\(\s*([a-zA-Z]\w{0,63})\s*:\s*([A-Z]\w{0,63})\s*\)\s*=>")


def _callback_fields(facts, functions, public):
    # A callback argument belongs to the nearest function and parameter headings.
    stack = []
    page = None
    for fact in facts:
        d = fact["detail"]
        if page != fact["file"]:
            page = fact["file"]
            stack = []
        if fact["kind"] == "doc.unit" and d["type"] == "heading":
            while stack and stack[-1]["level"] >= d["level"]:
                stack.pop()
            stack.append(d)
        if (fact["kind"] != "doc.definition" or not d.get("literal") or d["name"].casefold() not in ("type", "类型")
                or "=>" not in d.get("value", "") or len(stack) < 2 or stack[-1].get("section_role")):
            continue
        title = stack[-2]["title"].strip("`")
        call = _TITLE.fullmatch(title)
        if not call or "(" not in title or call[1] not in functions or not public(page):
            continue
        parameter = stack[-1]["title"].strip("`")
        matches = _QUALIFIED.findall(d["value"])
        if len(matches) == 1 and parameter in re.findall(r"\w+", title.partition("(")[2]):
            yield page, fact["line"], call[1], parameter, matches[0]


def _callback_line(lines, at, function, parameter, arg, name):
    if not 0 < at <= len(lines):
        return
    header = lines[at - 1]
    decl = _DECL.match(header)
    if not decl or decl[1] != function or not header.startswith("export function "):
        return
    # Read only the first formal parameter. Do not cross a declaration boundary.
    first = header[decl.end():]
    if not first.strip() and at < len(lines):
        first = lines[at]
        at += 1
    match = _CALLBACK.match(first[:512])
    if match and match.groups() == (parameter, arg, name):
        return at


def callback_types(graph, facts, paths, edited, public, read, files, limits):
    """Compare qualified manual types with bare callback parameters in changed declarations."""
    paths = {p for p in paths if p.endswith(".d.ts") and not p.endswith((".test-d.ts", ".spec-d.ts"))}
    if not paths:
        return
    names = {f["detail"]["name"] for f in graph.facts if f["kind"] == "signature" and f["file"] in paths}
    if not names:
        return
    # Unchanged declarations can make the owner ambiguous too.
    signatures = {}
    for f in graph.facts:
        if (f["kind"] == "signature" and f["detail"]["name"] in names
                and f["file"].endswith(".d.ts") and not f["file"].endswith((".test-d.ts", ".spec-d.ts"))):
            signatures.setdefault(f["detail"]["name"], []).append(f)
    fields = _callback_fields(facts, signatures, public)
    for index, (page, line, function, parameter, binding) in enumerate(fields):
        if index >= 8:
            limits.add("callback_type_budget")
            return
        arg, namespace, name = binding
        prefix = manual_prefix(page)
        candidates = [f for f in signatures[function] if f["file"].rpartition("/")[0] in
                      (prefix, (prefix + "/src").lstrip("/"))]
        if len(candidates) != 1 or name not in candidates[0]["detail"]["types"]:
            continue
        signature, = candidates
        path = signature["file"]
        if path not in paths:
            continue
        exports = [s.line for s in graph.symbols if s.file == path and s.name == name]
        if len(exports) != 1:
            continue
        if path not in files:
            if len(files) >= 4:
                limits.add("callback_type_budget")
                return
            files[path] = read(path).decode("utf-8-sig", "replace").splitlines()
        if not files[path]:
            limits.add("callback_type_unverified")
            continue
        lines = files[path]
        at = _callback_line(lines, signature["line"], function, parameter, arg, name)
        if not at:
            continue
        if not 0 < exports[0] <= len(lines):
            continue
        start = exports[0]
        if not re.fullmatch(r"export interface " + name + r"\s*\{", lines[start - 1]):
            continue
        if any(re.search(r"\bnamespace\s+" + namespace + r"\b", row) for row in lines):
            continue
        end = next((n for n in range(start, len(lines)) if lines[n].startswith("}")), None)
        if end is None or not ((path, at) in edited or any((path, n) in edited for n in range(start, end + 2))):
            continue
        yield dict(file=page, line=line, action="review_callback_type", edited_name=function,
                   target=path, target_line=at, interface_line=start)


def _missing_options(functions, facts, public, limits):
    """Compare each documented call separately. An example is not a contract."""
    headings = _headings(facts, functions, public, calls=True)
    if not headings:
        return
    keys_by_section = _prose_mentions(facts, headings, set().union(
        *(options for rows in functions.values() for _, _, options in rows)))
    count = 0
    for page, entries in headings.items():
        calls, keys, stack = {}, set(), []
        for line, d in sorted(entries, key=lambda item: item[0]):
            while stack and stack[-1][0] >= d["level"]:
                stack.pop()
            skip = d.get("section_role") or (bool(stack) and stack[-1][1])
            stack.append((d["level"], bool(skip)))
            if skip:
                continue
            title = d["title"].strip("`")
            if title.isidentifier():
                keys.add(title)
            elif (call := _TITLE.fullmatch(title)) and call[1] in functions:
                calls.setdefault(call[1], []).append((line, d["section"]))
        if not calls or not keys:
            continue
        prefix = manual_prefix(page)
        for member, places in calls.items():
            sources = [(path, at, options & keys) for path, at, options in functions[member]
                       if (not prefix or path.startswith(prefix + "/")) and options & keys]
            if not sources:
                continue
            if len(places) != 1 or len({path for path, _, _ in sources}) > 1:
                limits.add("function_options_unverified")
                continue
            line, section = places[0]
            present = keys_by_section.get((page, section), set())
            for path, at, options in sources:
                missing = sorted(options - present)
                if not missing:
                    continue
                if count >= 8:
                    limits.add("function_options_budget")
                    return
                count += 1
                if len(missing) > 8:
                    limits.add("function_options_budget")
                yield dict(file=page, line=line, action="review_function_options", edited_name=member,
                           target=path, target_line=at, missing_keys=missing[:8])


def _prose_mentions(facts, pages, keys):
    # Only keep matching lines. Long code examples and unrelated paragraphs need no index.
    lines, mentions = {}, {}
    for f in facts:
        if f["kind"] != "doc.mention" or f["file"] not in pages:
            continue
        key = f["detail"]["name"]
        if key not in keys:
            if key.startswith("{") and key.endswith("}"):
                key = key[1:-1].strip()
            match = re.fullmatch(r"([a-zA-Z]\w{1,63})\s*[:=]\s*(?:true|false)", key)
            if not match or match[1] not in keys:
                continue
            key = match[1]
        lines.setdefault((f["file"], f["line"]), set()).add(key)
    if not lines:
        return mentions
    for f in facts:
        if f["kind"] != "doc.unit" or f["file"] not in pages:
            continue
        d = f["detail"]
        if d["type"] in {"paragraph", "warning", "quote", "item", "table"}:
            for line in range(f["line"], d["end"] + 1):
                if names := lines.get((f["file"], line)):
                    mentions.setdefault((f["file"], d["section"]), set()).update(names)
    return mentions


def _headings(facts, wanted, public, *, calls=False):
    pages = set()
    for f in facts:
        if f["kind"] != "doc.unit" or f["detail"]["type"] != "heading":
            continue
        title = f["detail"]["title"].strip("`")
        if calls:
            if "(" not in title or not (match := _TITLE.fullmatch(title)):
                continue
            title = match[1]
        if title in wanted and public(f["file"]):
            pages.add(f["file"])
    headings = {}
    if pages:
        for f in facts:
            if f["file"] in pages and f["kind"] == "doc.unit" and f["detail"]["type"] == "heading":
                headings.setdefault(f["file"], []).append((f["line"], f["detail"]))
    return headings


def _bind_requirements(related, facts, public, requirements, limits):
    headings = _headings(facts, related, public)
    for page, entries in headings.items():
        prefix = manual_prefix(page)
        stack, groups = [], {}
        for at, d in sorted(entries, key=lambda item: item[0]):
            while stack and stack[-1][0] >= d["level"]:
                stack.pop()
            title = d["title"].strip("`")
            caller = stack[-1][1] if stack else None
            skip = d.get("section_role") or (bool(stack) and stack[-1][2])
            if caller and not skip:
                # Share the set so sibling options after this heading count as well.
                peers = groups.setdefault((stack[-1][3], d["level"]), set())
                if title in related:
                    matches = [row[:3] for row in related[title] if caller in row[3]
                               and (not prefix or row[0].startswith(prefix + "/"))]
                    if len(matches) == 1:
                        requirements[page, d["section"]] = (*matches[0], peers)
                    elif matches:
                        limits.add("option_requirement_unverified")
                if title.isidentifier():
                    peers.add(title)
            call = _TITLE.fullmatch(title) if "(" in title else None
            stack.append((d["level"], call[1] if call else caller, bool(skip), at))


def missing_condition(source, member, peers):
    """Check each requirement independently. Naming the new option in a later sentence is insufficient."""
    for sentence in re.split(r"(?<=[.!?;])\s+|[。！？；]", source):
        modal = _REQUIRES.search(sentence)
        if not modal or _NEGATIVE.search(sentence):
            continue
        conditions = set(_CODE.findall(sentence[:modal.start()]))
        methods = set(_CODE.findall(sentence[modal.end():]))
        if len(conditions & peers) >= 2 and methods and member not in conditions:
            return True
    return False


def note_matches(source, key):
    lines = [line.strip().removeprefix(">").strip() for line in source.splitlines()]
    if lines and _ALERT.fullmatch(lines[0]):
        lines.pop(0)
    text = " ".join(lines)
    if label := _NOTE.fullmatch(text):
        text = label[1]
    return " ".join(text.split()) == " ".join(key.split())


def matches(text, key):
    # The first letter can change case after "Returns". Preserve case in identifiers.
    for sentence in re.split(r"(?<=[.!?])\s+|(?<=[。！？])", text):
        body = _key(sentence)
        if body and body[0].lower() == key[0].lower() and body[1:] == key[1:]:
            return True
    return False
