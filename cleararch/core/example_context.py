"""Bounded reading context for an exact inline API hit. No code is evaluated."""
import re


_OPEN = re.compile(r" {0,3}(`{3,}|~{3,})[ \t]*([\w+.-]*)[ \t]*")
_TERMINAL = {"console", "shell", "sh", "bash", "zsh", "powershell", "ps1", "text", "plaintext", "output"}


def _fence(lines, start, end):
    if end <= start + 1 or not (opening := _OPEN.fullmatch(lines[start - 1])):
        return None
    marker = opening[1]
    closing = lines[end - 1].rstrip()
    if not re.fullmatch(r" {0,3}" + marker[0] + "{" + str(len(marker)) + ",}", closing):
        return None
    return opening[2].lower()


def query_words(query):
    """Separate inline identifiers even when adjacent prose uses no spaces."""
    query = re.sub(r"`[^`\s]{1,126}`", r" \g<0> ", query)
    return query.split()[:16]


def setting_examples(lines, units, index, terms):
    """Find closed YAML examples that repeat the exact heading as their root key."""
    _, heading = units[index]
    title = heading["title"].strip("`")
    if title.casefold() not in terms or not re.fullmatch(r"[a-zA-Z][\w-]{2,63}", title):
        return []
    examples = []
    for start, unit in units[index + 1:index + 25]:
        if unit["type"] == "heading" or unit["section"] != heading["section"]:
            break
        end = unit["end"]
        if (unit["type"] == "literal" and 3 <= end - start <= 128
                and _fence(lines, start, end) in ("yaml", "yml")
                and lines[start].rstrip() == title + ":" and lines[start + 1].startswith("  ")):
            examples.append({"start": start, "end": end})
            if len(examples) == 3:
                break
    return examples


def _query_pattern(word):
    """Recognize a call or an exact event argument without interpreting the query as a regex."""
    if re.fullmatch(r"[a-zA-Z_][\w-]{1,48}:(?:[\w.-]{1,32}|\*)", word):
        return re.compile(r"""[(,]\s*(?P<quote>['"])""" + re.escape(word) + r"(?P=quote)")
    name = word.removeprefix(".").removesuffix("()")
    if 4 <= len(name) <= 96 and re.fullmatch(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*){0,5}", name):
        prefix = r"(?<![\w$.-])" if "." in name else r"(?<![\w$-])"
        call = prefix + re.escape(name) + r"\s*\("
        if "_" in name and word == name and "." not in name:
            call += r"|[(,]\s*" + re.escape(name) + r"\s*=(?!=)"
        return re.compile(call)


class ExampleSearch:
    """Collect a bounded set of reading locations alongside ordinary prose results."""
    def __init__(self, query):
        self.patterns = [p for word in query_words(query) if (p := _query_pattern(word.strip("`")))]
        self.rows = []
        self.pages = set()
        self.limited = False
        self.remaining = 1024 * 1024

    def inspect(self, path, lines, start, end):
        if not self.patterns or self.remaining < 0:
            return
        language = _fence(lines, start, end)
        if language is None or language in _TERMINAL:
            return
        for at in range(start, end - 1):
            line = lines[at]
            self.remaining -= len(line) + 1
            if self.remaining < 0:
                self.limited = True
                return
            if len(line) > 2048:
                self.limited = True
                continue
            if line.lstrip().startswith(("#", "//", "/*", "*", "-- ")):
                continue
            if any(p.search(line) for p in self.patterns):
                # Keep at least one location per manual before filling the page with
                # repeated examples from the same file.
                if len(self.rows) == 6:
                    self.limited = True
                    if len(self.pages) == 6:
                        self.remaining = -1
                        return
                    if path in self.pages:
                        return
                    self.rows.pop()
                row = {"file": path, "line": at + 1, "start": start, "end": end}
                if path in self.pages:
                    self.rows.append(row)
                else:
                    self.rows.insert(len(self.pages), row)
                    self.pages.add(path)
                return


