"""Find surviving manual copies of removed source prose and example lines."""
import hashlib
import re


def _clean(line):
    if len(line) > 512:
        return ""
    return re.sub(r"^(?:\* |// |# |>>> )", "", line.strip()).strip()


def _key(text):
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:24]


def _prose(text):
    return (text.endswith((".", "。", "!", "！", "?", "？"))
            and (len(text) >= 40 and len(text.split()) >= 6 or len(re.findall(r"[\u3400-\u9fff]", text)) >= 14))


_LITERAL = re.compile(r"""(['"`])(?=[^'"`]{5,}\1)[^'"`]*[a-zA-Z\u3400-\u9fff][^'"`]*\1""")


def _pair(first, second):
    if (min(len(first), len(second)) >= 20 and len(first) + len(second) >= 60
            and (_LITERAL.search(first) or _LITERAL.search(second))
            and all(len(set(re.findall(r"\w{3,}", s))) >= 3 for s in (first, second))):
        return _key(first + "\n" + second)


class Copies:
    """Keep only fingerprints and Git base coordinates, never example payloads."""

    def __init__(self, limits):
        self.limits = limits
        self.old = {}
        self.added = set()
        self.disabled = False
        self.previous = ""
        self.direction = ""
        self.remaining = 8

    def start(self, base_line):
        self.at = base_line
        self.previous = ""

    def observe(self, path, row):
        if self.disabled:
            return
        text = _clean(row[1:])
        if row[0] != self.direction:
            self.previous = ""
        self.direction = row[0]
        if _prose(text):
            self._record((_key(text), "paragraph"), path, self.at)
        if pair := _pair(self.previous, text):
            self._record((pair, "example"), path, self.at - 1)
        self.previous = text
        self.at += row[0] == "-"

    def _record(self, key, path, line):
        if len(self.old) + len(self.added) >= 256:
            self.limits.add("source_copy_budget")
            self.disabled = True
            return
        if self.direction == "+":
            self.added.add(key)
        else:
            self.old[key] = None if key in self.old else (path, line)

    def locate(self, facts, current, reviews):
        self.previous = ""
        self.old = {k: v for k, v in self.old.items() if v and k not in self.added}
        blocks = {}
        if self.disabled or not self.old:
            return blocks
        examples = any(k[1] == "example" for k in self.old)
        ignored = set()
        remaining = 2048
        for f in facts:
            if f["kind"] != "doc.unit":
                continue
            page, at, d = f["file"], f["line"], f["detail"]
            if d.get("section_role") == "history":
                ignored.add((page, d["section"]))
            if (page, d["section"]) in ignored:
                continue
            if d["type"] == "paragraph" and (d.get("content"), "paragraph") in self.old and current(page):
                if row := self._match(page, at, d["content"], "paragraph"):
                    reviews.append(row)
            elif examples and d["type"] == "literal" and d["end"] >= at + 3 and current(page):
                if remaining:
                    blocks.setdefault(page, []).append((at, d["end"]))
                    remaining -= 1
                else:
                    self.limits.add("source_copy_budget")
        return blocks

    def _match(self, page, at, key, kind):
        if not (source := self.old.get((key, kind))):
            return
        roots = {tuple(p.split("/")[:2]) for p in (source[0], page) if p.startswith(("packages/", "apps/", "libs/"))}
        if len(roots) > 1:
            return
        if not self.remaining:
            self.limits.add("source_copy_budget")
            return
        self.remaining -= 1
        return dict(file=page, line=at, action="review_source_copy", status="candidate",
                    target=source[0], base_source_line=source[1], copy_kind=kind)

    def examples(self, page, lines, blocks):
        for start, end in blocks:
            if not lines[start - 1].lstrip().startswith(("```", "~~~")):
                continue
            previous = ""
            for i in range(start, end - 1):
                text = _clean(lines[i])
                if (key := _pair(previous, text)) and (row := self._match(page, i, key, "example")):
                    yield page, i, row, "source_copy"
                    break
                previous = text
