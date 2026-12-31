"""Bind an Agent's judgements to ordinary text spans in the existing decision journal."""
from __future__ import annotations

import hashlib
from pathlib import Path

from cleararch.domain.doc_comparison import SOURCE_ROLES, ScopeIndex
from cleararch.domain.knowledge import KINDS, partition_name, validate_relation

from . import history, ports
from .graph import Dep, Graph

JOURNAL = Path(".cleararch") / "decisions.jsonl"


def _position(src, line, dst, at, subject, role):
    # A scope is a membership, separate from any judgement about the same
    # two endpoints. Each claim can have at most one assignment per subject.
    if role == "scope":
        return src, line, "@scope", 0, subject
    return src, line, dst, at, subject


def changed_endpoints(root, tree, base, graph):
    """A journal-only edit can introduce a conflict, retire a decision or reverse a dependency."""
    if not any(f["kind"] in ("doc.file", "doc.relation") for f in graph.facts):
        return set()
    path = tree / JOURNAL
    try:
        # Use the staged head for a staged check. Reuse the validated, bounded-page journal reader.
        head = history.journal_head(path)
        current = history.decision_index(path, head, write=False).get("@arch4docs", {})
        old = {}
        if base:
            try:
                text = ports.vcs().run(root, "cat-file", "blob", f"{base}:./{JOURNAL.as_posix()}")
            except ports.VcsError:
                text = ""
            if text:
                history.add_evidence(old, history.newest(path, text.encode()))
        previous = old.get("@arch4docs", {})
        return {row[side]["file"] for key in current.keys() | previous.keys()
                if current.get(key) != previous.get(key)
                for row in (current.get(key), previous.get(key)) if row for side in ("source", "target")}
    except (OSError, ValueError, RuntimeError, TypeError, KeyError):
        # A missing archived page cannot justify narrowing the check to the current relations.
        return {f["file"] for f in graph.facts if f["kind"] == "doc.file"}


class Endpoints:
    """A diagram, label or equal value alone never establishes a semantic dependency."""

    def __init__(self, root: Path, graph: Graph, *, code_only=False):
        self.root = root
        self.files = graph.files
        self.units = {}
        self.fields = {}
        self.locations = {}
        self.code = {}
        self.previous = {}
        self.scopes = {}
        self.scope_index = None
        self.facts = graph.facts
        self.stale = set()
        self.at = {}
        self.moved = None
        self.unavailable = {n["file"] for n in graph.notes}
        if code_only:
            return
        for fact in graph.facts:
            if fact["kind"] == "doc.file":
                self.units[fact["file"]] = {}
            if fact["kind"] == "doc.relation":
                d = fact["detail"]
                position = _position(fact["file"], fact["line"], d["target"], d["target_line"], d["subject"], d["role"])
                self.previous[d["key"]] = (d["subject"], d["role"])
                self.at[position] = d["key"]
                if d["role"] == "scope":
                    self.scopes[d["key"]] = (d["partition"], d["target"], d["target_line"])
                if d["status"] == "stale":
                    self.stale.add(d["key"])
            if fact["kind"] == "doc.unit":
                name, line = fact["file"], fact["line"]
                digest = fact["detail"]["hash"]
                self.units.setdefault(name, {})[line] = digest
                self.locations.setdefault((name, "section", digest), []).append(line)
                if local := fact["detail"].get("field_hash"):
                    self.fields[name, line] = local
                    self.locations.setdefault((name, "field", local), []).append(line)
        self.unavailable.difference_update(self.units)

    def code_digest(self, name: str) -> tuple[str, int]:
        if name not in self.code:
            self.code[name] = ("", 0)
            if name in self.files and name not in self.units and name not in self.unavailable:
                # Never follow a link outside the reviewed project or read attachments.
                data = ports.storage().source(self.root, Path(name), 8 * 1024 * 1024)
                if data and len(data) <= 8 * 1024 * 1024 and b"\0" not in data:
                    self.code[name] = (hashlib.sha256(data).hexdigest(), len(data.splitlines()))
        return self.code[name]

    def match(self, point, *, relocate=False):
        if not isinstance(point, dict):
            return None
        name, line, digest = point.get("file"), point.get("line"), point.get("hash")
        context = point.get("context", "section")
        if (not isinstance(name, str) or name not in self.files or type(line) is not int or line < 1
                or not isinstance(digest, str) or not digest or context not in ("section", "field")):
            return None
        if name in self.units:
            actual = self.fields.get((name, line)) if context == "field" else self.units[name].get(line)
            if actual != digest:
                matches = self.locations.get((name, context, digest), ())
                if not relocate or len(matches) != 1:
                    return None
                line = matches[0]
        else:
            actual, lines = self.code_digest(name)
            if digest != actual or line > lines or context != "section":
                return None
        return {"file": name, "line": line, "hash": digest, **({"context": "field"} if context == "field" else {})}

    def possible_move(self, point):
        """An identical unit found under another path needs fresh authority from a reader."""
        if len(point["hash"]) != 24 or point["file"] in self.files:
            return None
        if self.moved is None:
            self.moved = {}
            for (name, context, digest), lines in self.locations.items():
                if (context, digest) in self.moved or len(lines) != 1:
                    self.moved[context, digest] = None
                else:
                    self.moved[context, digest] = {"file": name, "line": lines[0], "hash": digest}
                    if context == "field":
                        self.moved[context, digest]["context"] = context
        return self.moved.get((point.get("context", "section"), point["hash"]))

    def scope_label(self, src, dst, subject):
        if self.scope_index is None:
            self.scope_index = ScopeIndex(self.facts)
        return self.scope_index.label(src, dst, subject)

    def prepare(self, request):
        if (not isinstance(request, dict) or not isinstance(request.get("kind"), str)
                or request["kind"] not in KINDS):
            raise ValueError("unknown document relation")
        subject = request.get("subject")
        if not isinstance(subject, str) or not 1 <= len(subject.strip()) <= 160:
            raise ValueError("provide the specific question or fact as subject (1–160 characters)")
        src, dst = (self.match(request.get(k)) for k in ("source", "target"))
        if not src or not dst:
            raise ValueError("stale or unavailable document evidence; refresh arch_context and review again")
        if src == dst or not ({src["file"], dst["file"]} & self.units.keys()):
            raise ValueError("a relation needs two distinct endpoints including at least one document unit")
        subject = subject.strip()
        partition = partition_name(request)
        if partition and not self.scope_label(src, dst, subject):
            raise ValueError("a scope needs a unique value for this subject and a named heading as target")
        position = _position(src["file"], src["line"], dst["file"], dst["line"], subject, request["kind"])
        existing = self.at.get(position)
        key = request.get("replaces") or existing
        if key:
            if not isinstance(key, str) or key not in self.previous or self.previous[key][0] != subject:
                raise ValueError("replaces must name a previous relation about the same subject")
            if existing and existing != key:
                raise ValueError("the new endpoints already have a judgement for this subject")
            if bool(partition) != (key in self.scopes):
                raise ValueError("a scope cannot replace another kind of relation")
            roles = (self.previous[key][1], request["kind"])
            if not request.get("replaces") and "conflict" in roles and SOURCE_ROLES.intersection(roles):
                raise ValueError("use a different subject for the dependency or reference to preserve the conflict, "
                                 "or provide replaces to correct the previous judgement")
            if partition and not request.get("replaces") and self.scopes[key] != (partition, dst["file"], dst["line"]):
                raise ValueError("provide replaces with the previous key to change a scope")
        else:
            key = hashlib.sha256(repr((position, src["hash"], dst["hash"])).encode()).hexdigest()
        return {"source": src, "target": dst, "kind": request["kind"], "subject": subject,
                "key": key, **({"partition": partition} if partition else {})}

    def bind(self, entries, requests):
        """Validate the complete batch against one snapshot before appending any entry."""
        keys, positions = set(), set()
        for i, (new, retired) in requests.items():
            current = [self.prepare(r) for r in new]
            for r in current:
                src, dst = r["source"], r["target"]
                position = _position(src["file"], src["line"], dst["file"], dst["line"], r["subject"], r["kind"])
                if position in positions:
                    raise ValueError("give one conclusion per document relation in a batch. "
                                     "Use different subjects for source and value judgements.")
                positions.add(position)
            if any(not isinstance(key, str) or key not in self.stale and key not in self.scopes for key in retired):
                raise ValueError("only a known stale document relation or scope can be retired")
            for key in [*(r["key"] for r in current), *retired]:
                if key in keys:
                    raise ValueError("give one conclusion per document relation in a batch")
                keys.add(key)
            if current:
                entries[i]["doc_relations"] = current
            if retired:
                entries[i]["retire_doc_relations"] = retired


