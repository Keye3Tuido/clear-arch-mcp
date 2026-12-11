"""Saved component metrics per release (MET-07)."""
from __future__ import annotations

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
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"format": 1, "version": version,
                       "components": {n: m.__dict__ for n, m in sorted(metrics.items())}},
                      indent=2, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    return path


def load(root: Path, version: str) -> dict[str, float | None]:
    data = json.loads(_history_path(root, version).read_text(encoding="utf-8"))
    return {n: c.get("distance") for n, c in data["components"].items()}


