"""List the project's source files once, so every plugin sees the same file set.

Inside a git work tree this is tracked plus untracked-but-not-ignored files. Outside git
it walks the directory, excluding repository and tool metadata.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import git as gitchanges
from .build import deploy_units, links as build_links  # noqa: F401  (Files port)

METADATA = {".git", ".hg", ".svn", ".cleararch"}


def cache_dir() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")


def list_files(root: Path) -> list[str]:
    try:
        return sorted(p for p in gitchanges.all_files(root)
                      if not p.startswith(".cleararch/plugins/") and (root / p).is_file())
    except gitchanges.GitError:
        return walk(root)


def walk(root: Path) -> list[str]:
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in METADATA
                             and not (Path(dirpath) / d / "pyvenv.cfg").is_file())
        base = Path(dirpath).relative_to(root)
        out.extend((base / f).as_posix() for f in filenames)
    return sorted(out)
