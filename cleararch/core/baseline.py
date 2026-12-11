"""Baseline of accepted existing violations, so checks only block new problems.

Entries are keyed by rule, file and subject (not line), so edits that shift lines do not
turn old violations into new ones. The baseline is meant to shrink: ``prune`` drops
entries that no longer occur, and adding entries is an explicit, human-run step.
"""
from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path

from cleararch.domain.model import Violation

BASELINE_PATH = Path(".cleararch") / "baseline.json"
FORMAT = 1


def load(root: Path) -> set[str]:
    path = root / BASELINE_PATH
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"{path}: invalid JSON ({e})") from e
    if not isinstance(data, dict) or data.get("format") != FORMAT or not isinstance(data.get("entries"), list):
        raise ValueError(f"{path}: unsupported baseline format")
    return {str(k) for k in data["entries"]}


def save(root: Path, keys: Iterable[str]) -> Path:
    path = root / BASELINE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"format": FORMAT, "entries": sorted(set(keys))}, indent=2, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".baseline.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    return path


def split(violations: Iterable[Violation], baseline: set[str]) -> tuple[list[Violation], list[Violation]]:
    """Return (new, known). Expired exceptions are never hidden by the baseline."""
    new, known = [], []
    for v in violations:
        (known if v.key in baseline and v.rule != "EXC-01" else new).append(v)
    return new, known


def prune(baseline: set[str], current: Iterable[Violation]) -> set[str]:
    """Keep only entries that still occur. Only valid after a full check."""
    return baseline & {v.key for v in current}
