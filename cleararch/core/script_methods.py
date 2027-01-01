"""Locate method reference sections using independent cues from a script edit."""
import re

from .return_contracts import manual_prefix


_METHOD = re.compile(r"""(?:<a (?:name|id)=["'](\w+)["']></a>\s*)?`?\.([a-zA-Z]\w{2,63})\([^()]{0,180}\);?`?""")
_FIELD = re.compile(r"`([a-zA-Z]\w{2,63})` (?:[Kk]eyword|[Pp]roperty|[Oo]ption)")
_PAIR = re.compile(r"\b([a-zA-Z]\w{2,63})\.([a-zA-Z]\w{2,63})\b")
_TAG = re.compile(r"""^\s*(?:if\s*\(\s*)?\w+\s*===\s*(['"])([a-zA-Z]\w{2,63})\1\s*[?)]""")
_CALL = re.compile(r"^\s*\.([a-zA-Z]\w{2,63})\(")
_ENTRY = re.compile(r"^([a-zA-Z]\w{4,48}?)(?:[-_]templates?)?\.(?:js|ts|cjs|mjs)$")
_ASSIGN = re.compile(r"\s*([a-z]\w{3,40})\s*=\s*\w+\.([a-zA-Z]\w{4,90})\s*;?\s*$")


def entry_reviews(deps, paths, facts, public, limits):
    """An explicit entry reference may depend on a changed implementation one import away."""
    if not any("/" in p and p.endswith((".mjs", ".cjs", ".js", ".ts")) for p in paths):
        return
    entries = {}
    for edge in deps:
        if (edge.kind != "import" or edge.dst not in paths or "/" in edge.src or edge.src in paths
                or not edge.dst.endswith("/" + edge.src) or not _ENTRY.fullmatch(edge.src)):
            continue
        if len(entries) >= 32:
            limits.add("method_budget")
            return
        entries[edge.src] = None if edge.src in entries else edge
    if not entries:
        return
    seen = set()
    for f in facts:
        if f["kind"] != "doc.mention" or not (edge := entries.get(f["detail"]["name"].removeprefix("./"))):
            continue
        page = f["file"]
        if (page, edge.src) in seen or not public(page) or manual_prefix(page):
            continue
        if len(seen) == 4:
            limits.add("method_budget")
            return
        seen.add((page, edge.src))
        yield dict(file=page, line=f["line"], action="review_script_entry", status="candidate",
                   target=edge.dst, entry_file=edge.src, entry_line=edge.line)


def _headings(facts, public):
    stack, page = [], None
    for f in facts:
        d = f["detail"]
        if f["kind"] != "doc.unit" or d["type"] != "heading":
            continue
        if page != f["file"]:
            stack, page = [], f["file"]
        while stack and stack[-1][0] >= d["level"]:
            stack.pop()
        skipped = bool(d.get("section_role") or stack and stack[-1][2])
        match = _METHOD.fullmatch(d["title"])
        method = match[2] if match and match[1] in (None, match[2]) else None
        if not skipped and public(page):
            if method:
                yield page, f["line"], method, "", None
            elif stack and stack[-1][1] and (key := _FIELD.fullmatch(d["title"])):
                yield page, f["line"], stack[-1][1], key[1], stack[-1][3]
        stack.append((d["level"], method, skipped, f["line"]))


class Methods:
    def __init__(self):
        self.modules = {}
        self.outputs = {}
        self.fields = {}
        self.tags = {}
        self.repeated = {}

    def observe(self, path, at, text, limits):
        if len(text) > 512 or text.lstrip().startswith(("//", "/*", "*")):
            return
        leaf = path.rsplit("/", 1)[-1]
        if not leaf.endswith((".ts", ".js", ".mjs", ".cjs")) or leaf.endswith(".d.ts"):
            return
        if tag := _TAG.match(text):
            if len(self.tags) < 16 or tag[2] in self.tags:
                self.tags[tag[2]] = None if tag[2] in self.tags else (path, at)
            else:
                limits.add("method_budget")
        code = re.split(r"""['"`]|//|/\*""", text, maxsplit=1)[0]
        for owner, field in _PAIR.findall(code):
            if leaf.split(".")[0].split("-")[-1] == field and re.search(r"\b(?:const|let|if)\b", code):
                if len(self.fields) >= 32:
                    limits.add("method_budget")
                    continue
                key = owner, field
                self.fields[key] = None if key in self.fields else (path, at)
        if module := _ENTRY.fullmatch(leaf):
            word = module[1]
            if re.search(r"(?<![A-Za-z0-9])" + re.escape(word) + r"s?(?![a-z0-9])", code):
                self.modules.setdefault((word, path), at)
                if (assign := _ASSIGN.fullmatch(code)) and assign[2].startswith(word):
                    outputs = self.outputs.setdefault((word, path), set())
                    if len(outputs) < 4:
                        outputs.add(assign[1])
                    elif assign[1] not in outputs:
                        limits.add("method_budget")

    def observe_tests(self, additions):
        prev = None
        for path, line, text in additions:
            call = _CALL.match(text)
            if call and self.tags.get(call[1]) and prev == (path, line - 1, call[1]):
                key = call[1]
                if key not in self.repeated:
                    self.repeated[key] = (path, line - 1)
                elif self.repeated[key] and self.repeated[key][0] != path:
                    self.repeated[key] = None
            prev = (path, line, call[1]) if call else None
            yield path, line, text

    def reviews(self, facts, public, limits):
        if not (self.fields or self.modules or self.repeated):
            return
        candidates = {}
        for page, line, method, field, parent in _headings(facts, public):
            key = method, field
            test = self.repeated.get(method)
            if field:
                source = self.fields.get(key)
            elif test:
                source = self.tags.get(method)
            else:
                matches = [(path, at) for (word, path), at in self.modules.items() if word == method]
                direct = [(p, at) for p, at in matches if p.rsplit("/", 1)[-1].split(".")[0] == method]
                matches = direct or matches
                source = matches[0] if len(matches) == 1 else None
            if not source:
                continue
            roots = {"/".join(p.split("/")[:2]) for p in (page, source[0], test[0] if test and not field else "")
                     if p.startswith(("apps/", "libs/", "packages/"))}
            prefix = manual_prefix(page)
            if len(roots) > 1 or prefix and not source[0].startswith(prefix + "/"):
                continue
            row = dict(file=page, line=line, action="review_script_method", status="candidate",
                       target=source[0], target_line=source[1], edited_name=method)
            if field:
                row["member"] = field
                row["related_lines"] = [parent]
            elif test:
                row.update(test_file=test[0], test_line=test[1])
            candidates[key] = None if key in candidates else row
        rows = [row for row in candidates.values() if row]
        if len(rows) > 4:
            limits.add("method_budget")
            rows = rows[:4]
        if self.outputs and rows:
            for page, line, method, field, _ in _headings(facts, public):
                if field:
                    continue
                for row in rows:
                    outputs = self.outputs.get((row["edited_name"], row["target"]))
                    if not outputs or page != row["file"] or "member" in row:
                        continue
                    suffix = row["edited_name"].capitalize()
                    if any(method.endswith(suffix + output.capitalize()) for output in outputs):
                        related = row.setdefault("related_lines", [])
                        if len(related) < 3:
                            related.append(line)
                        else:
                            limits.add("method_budget")
        yield from rows
