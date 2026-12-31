"""Identify remaining copies after a one-line replacement. Keep old text local to the query."""
import hashlib
import re


_CODE = re.compile(r"(?<![\x60\\])\x60([^\x60\n]{1,160})\x60(?!\x60)")


def _before(old, new, start, end):
    if old.startswith(new[:start]) and old.endswith(new[end:]):
        stop = len(old) - (len(new) - end)
        if stop > start:
            return old[start:stop]


def _key(unit):
    if "runtime" in unit:
        floor, owner = unit["runtime"]
        if owner:
            return unit.get("runtime_name", "Python"), owner, floor
    return unit.get("content")


class Replacements:
    def __init__(self):
        self.pairs = {}
        self.units = {}
        self.commands = {}
        self.links = {}
        self.anchor_pages = set()
        self.lost_anchors = {}
        self.skipped = set()
        self.excluded = {}

    def add(self, page, line, old, new, limits):
        if len(old) < 12 or not new.strip() or old.strip() == new.strip():
            return
        if len(self.pairs) >= 32 or max(len(old), len(new)) > 512:
            limits.add("document_edit_budget")
            return
        self.pairs[page, line] = old, new

    def bind(self, facts):
        if not self.pairs:
            return
        # Use the current parser's classification. A diff alone cannot distinguish
        # visible text from a comment, an archived example or a literal block.
        mentions = set()
        for f in facts:
            d = f["detail"]
            if f["kind"] == "doc.mention" and (f["file"], f["line"]) in self.pairs:
                mentions.add((f["file"], f["line"], d["name"]))
            if f["kind"] == "doc.unit" and d.get("section_role") == "history":
                self.skipped.add((f["file"], d["section"]))
        for f in facts:
            pos = f["file"], f["line"]
            if f["kind"] != "doc.unit":
                continue
            d = f["detail"]
            if (pos[0], d["section"]) in self.skipped:
                spans = self.excluded.setdefault(pos[0], [])
                if spans and spans[-1][1] < pos[1] <= spans[-1][1] + 2:
                    spans[-1] = spans[-1][0], d["end"]
                else:
                    spans.append((pos[1], d["end"]))
                continue
            if pos not in self.pairs or d["type"] != "paragraph":
                continue
            old, new = self.pairs[pos]
            raw = old.encode("utf-8", "surrogateescape")
            if d["end"] == pos[1] and len(raw.strip()) >= 32 and "runtime" not in d:
                self.units[hashlib.sha256(raw).hexdigest()[:24]] = pos
            if "runtime" in d and d["runtime"][1]:
                engine, owner, floor = _key(d)
                if new.count(floor) == 1:
                    start = new.index(floor)
                    prior = _before(old, new, start, start + len(floor))
                    if prior and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", prior):
                        self.units[engine, owner, prior] = pos
            for match in _CODE.finditer(new):
                prior = _before(old, new, *match.span(1))
                if ((*pos, match[1]) in mentions and prior and 10 <= len(prior) <= 160 and "\x60" not in prior
                        and re.match(r"[\w.-]+ [\w-]", prior) and prior.split()[0] == match[1].split(" ")[0]):
                    self.commands[prior] = pos
        self.pairs.clear()

    def command(self, name, line, text):
        target = self.commands.get(text)
        if (target and target[0] != name
                and not any(a <= line <= b for a, b in self.excluded.get(name, ()))):
            return target

    def peer(self, fact):
        d = fact["detail"]
        if fact["kind"] == "doc.unit" and d["type"] == "paragraph":
            if (fact["file"], d["section"]) not in self.skipped:
                return self.units.get(_key(d))
