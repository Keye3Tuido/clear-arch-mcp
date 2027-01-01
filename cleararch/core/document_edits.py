"""Identify remaining copies after a one-line replacement. Keep old text local to the query."""
import hashlib
import re

from . import list_edits, package_edits


_CODE = re.compile(r"(?<![\x60\\])\x60([^\x60\n]{1,160})\x60(?!\x60)")
_JOIN = re.compile(r"\s*(?:,?\s+(?:and|or)|[,、，和及与或])\s*", re.I)
_TERM = re.compile(r"(?:--?)?[a-zA-Z_][\w.-]{1,63}(?:\(\))?")


def _lost_peers(old, new, current, base):
    """Look for a dropped peer in a rewritten list, not a one-for-one rename."""
    if old.count("\x60") < 4 or any(c in old for c in ("[", "]", "<", ">", "://", "\\", "\x60\x60")):
        return set()
    tokens = list(_CODE.finditer(old))
    previous = {m[1] for m in tokens if _TERM.fullmatch(m[1])}
    current = {name for name in current if _TERM.fullmatch(name)}
    if not previous & current or len(previous) == len(current):
        return set()
    groups = []
    end = None
    for token in tokens:
        if token[1] not in previous:
            end = None
            continue
        if end is None or not _JOIN.fullmatch(old[end:token.start()]):
            groups.append(set())
        groups[-1].add(token[1])
        end = token.end()
    missing = {term for group in groups if group & current for term in group - current}
    # A formatting-only edit can leave the same name as plain text.
    return {(term.removesuffix("()"), base) for term in missing
            if not _shortened(term, new)
            and not re.search(r"(?<![\w-])" + re.escape(term) + r"(?![\w-])", new)}


def _shortened(term, new):
    return "." in term and re.search(r"\." + re.escape(term.rsplit(".", 1)[1].removesuffix("()")) + r"\b", new)


def _before(old, new, start, end):
    if old.startswith(new[:start]) and old.endswith(new[end:]):
        stop = len(old) - (len(new) - end)
        if stop > start:
            return old[start:stop]


_ADDRESS = re.compile(r"https://([A-Za-z0-9.-]{3,128})((?:/[A-Za-z0-9_.~-]+)+/?)")
_ASSIGNMENT = re.compile(r"""^\s*(?:[\w.]+\s+){0,2}[\w.]+\s*=\s*(['"])(https://[^'"\s]+)\1[,;]?\s*$""")


def _address_key(value):
    match = _ADDRESS.fullmatch(value.partition("#")[0])
    if not match:
        return
    host, path = match[1].lower(), match[2]
    parts = path.strip("/").split("/")
    if any(part in (".", "..") for part in parts):
        return
    if host in ("github.com", "raw.githubusercontent.com") and len(parts) >= 2:
        # A raw file and a repository landing page can refer to the same project.
        identity = "github.com/" + "/".join(parts[:2]).lower()
    else:
        identity = host + path
    return hashlib.sha256(identity.encode()).digest()


def _key(unit):
    if "runtime" in unit:
        floor, owner = unit["runtime"]
        if owner:
            return unit.get("runtime_name", "Python"), owner, floor
    return unit.get("content")


_NAMED = re.compile(r"""([\w.]+)(\(|\[)(['"])([\w.-]{3,96})\3(\)|\])""")


def _names(text):
    for span in _CODE.finditer(text):
        m = _NAMED.fullmatch(span[1])
        if m and m[2] + m[5] in ("()", "[]"):
            yield m[1], m[4], text.count("\n", 0, span.start())
        elif re.fullmatch(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)+(?:\(\))?", span[1]):
            yield None, span[1].removesuffix("()"), text.count("\n", 0, span.start())


class NamedEdits:
    """Keep literal keys local to the diff. A moved key still exists in added text."""
    def __init__(self):
        self.groups = {}
        self.added = []
        self.keys = None

    def observe(self, page, hunk, row, limits):
        if not row.startswith(("+", "-")):
            return
        if row.startswith("+"):
            self.added.append(row)
        base, count, first, size = hunk
        if not (0 < count <= 4 and 0 < size <= 4):
            return
        pos = page, first
        if pos not in self.groups and len(self.groups) >= 128:
            if row.startswith("-") and "\x60" in row and (len(row) > 513 or any(_names(row))):
                limits.add("document_edit_budget")
            return
        _, before, after = self.groups.setdefault(pos, (base, [], []))
        (before if row.startswith("-") else after).append(row[1:] if len(row) <= 513 else "")

    def missing(self, pos, end):
        base, before, after = self.groups[pos]
        if end != pos[1] + len(after) - 1 or not all(s.strip() for s in before + after):
            return set()
        old, new = "\n".join(before), "\n".join(after)
        if any(s in old for s in ("<", "![", "](", "\\", "\x60\x60")):
            return set()
        prior = list(_names(old))
        if not prior:
            return set()
        if self.keys is None:
            self.keys = {word.rstrip(".") for row in self.added for word in re.findall(r"[\w.-]+", row)}
        retained = {(owner, key) for owner, key, _ in prior}
        renamed = {owner for owner, key, _ in _names(new) if (owner, key) not in retained}
        # A shorter receiver or a placeholder can still name the same member.
        return {(key, base + offset) for owner, key, offset in prior
                if owner not in renamed and key.rstrip(".") not in self.keys
                and (owner or not _shortened(key, new))}


