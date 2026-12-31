"""Find review locations where changed code and its comments share manual vocabulary."""
from collections import Counter
import re


_WORD = re.compile(r"--[a-zA-Z][\w-]{1,50}|[a-zA-Z]{3,48}|[\u3400-\u9fff]+")
_STOP = frozenset("""
    the and but for are not this that use used with from can will any all only into have has
    then also before after when where which should would may without these those first last
    return true false none null undefined const function class self var let else new set get
""".split())
_COMMENT = re.compile(r"^\s*(?://+|#+|\*+)\s+(.+)")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")
_EVENT = re.compile(r"\b(?:emit(?:s|ted|ting)?|fire[sd]?|firing|dispatch(?:es|ed|ing)?)\b|触发|派发", re.I)
_CALL = re.compile(r"`(\.[a-zA-Z_]\w{1,48}\(\))`")


def words(text):
    result = set()
    for word in _WORD.findall(_CAMEL.sub(" ", text)):
        if word[0] >= "\u3400":
            result.update(word[i:i+2] for i in range(len(word) - 1))
        else:
            word = word.lower()
            if not word.startswith("--") and len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
                word = word[:-1]
            if word not in _STOP:
                result.add(word)
    return result


class Changes:
    """Discard each hunk after extracting shared terms and comment coordinates."""

    def __init__(self):
        self.sources = []
        self.events = {}
        self.contracts = {}
        self.requirements = {}
        self.hunk = []
        self.has_comment = False
        self.limited = False

    def add(self, path, number, line):
        if line.lstrip().startswith(("/", "#", "*")) and _COMMENT.match(line):
            self.has_comment = True
        if len(self.hunk) >= 128 or len(line) > 512:
            if self.has_comment:
                self.limited = True
            return
        self.hunk.append((path, number, line))

    def flush(self):
        rows, self.hunk = self.hunk, []
        if not self.has_comment:
            return
        self.has_comment = False
        comments, code = [], set()
        for path, n, line in rows:
            if match := _COMMENT.match(line):
                if not match[1].startswith(("@", "TODO", "FIXME")):
                    comments.append((path, n, words(match[1])))
            elif not line.lstrip().startswith(("#", "/", "*")):
                code.update(words(re.split(r"//|#", line, maxsplit=1)[0]))
        # A guard can change several event contracts, even for events the
        # comment does not name. Only follow explicit calls in the same hunk.
        for (path, n, line), (_, next_line, guard) in zip(rows, rows[1:]):
            if next_line != n + 1 or not re.match(r"\s*if\s*\(", guard):
                continue
            match = _COMMENT.match(line)
            if not match or match[1].startswith(("@", "TODO", "FIXME")) or not _EVENT.search(match[1]):
                continue
            for call in _CALL.findall(match[1]):
                if len(self.events) >= 24:
                    self.limited = True
                    break
                self.events.setdefault(call, (path, n))
        for path, n, terms in comments:
            anchors = terms & code
            flags = {t for t in terms if t.startswith("--")}
            if len(anchors) < 2 and not (anchors and len(flags) >= 2):
                continue
            if len(self.sources) >= 24:
                self.limited = True
                break
            self.sources.append((path, n, terms, anchors, flags, rows[0][1]))


class Matches:
    def __init__(self, sources, events):
        self.events = events
        self.event_hits = {}
        self.sources = sources
        self.vocabulary = set().union(*(s[2] for s in sources))
        self.counts = Counter()
        self.hits = []
        self.units = 0
        self.limited = False

    def read(self, name, start, text, identifiers):
        if identifiers and _EVENT.search(text):
            for call in identifiers:
                if call in self.events:
                    if len(self.event_hits) < 3:
                        self.event_hits[name, start] = self.events[call]
                    else:
                        self.limited = True
                    break
        if not self.sources:
            return
        self.units += 1
        # Tokens preserve substrings. Skip segmentation for unrelated paragraphs.
        if len(self.vocabulary) <= 32:
            lower = text.lower()
            if not any(token in lower for token in self.vocabulary):
                return
        tokens = self.vocabulary & words(text)
        self.counts.update(tokens)
        if len(tokens) >= 2:
            if len(self.hits) >= 512:
                self.limited = True
            else:
                self.hits.append((name, start, tokens))

    def results(self):
        best = {}
        # A frequent project noun alone is weak evidence. Count each paragraph once.
        uncommon = {t for t, count in self.counts.items() if count <= max(2, self.units // 25)}
        for name, start, tokens in self.hits:
            for path, n, terms, anchors, flags, hunk in self.sources:
                shared = tokens & terms
                paired = len(shared & flags) >= 2
                if not paired and len(shared & anchors & uncommon) < 2:
                    continue
                # Two words shared with a broad comment can describe an unrelated
                # operation. Chinese bigrams overlap and are not independent words.
                if not paired and len(shared & anchors) == 2 and sum(t.isascii() for t in anchors) >= 5:
                    continue
                score = sum(1 / self.counts[t] for t in sorted(shared))
                key = path, hunk
                rank = (paired, score, len(shared))
                if key not in best or rank > best[key][0]:
                    best[key] = rank, name, start, path, n
        seen = set(self.event_hits)
        for (name, start), target in self.event_hits.items():
            yield name, start, target, "behavior"
        for _, name, start, path, n in sorted(best.values(), key=lambda x: x[0], reverse=True):
            if (name, start) in seen:
                continue
            if len(seen) == 3:
                self.limited = True
                break
            seen.add((name, start))
            yield name, start, (path, n), "behavior"