def restore(root: Path, graph: Graph) -> None:
    """Stale decisions remain visible but cannot authorize an edge or suppress a failure."""
    path = root / JOURNAL
    if not path.is_file():
        return
    try:
        index = history.decision_index(path, history.journal_head(path), write=False)
        relations = index.get("@arch4docs", {})
        if not relations:
            return
        endpoints = Endpoints(root, graph)
        memberships = {}
        existing = {(d.src, d.line, d.dst) for d in graph.deps}
        # Rebuilt indexes read newest first, while appends arrive in chronological order.
        # A stable tie-breaker keeps paged results independent of the cache state.
        for item in sorted(relations.values(), key=lambda r: (r["source"]["file"], r["source"]["line"], r["key"])):
            validate_relation(item)
            src, dst = (endpoints.match(item[k], relocate=True) for k in ("source", "target"))
            current = bool(src and dst)
            moves = {}
            for side, matched in (("source", src), ("target", dst)):
                if not matched and (candidate := endpoints.possible_move(item[side])):
                    moves[side + "_candidate"] = candidate
            src, dst = src or item["source"], dst or item["target"]
            data = {"key": item["key"], "role": item["kind"], "subject": item["subject"], "target": dst["file"],
                    "target_line": dst["line"], "status": "confirmed" if current else "stale", **moves}
            if item["kind"] == "scope":
                data["partition"] = item["partition"]
                if current and (label := endpoints.scope_label(src, dst, item["subject"])):
                    data["scope_label"] = label
                    # Concurrent journal entries can disagree after a merge. Neither
                    # may hide comparisons until a reader resolves the ambiguity.
                    position = (src["file"], src["line"], item["subject"])
                    if position in memberships:
                        memberships[position]["status"] = data["status"] = "stale"
                    memberships[position] = data
                else:
                    data["status"] = "stale"
            if src["file"] not in endpoints.files:
                data["source_unavailable"] = True
            for side, point in (("source", src), ("target", dst)):
                if point.get("context") == "field":
                    data[side + "_context"] = "field"
            data.update({k: item[k] for k in ("decision", "reason", "date") if item.get(k)})
            graph.facts.append({"kind": "doc.relation", "file": src["file"], "line": src["line"], "detail": data})
            edge = (src["file"], src["line"], dst["file"])
            if current and item["kind"] == "uses" and src["file"] != dst["file"] and edge not in existing:
                existing.add(edge)
                graph.deps.append(Dep(src["file"], dst["file"], src["line"], "doc_semantic"))
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        graph.notes.append({"file": JOURNAL.as_posix(), "line": 0, "message": f"Arch4Docs decisions unavailable: {exc}"})
