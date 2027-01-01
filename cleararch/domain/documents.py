"""Bind authored references to a project snapshot, independently of the filesystem and LLM."""
from __future__ import annotations

import posixpath
import re
import unicodedata
from collections import defaultdict
from urllib.parse import unquote

from .model import Violation


def key(s: str) -> str:
    """Names can be looked up loosely. A key match is never a dependency on its own."""
    return " ".join(unicodedata.normalize("NFC", s).split()).casefold()


def _path(src: str, text: str) -> str | None:
    path = unquote(text).replace("\\", "/")
    if not path:
        return src
    parts = [] if path.startswith("/") else src.split("/")[:-1]
    for name in path.split("/"):
        if name in ("", "."):
            continue
        if name == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(name)
    return "/".join(parts) or "."


def resource_identity(source, detail):
    """Compare page-local access to a resource, independent of label and reference style."""
    role, raw = detail["role"], detail["raw"]
    if role in ("destination", "unresolved") or not raw:
        return None
    embedded = role in ("asset", "embed")
    if re.match(r"^[a-zA-Z][\w+.-]*:|^//", raw):
        return ("embed" if embedded else "external", raw, "")
    literal = raw.partition("#")[0].partition("?")[0]
    if not literal:
        return None
    path = _path("" if detail.get("syntax") == "include" else source, literal)
    if not path:
        return None
    if not embedded and posixpath.splitext(path)[1].lower() in ("", ".md", ".markdown", ".mdown", ".mkd"):
        return None
    return ("embed" if embedded else "file", path, raw[len(literal):])


def _parents(paths):
    directories = {"."}
    for name in paths:
        parent = posixpath.dirname(name)
        while parent and parent not in directories:
            directories.add(parent)
            parent = posixpath.dirname(parent)
    return directories


def _record(locations, name, line):
    """Line zero denotes a collision. Repeating a lookup must not collect a list of copies."""
    locations[name] = 0 if name in locations else line


def wiki_callers(facts, selected):
    """A disappearing higher-priority path or page title can change an untouched Wiki link."""
    callers, aliases = set(), defaultdict(set)
    for f in facts:
        if f["kind"] != "doc.link" or f["file"] in selected:
            continue
        d, source = f["detail"], f["file"]
        if d["syntax"] != "wiki" or d.get("target") in selected or d["status"] in ("outside", "external"):
            continue
        literal = d["raw"].partition("#")[0].partition("?")[0]
        if not literal:
            continue
        for location, _ in _wiki_paths(source, literal):
            if location in selected:
                callers.add(source)
                break
            if location == d.get("target") and d["status"] != "missing-file":
                break
        else:
            if "/" not in literal:
                aliases[key(unquote(literal))].add(source)
    return callers, aliases


def _wiki_paths(source, literal):
    for path in (_path(source, literal), _path("", literal)):
        if path:
            yield path, False
            yield path + ".md", True