def _mentions_api(lines, names):
    for name in names:
        # A documented empty call can be illustrated with concrete arguments.
        term = re.escape(name[:-1] if name.endswith("()") else name)
        prefix = "" if name.startswith(".") else r"(?<![\w-])"
        suffix = "" if name.endswith("()") else r"(?![\w-])"
        pattern = re.compile(prefix + term + suffix)
        if any(pattern.search(line) for line in lines):
            return True
    return False


def _caption(body, spans):
    """Allow a brief label plus links, but never cross another explanatory paragraph."""
    if not spans or len(spans) > 8 or any(len(span) != 4 for span in spans):
        return False
    prefix = body[:spans[0][0]].strip()
    if prefix and not re.fullmatch(r"[\w -]{1,32}[:：]", prefix):
        return False
    for i, span in enumerate(spans):
        gap = body[span[1]:spans[i + 1][0] if i + 1 < len(spans) else None]
        if gap.strip(" \t,，、。.;；"):
            return False
    return True


def linked(lines, units, targets):
    """Multiple links need an explicit caption. They identify a shared example, not its owner."""
    for index, (start, unit) in enumerate(units):
        if start not in targets or unit["type"] != "paragraph" or unit["end"] != start:
            continue
        spans = unit.get("prose_spans")
        body = lines[start - 1]
        if not _caption(body, spans) or len(spans) > 1 and not body[:spans[0][0]].strip():
            continue
        if context := _following(lines, units, index, None):
            if len(spans) > 1:
                context["caption_links"] = len(spans)
            for target in sorted(targets[start]):
                yield start, (target, context), "linked_example"


def following(lines, units, index, names):
    if names:
        return _following(lines, units, index, names)


def _following(lines, units, index, names):
    """Require one adjacent closed example. A terminal transcript may follow it."""
    _, unit = units[index]
    if unit["type"] != "paragraph":
        return None
    previous = unit["end"]
    result = {}
    for start, other in units[index + 1:index + 4]:
        end = other["end"]
        if (other["section"] != unit["section"] or start - previous not in (1, 2)
                or start == previous + 2 and lines[previous].strip()
                or end - unit["end"] > 48):
            break
        previous = end
        if names and other["type"] == "paragraph" and not result and start == end:
            if not _caption(lines[start - 1], other.get("prose_spans")):
                break
            result["caption_line"] = start
            continue
        if other["type"] != "literal" or (language := _fence(lines, start, end)) is None:
            break
        if "line" in result:
            if language in _TERMINAL:
                result.update(example_end=result["end"], transcript_line=start, end=end)
            break
        if names and not _mentions_api(lines[start:end - 1], names):
            break
        result.update(line=start, end=end)
    return result if "line" in result else None


def related_manuals(blocks, hits):
    """Find review candidates using distinct examples exclusive to two indexed pages."""
    owners = {digest: [] for name in hits for digest in blocks.get(name, ())}
    if len(owners) < 3:
        return []
    for name, examples in blocks.items():
        for digest in owners.keys() & examples.keys():
            pages = owners[digest]
            if len(pages) < 3:
                pages.append(name)
    pairs = {}
    for digest, pages in owners.items():
        if len(pages) != 2 or (pages[0] in hits) == (pages[1] in hits):
            continue
        source, peer = pages if pages[0] in hits else reversed(pages)
        pair = pairs.setdefault((source, peer), [0, digest])
        pair[0] += 1
        if blocks[source][digest] < blocks[source][pair[1]]:
            pair[1] = digest
    rows = []
    for (source, peer), (count, first) in pairs.items():
        a, b = blocks[source], blocks[peer]
        if count >= 3 and count * 2 >= max(len(a), len(b)):
            rows.append(dict(source=source, source_line=a[first], file=peer, line=b[first],
                             shared=count, source_examples=len(a), examples=len(b)))
    return sorted(rows, key=lambda row: (-row["shared"], row["source"], row["file"]))
