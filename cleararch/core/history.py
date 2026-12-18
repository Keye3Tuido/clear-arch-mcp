"""Release metrics and bounded project journals."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from cleararch.domain.model import ComponentMetrics

HISTORY_DIR = Path(".cleararch") / "metrics"
_VERSION = re.compile(r"[A-Za-z0-9._-]+$")


def _history_path(root: Path, version: str) -> Path:
    if not _VERSION.match(version):
        raise ValueError(f"version may contain only letters, digits, '.', '_' and '-': {version!r}")
    return root / HISTORY_DIR / f"{version}.json"


def save(root: Path, version: str, metrics: dict[str, ComponentMetrics]) -> Path:
    path = _history_path(root, version)
    body = json.dumps({"format": 1, "version": version,
                       "components": {n: m.__dict__ for n, m in sorted(metrics.items())}},
                      indent=2, ensure_ascii=False) + "\n"
    atomic_write(path, body.encode())
    return path


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def load(root: Path, version: str) -> dict[str, float | None]:
    data = json.loads(_history_path(root, version).read_text(encoding="utf-8"))
    return {n: c.get("distance") for n, c in data["components"].items()}


# Each journal is a chain of immutable pages with a single mutable head.
# Publish the head last so a failed batch never becomes partially visible.
PAGE_BYTES = 64 * 1024


def _line(record: dict) -> bytes:
    return (json.dumps(record, ensure_ascii=False) + "\n").encode()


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


def append(path: Path, entries: list[dict]) -> None:
    """Caller holds the project lock. Re-page legacy logs on their next write."""
    page = bytearray()

    def add(line):
        if len(page) + len(line) > PAGE_BYTES:
            key = hashlib.sha256(page).hexdigest()
            atomic_write(_archive(path, key), bytes(page))
            page[:] = _line({"previous": key})
        page.extend(line)

    if path.exists():
        with path.open("rb") as old:
            for line in old:
                for row in _rows(line.rstrip(b"\r\n") + b"\n"):
                    add(row)
    for entry in entries:
        for row in _rows(_line(entry)):
            add(row)
    atomic_write(path, bytes(page))


def newest(path: Path):
    """Read only as far back as needed, including pre-rotation JSONL files."""
    if not path.exists():
        return
    page = path.read_bytes()
    fragments = []
    while True:
        previous = None
        for line in reversed(page.splitlines()):
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    continue
                if "previous" in row:
                    previous = row["previous"]
                    continue
                if "fragment" in row:
                    fragments.append(row["fragment"])
                    if not row.get("first"):
                        continue
                    line = "".join(reversed(fragments))
                    fragments.clear()
                    row = json.loads(line)
                if isinstance(row, dict):
                    yield row
            except ValueError:
                continue  # tolerate malformed legacy lines
        if not previous:
            return
        page = _archive(path, previous).read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(page).hexdigest() != previous:
            raise ValueError("journal page checksum mismatch")


def version_window(versions: list[str]) -> dict:
    return {"saved": versions[-10:], "saved_total": len(versions)}


def version_summary(versions: list[str]) -> str:
    window = version_window(versions)
    suffix = f" ({len(versions)} total)" if len(versions) > len(window["saved"]) else ""
    return (", ".join(window["saved"]) or "none") + suffix