class Index:
    """Store locations, not prose. Going through a section does not import all its siblings."""

    def __init__(self, facts, paths, symbols=(), declarations=(), *, is_document=None, is_source=None):
        self.paths = set(paths)
        self.is_document = is_document
        self.is_source = is_source
        self.directories = _parents(self.paths)
        self.titles = defaultdict(set)
        self.anchors = defaultdict(dict)
        self.headings = defaultdict(dict)
        self.terms = defaultdict(list)
        self.declarations = defaultdict(list)
        self._matches = {}
        self._titles = {}
        self.docs = set()
        for fact in facts:
            kind, path, line, data = (fact[k] for k in ("kind", "file", "line", "detail"))
            if kind == "doc.file":
                self.docs.add(path)
                base = posixpath.basename(path)
                self.titles[key(posixpath.splitext(base)[0])].add(path)
                self.titles[key(base)].add(path)
            elif kind == "doc.unit" and data["type"] == "heading":
                _record(self.anchors[path], data.get("explicit_id", data["section"]), line)
                _record(self.headings[path], data["title"], line)
                if data["level"] == 1:
                    self.titles[key(data["title"])].add(path)
            elif kind == "doc.anchor":
                _record(self.anchors[path], data["name"], line)
            elif kind == "doc.definition":
                self.terms[key(data["name"])].append((path, line))
        for symbol in symbols:
            self.declarations[symbol.name].append((symbol.file, symbol.line))
        for f in declarations:
            if f["kind"] == "declaration" and isinstance(f["detail"], dict) and f["detail"].get("name"):
                self.declarations[f["detail"]["name"]].append((f["file"], f["line"]))

    def _wiki(self, src, literal):
        for candidate, implicit in _wiki_paths(src, literal):
            if candidate in (self.docs if implicit else self.paths):
                return [candidate]
        if "/" not in literal:
            title = key(unquote(literal))
            if title not in self._titles:
                self._titles[title] = tuple(sorted(self.titles.get(title, ())))
            return self._titles[title]
        return []

    def bind(self, src: str, detail: dict) -> dict:
        raw = detail["raw"]
        if detail["role"] == "unresolved":
            return {"status": "missing-definition"}
        if re.match(r"^[a-zA-Z][\w+.-]*:|^//", raw):
            return {"status": "external"}
        before, _, fragment = raw.partition("#")
        literal = before.partition("?")[0]
        wiki = detail["syntax"] == "wiki"
        path = _path("" if detail["syntax"] == "include" else src, literal)
        if path is None:
            return {"status": "outside"}
        if wiki and literal:
            choices = self._wiki(src, literal)
            if len(choices) > 1:
                return {"status": "ambiguous", "candidates": choices, "count": len(choices)}
            if choices:
                path = choices[0]
            elif detail.get("notation"):
                # A bare [[identifier]] heading can name a formal notation.
                # Keep it visible for review without inventing a missing file.
                return {"status": "ambiguous", "candidates": ()}
            elif not posixpath.splitext(path)[1]:
                path += ".md"
        if path in self.directories:
            return {"target": path, "status": "directory"}
        if path not in self.paths:
            return {"target": path, "status": "missing-file"}
        binding = {"target": path, "status": "resolved"}
        if fragment:
            fragment = unquote(fragment)
            binding["fragment"] = fragment
            if path in self.docs:
                # A Markdown slug can identify one repeated heading. A Wiki title cannot.
                anchor = self.anchors[path].get(fragment)
                title = self.headings[path].get(fragment)
                line = title if anchor is None else anchor
                if wiki and title is not None and title != line:
                    line = 0
                if line is None:
                    binding["status"] = "missing-anchor"
                elif not line:
                    binding["status"] = "ambiguous-anchor"
                else:
                    binding["target_line"] = line
            elif self.is_document and self.is_document(path):
                binding["status"] = "unverified-anchor"
            elif self.is_source and self.is_source(path):
                if m := re.fullmatch(r"L(\d{1,9})(?:-L?(\d{1,9}))?", fragment):
                    binding["target_line"] = int(m[1])
                    if m[2]:
                        binding["target_end"] = int(m[2])
                else:
                    binding["status"] = "unverified-anchor"
            else:
                # A media fragment belongs to its viewer. Only the resource path was verified.
                binding["fragment_verified"] = False
        return binding

    def mentions(self, detail):
        name = detail["name"]
        if name not in self._matches:
            self._matches[name] = self._lookup(name)
        return self._matches[name]

    def _lookup(self, name):
        meanings = self.terms.get(key(name), [])
        code = self.declarations.get(name, [])
        places = meanings + code
        origin = "mixed" if meanings and code else "document" if meanings else "code"
        if len(places) == 1:
            return {"target": places[0][0], "target_line": places[0][1], "status": "candidate", "origin": origin}
        if places:
            return {"status": "ambiguous", "origin": origin, "count": len(places),
                    "candidates": tuple(sorted({p for p, _ in places}))}
        return {}


def problem(fact: dict) -> Violation | None:
    data = fact["detail"]
    status = data["status"]
    if status not in {"missing-definition", "missing-anchor", "missing-file", "ambiguous",
                      "ambiguous-anchor", "unverified-anchor"}:
        return None
    name = data["raw"]
    # Violation.file already identifies the caller. Share the large candidate tuple.
    paths = data.get("candidates", ())
    if not paths:
        paths = (fact["file"], data["target"]) if data.get("target") else (fact["file"],)
    elif len(paths) < 12:
        paths = tuple(dict.fromkeys((fact["file"], *paths)))
    return Violation(
        "DOC-LINK", fact["file"], fact["line"], f"{status}:{name}",
        f"Arch4Docs {status} ({data['role']}): {name}",
        ("Check whether the heading is literal notation or a Wiki reference. Preserve it until verified."
         if data.get("notation") and status == "ambiguous" else
         "Verify the intended destination in this checkout. Repair the reference or restore the resource."),
        "warning", files=paths)
