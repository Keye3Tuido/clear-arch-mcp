"""Review supported values left behind after an explicit list expansion."""
import re


_VALUE = r"(?<![A-Za-z0-9_])([A-Za-z][A-Za-z0-9]{1,24})(?![A-Za-z0-9_])"
_JOIN = r"(?:\s*[/、，,和及与或]\s*|\s+(?:and|or)\s+)"
_LAST = r"(?:,?\s+(?:and|or)\s+|\s*[/、，,和及与或]\s*)"
_THREE = re.compile(_VALUE + _JOIN + _VALUE + _LAST + _VALUE, re.I)
_TWO = re.compile(_VALUE + _JOIN + _VALUE, re.I)
_WORDS = re.compile(r"[a-zA-Z][a-zA-Z0-9]*|[\u4e00-\u9fff]{2,}")
_QUALIFIED = re.compile(r"\b(?:not|never|except|only|without|unless|formerly|deprecated|if|until|previously"
                        r"|example|examples|instead|excluding|legacy|before)\b"
                        r"|不支持|禁止|仅|除外|此前|旧版|示例|例如|不适用|尚未|只支持", re.I)
_COMMON = set("this that these those with from into using available supported supports support include includes "
              "your their other more also both either following select choose enable enabled allows allow".split())
_INDEX = {"readme.md", "docs/index.md", "docs/readme.md", "doc/index.md", "doc/readme.md"}
_INLINE = re.compile(r"(?<!`)`([a-zA-Z][a-zA-Z0-9]{1,24})`(?!`)")
_DIRECTIONS = (("export", "import"), ("read", "write"), ("input", "output"),
               ("upload", "download"), ("encode", "decode"), ("client", "server"))


def _opposed(context, words):
    for a, b in _DIRECTIONS:
        if (context & {a, b} and words & {a, b}
                and not context.intersection(words, {a, b})):
            return True
    return False


def _terms(text):
    return {word for word in _WORDS.findall(text.casefold())
            if (len(word) >= 5 or not word.isascii()) and word not in _COMMON}


def _pairs(text):
    return {tuple(s.lower() for s in m.groups()) for m in _TWO.finditer(text)}


def _expansion(old, new):
    old, new = (_INLINE.sub(r"\1", text) for text in (old, new))
    if any(c in old + new for c in ("`", "[", "<", "://", "\\")) or _QUALIFIED.search(old + "\n" + new):
        return
    prior = _pairs(old)
    if not prior:
        return
    before = set(_WORDS.findall(old.casefold()))
    common = before.intersection(_WORDS.findall(new.casefold()))
    for m in _THREE.finditer(new):
        if new[m.end():].startswith(("/", "、", ",")) or new[:m.start()].endswith("/"):
            continue
        a, b, extra = (v.lower() for v in m.groups())
        if (a, b) in prior and a != b and extra not in before and extra not in ("and", "or"):
            context = common - {a, b}
            if context.intersection(_terms(old)):
                return a, b, extra, context


class Expansions:
    def __init__(self):
        self.changes = {}
        self.pages = set()
        self.count = 0
        self.excluded = set()

    def observe(self, pos, old, new, limits):
        if change := _expansion(old, new):
            if len(self.changes) >= 8:
                limits.add("document_edit_budget")
                return
            self.changes[pos] = change
            self.pages.add(pos[0])

    def scans(self, page):
        return page in self.pages or page.lower() in _INDEX

    def evidence(self, page, lines, units, prose, limits):
        for line, unit in units:
            raw = "\n".join(lines[line - 1:unit["end"]])
            if len(raw) > 1024:
                limits.add("document_edit_budget")
                continue
            # Keep only single identifiers in inline code. Mask links and larger expressions.
            spans = [span for span in unit.get("prose_spans", ()) if not _INLINE.fullmatch(raw[span[0]:span[1]])]
            text = prose(raw, spans, captions=False)
            if peer := self.compare(page, line, _INLINE.sub(r"\1", text), raw, limits):
                yield page, line, peer, "list_expansion"

    def compare(self, page, line, text, raw, limits):
        if _QUALIFIED.search(text) or (page, line) in self.changes:
            return
        terms, words = _terms(text), set(_WORDS.findall(text.casefold()))
        all_words = set(_WORDS.findall(raw.casefold()))
        pairs = _pairs(text)
        for (source, at), (left, right, extra, context) in self.changes.items():
            if source != page and "/" in source and not source.startswith(("docs/", "doc/")):
                continue
            if extra in all_words or not terms.intersection(context) or _opposed(context, words):
                continue
            pair = (left, right) in pairs
            if not pair and not (source == page and len(words & {left, right}) == 1
                                 and len(terms.intersection(context)) >= 3):
                continue
            if self.count >= 8:
                limits.add("document_edit_budget")
                return
            self.count += 1
            return dict(target=source, target_line=at, shared_values=2 if pair else 1)