class Replacements:
    def __init__(self):
        self.pairs = {}
        self.named = NamedEdits()
        self.expansions = list_edits.Expansions()
        self.pins = {}
        self.units = {}
        self.commands = {}
        self.heading_terms = {}
        self.links = {}
        self.addresses = {}
        self.anchor_pages = set()
        self.lost_anchors = {}
        self.base_missing = set()
        self.base_missing_anchors = set()
        self.incoming_anchors = set()
        self.base_unresolved = set()
        self.skipped = set()
        self.excluded = {}

    def source_address(self, page, line, old, new, limits):
        if "https://" not in old or max(len(old), len(new)) > 512:
            return
        a, b = _ASSIGNMENT.fullmatch(old), _ASSIGNMENT.fullmatch(new)
        if not a or not b or _before(old, new, *b.span(2)) != a[2]:
            return
        before, after = _address_key(a[2]), _address_key(b[2])
        if not before or not after or before == after:
            return
        if len(self.addresses) >= 32:
            limits.add("document_edit_budget")
            return
        self.addresses.setdefault(before, (page, line))

    def address_peer(self, name, line, raw):
        if len(raw) <= 2048 and not any(a <= line <= b for a, b in self.excluded.get(name, ())):
            return self.addresses.get(_address_key(raw))

    def add(self, page, line, old, new, limits, base_line):
        if len(old) < 12 and not (old.lstrip().startswith("#") and "\x60" in old):
            return
        if not new.strip() or old.strip() == new.strip():
            return
        if len(self.pairs) >= 32 or max(len(old), len(new)) > 512:
            limits.add("document_edit_budget")
            return
        self.pairs[page, line] = old, new, base_line

    def bind(self, facts, reviews, limits, public):
        if not self.pairs and not self.addresses and not self.named.groups:
            return
        # Use the current parser's classification. A diff alone cannot distinguish
        # visible text from a comment, an archived example or a literal block.
        mentions = {}
        for f in facts:
            d = f["detail"]
            if f["kind"] == "doc.mention" and (f["file"], f["line"]) in self.pairs:
                mentions.setdefault((f["file"], f["line"]), set()).add(d["name"])
            if f["kind"] == "doc.unit" and d.get("section_role") == "history":
                self.skipped.add((f["file"], d["section"]))
            if f["kind"] == "doc.unit" and d.get("section_role") == "example":
                self.expansions.excluded.add((f["file"], d["section"]))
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
            if pos in self.pairs and d["type"] == "heading" and not d.get("section_role"):
                old, new, _ = self.pairs[pos]
                for m in _CODE.finditer(new):
                    prior = _before(old, new, *m.span(1))
                    if (prior and 6 <= len(prior) <= 80 and re.fullmatch(r"[\w.-]+(?: [\w.-]+)*", prior)
                            and prior.strip() != m[1].strip() and "\x60" + prior + "\x60" not in new
                            and "\x60" + m[1] + "\x60" in d["title"]):
                        self.heading_terms[prior] = pos if prior not in self.heading_terms else None
            if (pos in self.pairs and d["type"] in ("paragraph", "item") and d["end"] == pos[1]
                    and public(pos[0]) and (pos[0], d["section"]) not in self.expansions.excluded):
                self.expansions.observe(pos, *self.pairs[pos][:2], limits)
            if d["type"] != "paragraph":
                continue
            lost = set()
            if (pos in self.named.groups and not d.get("section_role") and public(pos[0])
                    and (pos[0], d["section"]) not in self.expansions.excluded):
                lost = self.named.missing(pos, d["end"])
            current = mentions.get(pos, set())
            if pos in self.pairs and d["end"] == pos[1] and not d.get("section_role") and current:
                old, new, base = self.pairs[pos]
                lost.update(_lost_peers(old, new, current, base))
            if lost:
                reviews.append(dict(file=pos[0], line=pos[1], action="review_removed_terms",
                                    base_lines=sorted({line for _, line in lost}),
                                    removed_count=len(lost), touches_edit=True))
            if pos not in self.pairs:
                continue
            old, new, base = self.pairs[pos]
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
                if (match[1] in current and prior and 10 <= len(prior) <= 160 and "\x60" not in prior
                        and re.match(r"[\w.-]+ [\w-]", prior) and prior.split()[0] == match[1].split(" ")[0]):
                    self.commands[prior] = pos
        self.pins = package_edits.collect(self.pairs, facts, limits, self.excluded)

    def package_pages(self, facts, public):
        return package_edits.locations(self.pins, facts, public, self.skipped)

    def package_evidence(self, name, lines, page, limits):
        return package_edits.evidence(name, lines, page, self.pins, limits)

    def heading_labels(self, line, target):
        # A rendered page can have a different extension. This is a reading
        # hint only and must not change the link resolver's status.
        line = line.partition("<!--")[0]
        if line.count("](") + line.count("][") != 1:
            return
        for term, peer in self.heading_terms.items():
            if not peer or target not in (peer[0], peer[0].rsplit(".", 1)[0] + ".html"):
                continue
            token = "\x60" + term + "\x60"
            if token in line and re.search(re.escape(token) + r'[^\[\]]{0,100}\](?:\[|\()', line):
                yield peer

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
