"""Baseline of accepted existing violations, so checks only block new problems.

Entries are keyed by rule, file and subject (not line), so edits that shift lines do not
turn old violations into new ones. The baseline is meant to shrink: ``prune`` drops
entries that no longer occur, and adding entries is an explicit, human-run step.
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

from . import ports
from cleararch.domain.changes import intersects
from cleararch.domain.model import Violation

BASELINE_PATH = Path(".cleararch") / "baseline.json"
FORMAT = 1


def touches(scope: set[str]):
    """A finding belongs to a change if its origin or any evidence file is in scope."""
    matches = intersects(scope)

    def relevant(finding: Violation) -> bool:
        return finding.file in scope or matches(finding.files)

    return relevant


def load(root: Path) -> set[str]:
    path = root / BASELINE_PATH
    if not path.is_file():
        return set()
    try:
        data = json.loads(ports.storage().text(path))
    except json.JSONDecodeError as e:
        raise ValueError(f"{path}: invalid JSON ({e})") from e
    if not isinstance(data, dict) or data.get("format") != FORMAT or not isinstance(data.get("entries"), list):
        raise ValueError(f"{path}: unsupported baseline format")
    return {str(k) for k in data["entries"]}


def save(root: Path, keys: Iterable[str]) -> Path:
    path = root / BASELINE_PATH
    body = json.dumps({"format": FORMAT, "entries": sorted(set(keys))}, indent=2, ensure_ascii=False) + "\n"
    ports.storage().atomic_write(path, body)
    return path


def split(violations: Iterable[Violation], baseline: set[str]) -> tuple[list[Violation], list[Violation]]:
    """Return (new, known). Expired exceptions are never hidden by the baseline."""
    new: list[Violation] = []
    known: list[Violation] = []
    for v in violations:
        (known if v.key in baseline and v.rule != "EXC-01" else new).append(v)
    return new, known


def prune(baseline: set[str], current: Iterable[Violation]) -> set[str]:
    """Keep only entries that still occur. Only valid after a full check."""
    return baseline & {v.key for v in current}
