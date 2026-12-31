"""Locate manual examples affected by changed installation pins."""
import re


_INSTALL = re.compile(r"(?:\$ )?(cargo add|npm (?:i|install)|(?:python3? -m )?pip install) (.+)")
_PIN = re.compile(r"([a-zA-Z][\w.-]{1,63})(@|==)(\d{1,6}\.\d{1,6}\.\d{1,6})")


def _change(old, new):
    before, after = _INSTALL.fullmatch(old.strip()), _INSTALL.fullmatch(new.strip())
    if not before or not after or before[1] != after[1]:
        return
    left, right = before[2].split(), after[2].split()
    if len(left) != len(right):
        return
    changed = [(a, b) for a, b in zip(left, right) if a != b]
    if len(changed) != 1:
        return
    a, b = map(_PIN.fullmatch, changed[0])
    if not a or not b or (a[1], a[2]) != (b[1], b[2]):
        return
    if sum(arg.startswith(a[1] + a[2]) for arg in left) != 1:
        return
    if (a[2] == "==") != ("pip" in before[1]):
        return
    return a[1], a[3], before[1].split()[-2]


def _inline(old, new):
    for m in re.finditer(r"(?<![`\\])`([^`]{1,120})`(?!`)", new):
        prefix, suffix = new[:m.start(1)], new[m.end(1):]
        if old.startswith(prefix) and old.endswith(suffix):
            if update := _change(old[len(prefix):-len(suffix)], m[1]):
                return m[1], update


def collect(pairs, facts, limits, history):
    edits = {}
    for (page, line), (old, new, _) in pairs.items():
        if update := _change(old, new):
            edits.setdefault(page, []).append((line, None, update))
        elif "`" in new and (inline := _inline(old, new)):
            edits.setdefault(page, []).append((line, *inline))
    if not edits:
        return {}
    pins = {}
    for f in facts:
        name, d = f["file"], f["detail"]
        if name not in edits or f["kind"] not in ("doc.unit", "doc.mention"):
            continue
        for line, term, (package, old, tool) in edits[name]:
            if term:
                if f["kind"] != "doc.mention" or f["line"] != line or d["name"] != term:
                    continue
            elif f["kind"] != "doc.unit" or d["type"] != "literal" or not f["line"] < line < d["end"]:
                continue
            if not any(a <= line <= b for a, b in history.get(name, ())):
                if len(pins) >= 8:
                    limits.add("document_edit_budget")
                    return {}
                pins[package] = (name, line, old, tool) if package not in pins else None
    return {k: v for k, v in pins.items() if v}


def locations(pins, facts, public, history):
    """Use indexed names to avoid opening every manual for a common version number."""
    if not pins:
        return {}
    pages = {}
    for f in facts:
        if f["kind"] != "doc.mention":
            continue
        term = f["detail"]["name"]
        for package, (source, _, old, tool) in pins.items():
            pin = package + ("==" if tool == "pip" else "@") + old
            if ((term == package or term.startswith(package + ("::" if tool == "cargo" else "."))
                 or pin in term) and public(f["file"]) and public(source)):
                pages.setdefault(f["file"], (set(), []))[0].add(package)
    for f in facts:
        if f["file"] not in pages or f["kind"] != "doc.unit":
            continue
        d = f["detail"]
        if ((f["file"], d["section"]) not in history
                and d["type"] in ("literal", "paragraph", "mixed", "item", "warning")):
            pages[f["file"]][1].append((f["line"], d["end"], d["type"], d["section"]))
    return pages


def evidence(name, lines, page, pins, limits):
    packages, units = page
    seen = set()
    for package in sorted(packages):
        source, at, old, tool = pins[package]
        separator = "::" if tool == "cargo" else "."
        token = re.escape(package)
        value = re.escape(old) + r"(?![\w+-]|\.\w)"
        join = "==" if tool == "pip" else "@"
        version = re.compile(r"(?<![\w.-])" + token + r"(?:" + join + r"|\s+v?|\s*=\s*['\"])" + value)
        api = re.compile(r"(?<![\w.-])" + token + re.escape(separator) + r"[a-zA-Z_]\w*")
        number = re.compile(r"(?<![\w.@=+-])" + value)
        owner = "`" + package + "`"
        labeled = re.compile(r"`([a-zA-Z][\w.-]{1,63})`\s+(?:(?:at|version)\s+)?`?v?" + value)
        previous = None
        for first, last, kind, section in units:
            adjacent = previous == (section, first - 2)
            previous = None
            if last > len(lines) or last - first > 512:
                limits.add("document_edit_budget")
                continue
            body = lines[first - 1:last]
            if any(len(s) > 1024 for s in body):
                limits.add("document_edit_budget")
                continue
            prose = kind not in ("mixed", "literal")
            scoped = prose and any(owner in s for s in body)
            # A second named package can own the same number, even on the same line.
            other = any(label != package for s in body for label in labeled.findall(s))
            if scoped:
                previous = section, last
            for line, raw in enumerate(body, first):
                text = raw.partition("<!--")[0]
                cmd = _INSTALL.fullmatch(text.strip().strip("`"))
                if cmd and cmd[1].split()[-2] != tool:
                    continue
                if "://" in text or "](" in text:
                    continue
                if version.search(text):
                    signal = "package_version"
                elif not other and (scoped or (adjacent and prose)) and number.search(text):
                    signal = "package_context"
                elif api.search(text) and (kind == "literal" or "`" + package + separator in text
                                           or "`use " + package + separator in text):
                    signal = "package_api"
                else:
                    continue
                key = package, signal, section, first if signal != "package_api" else None
                if key in seen:
                    continue
                if len(seen) >= 12:
                    limits.add("document_edit_budget")
                    return
                seen.add(key)
                yield name, line, (source, at, package, first, last), signal
