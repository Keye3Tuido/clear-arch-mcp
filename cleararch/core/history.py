"""Release metrics and bounded project journals."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import zlib
from pathlib import Path

from cleararch.domain.knowledge import validate_relation

from . import ports

HISTORY_DIR = Path(".cleararch") / "metrics"
_VERSION = re.compile(r"[A-Za-z0-9._-]+$")


def _history_path(root: Path, version: str) -> Path:
    if not _VERSION.match(version):
        raise ValueError(f"version may contain only letters, digits, '.', '_' and '-': {version!r}")
    return root / HISTORY_DIR / f"{version}.json"


def save(root: Path, version: str, components: dict[str, dict]) -> Path:
    path = _history_path(root, version)
    body = json.dumps({"format": 1, "version": version, "components": dict(sorted(components.items()))},
                      separators=(",", ":"), ensure_ascii=False) + "\n"
    atomic_write(path, body.encode())
    return path


def atomic_write(path: Path, data: bytes) -> None:
    ports.storage().atomic_write(path, data)


def load(root: Path, version: str) -> dict[str, float | None]:
    data = json.loads(ports.storage().text(_history_path(root, version)))
    if not isinstance(data, dict) or not isinstance(data.get("components"), dict):
        raise ValueError(f"invalid components in metrics for {version}")
    distances = {}
    for name, row in data["components"].items():
        if not isinstance(row, dict):
            raise ValueError(f"invalid metrics for {name} in {version}")
        distance = row.get("distance")
        if distance is not None and (type(distance) not in (int, float) or not 0 <= distance <= 1):
            raise ValueError(f"invalid distance for {name} in {version}")
        distances[name] = distance
    return distances


# Each journal is a chain of immutable pages with a single mutable head.
# Publish the head last so a failed batch never becomes partially visible.
PAGE_BYTES = 64 * 1024
_DECISION_INDEX_CACHE: dict[Path, tuple[str, str, dict]] = {}
_INDEX_FORMAT = 9  # Rebuild the renamed relation bucket from the unchanged journal.


def _line(record: dict) -> bytes:
    return (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def _archive(path: Path, digest: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("invalid journal page id")
    return path.parent / "archive" / path.stem / (digest + ".jsonl")


def _rows(line: bytes):
    # Leave room for a page link. A single large decision (e.g. thousands
    # of evidence hashes) spans pages without losing any of its contents.
    if len(line) <= PAGE_BYTES - 128:
        yield line
        return
    text = line.decode()
    width = (PAGE_BYTES - 160) // 6  # worst case JSON escaping per character
    for i in range(0, len(text), width):
        yield _line({"fragment": text[i:i + width], "first": i == 0})


def _stored_decision(entry: dict) -> dict:
    # Earlier readers reject an entire page on an unknown relation kind. They
    # can safely ignore a scope and keep comparing the two groups instead.
    relations = entry.get("doc_relations", [])
    scopes = [r for r in relations if r["kind"] == "scope"]
    if not scopes:
        return entry
    row = {**entry, "doc_scopes": scopes}
    if len(scopes) == len(relations):
        del row["doc_relations"]
    else:
        row["doc_relations"] = [r for r in relations if r["kind"] != "scope"]
    return row


def append(path: Path, entries: list[dict]) -> bytes:
    """Caller holds the project lock. Re-page legacy logs on their next write."""
    page = bytearray()

    def add(line):
        if len(page) + len(line) > PAGE_BYTES:
            key = hashlib.sha256(page).hexdigest()
            atomic_write(_archive(path, key), bytes(page))
            page[:] = _line({"previous": key})
        page.extend(line)

    if path.exists():
        for line in ports.storage().lines(path):
            for row in _rows(line.rstrip(b"\r\n") + b"\n"):
                add(row)
    for entry in entries:
        if path.name == "decisions.jsonl":
            entry = _stored_decision(entry)
        for row in _rows(_line(entry)):
            add(row)
    head = bytes(page)
    atomic_write(path, head)
    return head


def journal_head(path: Path) -> bytes:
    try:
        return ports.storage().binary(path)
    except FileNotFoundError:
        return b""


def _read_decision(row: dict) -> dict:
    for key in ("rule", "decision"):
        if not isinstance(row.get(key), str) or not row[key].strip():
            raise ValueError(f"invalid decision {key}")
    for key in ("reason", "review_token", "by", "date"):
        if key in row and not isinstance(row[key], str):
            raise ValueError(f"invalid decision {key}")
    files = row.get("files", {})
    if not isinstance(files, dict) or any(v is not None and not isinstance(v, str) for v in files.values()):
        raise ValueError("invalid decision files")
    if "document_review" in row and (not isinstance(row["document_review"], str)
                                     or not re.fullmatch("[0-9a-f]{64}", row["document_review"])):
        raise ValueError("invalid document review signature")
    relations = row.get("doc_relations", [])
    scopes = row.pop("doc_scopes", [])
    retired = row.get("retire_doc_relations", [])
    if (not all(isinstance(items, list) for items in (relations, scopes, retired))
            or len(relations) + len(scopes) + len(retired) > 64
            or any(not isinstance(r, dict) or r.get("kind") != "scope" for r in scopes)
            or any(not isinstance(k, str) or not re.fullmatch("[0-9a-f]{64}", k) for k in retired)):
        raise ValueError("invalid document relation list")
    if scopes:
        relations = row["doc_relations"] = relations + scopes
    for relation in relations:
        validate_relation(relation)
    if retired or relations:
        if not isinstance(row.get("reason"), str) or not row["reason"].strip():
            raise ValueError("document relation decision needs a reason")
        if len({*(r["key"] for r in relations), *retired}) != len(relations) + len(retired):
            raise ValueError("duplicate document relation key")
    return row


def newest(path: Path, head: bytes | None = None):
    """Read only as far back as needed, including pre-rotation JSONL files."""
    page = journal_head(path) if head is None else head
    fragments = []
    while True:
        previous = None
        lines = page.splitlines()
        for number in range(len(lines), 0, -1):
            line = lines[number - 1]
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("expected a journal object")
                if "previous" in row:
                    if number != 1 or set(row) != {"previous"} or not isinstance(row["previous"], str):
                        raise ValueError("invalid journal page link")
                    _archive(path, row["previous"])
                    previous = row["previous"]
                    continue
                if "fragment" in row:
                    if (set(row) != {"fragment", "first"} or not isinstance(row["fragment"], str)
                            or not isinstance(row["first"], bool)):
                        raise ValueError("invalid journal fragment")
                    fragments.append(row["fragment"])
                    if not row["first"]:
                        continue
                    assembled = "".join(reversed(fragments))
                    fragments.clear()
                    row = json.loads(assembled)
                    if not isinstance(row, dict):
                        raise ValueError("invalid fragmented record")
                elif fragments:
                    raise ValueError("incomplete fragmented record")
                if path.name == "decisions.jsonl":
                    row = _read_decision(row)
                yield row
            except (ValueError, RecursionError) as exc:
                if path.name == "decisions.jsonl":
                    raise ValueError(f"{path.name} page line {number}: {exc}") from exc
                fragments.clear()  # retain legacy handling for non-decision logs
        if not previous:
            if fragments and path.name == "decisions.jsonl":
                raise ValueError("incomplete fragmented decision")
            return
        page = ports.storage().binary(_archive(path, previous)).replace(b"\r\n", b"\n")
        if hashlib.sha256(page).hexdigest() != previous:
            raise ValueError("journal page checksum mismatch")


def evidence_key(files: dict, document_review: str = "") -> str:
    encoded = json.dumps([files, document_review], sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def relation_records(entry):
    for relation in entry.get("doc_relations", []):
        details = {k: entry[k] for k in ("rule", "decision", "reason", "by", "date") if entry.get(k)}
        yield {**relation, **details}


def add_evidence(index: dict, entries, *, appending: bool = False) -> None:
    retired = set()
    for entry in entries:
        rule = entry.get("rule")
        files = entry.get("files")
        for key in entry.get("retire_doc_relations", []):
            if appending:
                index.get("@arch4docs", {}).pop(key, None)
            else:
                retired.add(key)
        for relation in relation_records(entry):
            relations = index.setdefault("@arch4docs", {})
            if appending or (relation["key"] not in relations and relation["key"] not in retired):
                relations[relation["key"]] = relation
        # Rebuild reads newest first. Appends arrive in chronological order.
        # A later ordinary note also supersedes a prior risk review.
        if rule in ("CMP-02", "DEC-03") and entry.get("decision"):
            reviews = index.setdefault("@risk", {})
            if appending or rule not in reviews:
                reviews[rule] = {k: entry.get(k) for k in ("review_token", "decision", "reason", "date")}
        if isinstance(rule, str) and rule and entry.get("decision") and isinstance(files, dict) and files:
            key = evidence_key(files, entry.get("document_review", ""))
            index.setdefault(rule, {})[key] = files


def decision_index(path: Path, head: bytes, *, write: bool) -> dict:
    """Load a derived index for exactly this head, or rebuild it from the journal."""
    key = hashlib.sha256(head).hexdigest()
    try:
        pages = _page_stamp(path)
        cache = _index_path(path)
    except (OSError, RuntimeError):
        index: dict = {}
        add_evidence(index, newest(path, head))
        return index
    cached = _DECISION_INDEX_CACHE.get(cache)
    if cached is not None and cached[:2] == (key, pages):
        return cached[2]
    try:
        record = json.loads(gzip.decompress(ports.storage().binary(cache)))
        if record["format"] == _INDEX_FORMAT and record["head"] == key and record["pages"] == pages:
            index = record["rules"]
            if isinstance(index, dict) and all(
                isinstance(rows, dict) and all(isinstance(files, dict) for files in rows.values())
                for rows in index.values()
            ):
                for relation in index.get("@arch4docs", {}).values():
                    validate_relation(relation)
                _remember_index(cache, key, pages, index)
                return index
    except (OSError, EOFError, ValueError, TypeError, KeyError, zlib.error):
        pass
    index = {}
    add_evidence(index, newest(path, head))
    if head:
        _remember_index(cache, key, pages, index)
        if write:
            _write_index(cache, key, pages, index)
    return index


def _page_stamp(path: Path) -> str:
    """Detect edits to immutable pages without opening their contents."""
    archive = path.parent / "archive" / path.stem
    digest = hashlib.sha256()
    for page in sorted(archive.glob("*.jsonl")):
        stat = page.stat()
        digest.update(repr((page.name, stat.st_ino, stat.st_size,
                            stat.st_mtime_ns, stat.st_ctime_ns)).encode())
    return digest.hexdigest()


def _index_path(path: Path) -> Path:
    cache = ports.files().cache_dir()
    key = hashlib.sha256(os.fsencode(path.resolve())).hexdigest()
    return cache / "cleararch" / "decisions" / (key + ".json.gz")


def _remember_index(cache: Path, key: str, pages: str, index: dict) -> None:
    if len(_DECISION_INDEX_CACHE) >= 8 and cache not in _DECISION_INDEX_CACHE:
        _DECISION_INDEX_CACHE.pop(next(iter(_DECISION_INDEX_CACHE)), None)
    _DECISION_INDEX_CACHE[cache] = key, pages, index


def save_decision_index(path: Path, head: bytes, index: dict) -> None:
    try:
        cache = _index_path(path)
        pages = _page_stamp(path)
    except (OSError, RuntimeError):
        return
    key = hashlib.sha256(head).hexdigest()
    _remember_index(cache, key, pages, index)
    _write_index(cache, key, pages, index)


def _write_index(cache: Path, key: str, pages: str, index: dict) -> None:
    record = {"format": _INDEX_FORMAT, "head": key, "pages": pages, "rules": index}
    body = json.dumps(record, separators=(",", ":")).encode()
    try:
        atomic_write(cache, gzip.compress(body, mtime=0))
    except OSError:
        pass  # optional; the authoritative journal can always rebuild it


def version_window(versions: list[str]) -> dict:
    return {"saved": versions[-10:], "saved_total": len(versions)}


def version_summary(versions: list[str]) -> str:
    window = version_window(versions)
    suffix = f" ({len(versions)} total)" if len(versions) > len(window["saved"]) else ""
    return (", ".join(window["saved"]) or "none") + suffix
