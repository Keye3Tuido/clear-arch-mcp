"""Match public error declarations and use sites to existing manual catalogs."""
import re


_CODE = r"[A-Z][A-Z0-9]{1,24}_(?:ERR|ERROR)_[A-Z0-9_]{2,80}"
_CLASS = r"[A-Z]\w{1,70}(?:Error|Exception)"
_DECLARE = re.compile(rf"(?:export class ({_CLASS}) extends \w+|class ({_CLASS})\(\w+\):"
                      rf"|\s*({_CODE})\s*:\s*\w*[Ee]rror\()")
_USE = re.compile(rf"\s*(?:(?:throw|raise)\s+(?:new\s+)?|(?:const|let) \w+\s*=\s*new\s+"
                  rf"|(?:this\.)?\w+\(new\s+)({_CODE}|{_CLASS})\(")
_PREFIX = re.compile(r"[a-z][a-z0-9]{1,24}_(?:err|error)_[a-z0-9_]{2,80}")


def observe(changes, path, at, row, limits, previous=""):
    if (len(row) > 513 or not path.endswith((".js", ".ts", ".mjs", ".cjs", ".tsx", ".py"))
            or not any(word in row for word in ("_ERR", "Error", "Exception"))):
        return
    match = _DECLARE.match(row[1:])
    kind = "declaration" if match else "use"
    match = match or _USE.match(row[1:])
    if not match:
        return
    name = next(v for v in match.groups() if v)
    if name not in changes and len(changes) >= 32:
        limits.add("error_catalog_budget")
        return
    evidence = changes.setdefault(name, {})
    if row.startswith("-"):
        evidence["removed"] = True
    elif kind == "declaration" and kind in evidence:
        evidence["ambiguous"] = True
    else:
        evidence.setdefault(kind, (path, at))
        if (kind == "use" and row[1:].lstrip().startswith(("throw ", "raise "))
                and len(previous) <= 513 and re.match(r"^\+\s*if\s*[( ]", previous)):
            argument = re.match(r"\s*([a-zA-Z_]\w{0,63})\s*[,)]", row[1 + match.end():])
            if argument and re.search(rf"\b{argument[1]}\b", previous):
                evidence.setdefault("guarded", (path, at))


def _family(name):
    return "_".join(name.lower().split("_", 2)[:2])


def _catalogs(facts, public, limits):
    tables, headings, index = {}, {}, {}
    active, stack, page, item = None, [], None, None
    remaining = 1024
    for f in facts:
        if page != f["file"]:
            page, active, item = f["file"], None, None
            stack.clear()
        d, at = f["detail"], f["line"]
        if f["kind"] == "doc.unit":
            active = None
            item = at if d["type"] == "item" and not any(s[2] for s in stack) else None
            if d["type"] == "heading":
                level = d.get("level", 1)
                while stack and stack[-1][0] >= level:
                    stack.pop()
                title = d["title"].strip("`")
                if (not d.get("section_role") and not any(s[2] for s in stack)
                        and re.fullmatch(_CLASS, title) and public(page)):
                    group = (page, stack[-1][1] if stack else 0, level)
                    headings.setdefault(group, {}).setdefault(title, []).append(at)
                    remaining -= 1
                stack.append((level, at, d.get("section_role")))
            elif d["type"] == "table" and not any(s[2] for s in stack):
                active = (at, d.get("section"))
        elif (active and at == active[0] and f["kind"] == "doc.anchor"
              and _PREFIX.fullmatch(d["name"].lower()) and public(page)):
            name = d["name"].upper()
            tables.setdefault((page, active[1], _family(name)), {}).setdefault(name, []).append(at)
            remaining -= 1
        elif (item == at and f["kind"] == "doc.link" and d.get("role") == "navigation" and d.get("target") == page
              and d.get("status") == "resolved" and d.get("target_line")
              and _PREFIX.fullmatch((d.get("fragment") or "").lower())):
            index.setdefault((page, d["target_line"]), []).append(at)
            remaining -= 1
        if remaining < 0:
            limits.add("error_catalog_budget")
            return {}, {}, {}
    return tables, headings, index


def _same_package(*paths):
    return len({"/".join(p.split("/")[:2]) for p in paths if p.startswith(("packages/", "apps/", "libs/"))}) <= 1


def reviews(changes, facts, edited, public, limits):
    # Reused codes alone often describe logging or callback refactoring.
    pending = {name: item for name, item in changes.items()
               if "use" in item and not item.get("removed") and not item.get("ambiguous")
               and ("declaration" in item or "guarded" in item and re.fullmatch(_CODE, name))}
    if not pending:
        return
    tables, headings, index = _catalogs(facts, public, limits)
    count = 0
    for name, evidence in pending.items():
        src, line = evidence.get("guarded", evidence["use"])
        declaration = evidence.get("declaration")
        code = bool(re.fullmatch(_CODE, name))
        groups = tables if code else headings
        matches = []
        for (page, parent, kind), entries in groups.items():
            if not _same_package(src, page, declaration[0] if declaration else src):
                continue
            if code and kind != _family(name):
                continue
            if not code:
                if name in entries:
                    matches.clear()
                    break
                if parent and len(entries) >= 3:
                    matches.append((page, parent, "section", None))
                continue
            peers = {key: ns[0] for key, ns in entries.items()
                     if len(ns) == 1 and len(index.get((page, ns[0]), ())) == 1}
            if name in entries:
                at = entries[name][0]
                if len(entries[name]) != 1 or (page, at) in edited and not declaration:
                    matches.clear()
                    break
                if not declaration and name in peers:
                    matches.append((page, at, "existing", at))
                elif declaration and not index.get((page, at)) and len(peers) >= 3:
                    matches.append((page, at, "index", _neighbor(name, peers)))
                else:
                    matches.clear()
                    break
            elif declaration and len(peers) >= 3:
                at = _neighbor(name, peers)
                matches.append((page, at, "table", at))
        if len(matches) != 1:
            continue
        if count >= 4:
            limits.add("error_catalog_budget")
            return
        page, at, mode, peer = matches[0]
        entry = dict(action="review_error_catalog", file=page, line=at, edited_name=name,
                     target=src, target_line=line, catalog_match=mode)
        if declaration:
            entry["declaration_file"], entry["declaration_line"] = declaration
        elif mode == "existing":
            entry["condition_line"] = line - 1
        if peer:
            entry["catalog_index_line"] = index[page, peer][0]
        yield entry
        count += 1


def _neighbor(name, peers):
    parts = name.split("_")[2:]

    def overlap(key):
        other = key.split("_")[2:]
        prefix = 0
        for a, b in zip(parts, other):
            if a != b:
                break
            prefix += 1
        return prefix, len(set(parts) & set(other))

    return peers[max(peers, key=overlap)]
