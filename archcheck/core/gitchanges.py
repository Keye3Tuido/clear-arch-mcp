"""List changed files with git. Read-only: never stages, commits or changes refs.

All paths are relative to ``root``, which may be a subdirectory of the repository
(``--relative`` limits diffs to it; ``ls-files`` is relative to the working directory).
"""
from __future__ import annotations

import subprocess
from pathlib import Path


class GitError(RuntimeError):
    pass


def _git(root: Path, *args: str) -> str:
    try:
        proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                              timeout=30, check=False)
    except FileNotFoundError as e:
        raise GitError("git is not installed") from e
    if proc.returncode != 0:
        raise GitError(proc.stderr.strip() or f"git {' '.join(args)} failed")
    return proc.stdout


def _paths(out: str) -> list[str]:
    return sorted({p for p in out.split("\0") if p})


def has_commits(root: Path) -> bool:
    try:
        _git(root, "rev-parse", "--verify", "-q", "HEAD")
        return True
    except GitError:
        return False


def staged(root: Path) -> list[str]:
    return _paths(_git(root, "diff", "--cached", "--relative", "--name-only", "-z", "--diff-filter=ACMR"))


def unstaged(root: Path) -> list[str]:
    """Tracked files whose work-tree content differs from the index."""
    return _paths(_git(root, "diff", "--relative", "--name-only", "-z", "--diff-filter=ACMR"))


def changed(root: Path, base: str = "HEAD") -> list[str]:
    """Files changed in the work tree and index relative to ``base``, plus untracked files."""
    if base.startswith("-"):
        raise GitError(f"invalid base revision: {base!r}")
    if has_commits(root) or base != "HEAD":
        tracked = _git(root, "diff", "--relative", "--name-only", "-z", "--diff-filter=ACMR", base, "--")
    else:
        tracked = _git(root, "diff", "--cached", "--relative", "--name-only", "-z", "--diff-filter=ACMR")
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z")
    return sorted(set(_paths(tracked)) | set(_paths(untracked)))
