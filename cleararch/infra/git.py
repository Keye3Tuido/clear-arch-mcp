"""List changed files with git. Read-only: never stages, commits or changes refs.

All paths are relative to ``root``, which may be a subdirectory of the repository
(``--relative`` limits diffs to it; ``ls-files`` is relative to the working directory).
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from cleararch.core.autoconfig import PROJECT_MARKERS


from cleararch.core.ports import VcsError as GitError  # noqa: E402  (the port's error type)


def _possible_repository(root: Path) -> bool:
    """Avoid spawning Git for every inventory and history query in a standalone collection.

    A worktree can have a .git file, a parent repository, or an explicit Git environment.
    Check every time so initializing Git during a live MCP session takes effect immediately.
    """
    if os.environ.get("GIT_DIR") or os.environ.get("GIT_WORK_TREE"):
        return True
    return any((p / ".git").exists() or ((p / "HEAD").is_file() and (p / "objects").is_dir())
               for p in (root, *root.parents))


def _git(root: Path, *args: str) -> str:
    if not _possible_repository(root):
        raise GitError("not a git repository")
    try:
        proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                              timeout=30, check=False)
    except FileNotFoundError as e:
        raise GitError("git is not installed") from e
    if proc.returncode != 0:
        msg = (proc.stderr.decode("utf-8", "replace").strip().splitlines() or [f"git {' '.join(args)} failed"])[0]
        raise GitError(msg[:300])
    # Text mode translates carriage returns, including ones inside NUL-delimited paths.
    return proc.stdout.decode("utf-8", "surrogateescape")


def _paths(out: str) -> list[str]:
    return sorted({p for p in out.split("\0") if p})


def in_work_tree(root: Path) -> bool:
    try:
        return _git(root, "rev-parse", "--is-inside-work-tree").strip() == "true"
    except GitError:
        return False


def has_commits(root: Path) -> bool:
    try:
        _git(root, "rev-parse", "--verify", "-q", "HEAD")
        return True
    except GitError:
        return False


def staged(root: Path) -> list[str]:
    return _paths(_git(root, "diff", "--cached", "--relative", "--name-only", "-z", "--no-renames", "--diff-filter=ACDMT"))


def unstaged(root: Path) -> list[str]:
    """Tracked files whose work-tree content differs from the index."""
    return _paths(_git(root, "diff", "--relative", "--name-only", "-z", "--diff-filter=ACMR"))


def changed(root: Path, base: str = "HEAD") -> list[str]:
    """Files changed in the work tree and index relative to ``base``, plus untracked files."""
    if base.startswith("-"):
        raise GitError(f"invalid base revision: {base!r}")
    if has_commits(root) or base != "HEAD":
        # Include both endpoints. A deletion can invalidate a reference in an untouched file.
        tracked = _git(root, "diff", "--relative", "--name-only", "-z", "--no-renames", "--diff-filter=ACDMT", base, "--")
    else:
        tracked = _git(root, "diff", "--cached", "--relative", "--name-only", "-z", "--no-renames", "--diff-filter=ACDMT")
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z")
    return sorted(set(_paths(tracked)) | set(_paths(untracked)))


def all_files(root: Path) -> list[str]:
    """Tracked and untracked, non-ignored files under ``root``. Raises GitError outside a work tree."""
    return _paths(_git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z"))


def repo_top(root: Path) -> Path:
    return Path(_git(root, "rev-parse", "--show-toplevel").strip()).resolve()


def snapshot_index(root: Path, dest: Path) -> Path:
    """Write the staged (index) version of every file in the repository under ``dest``.

    Returns the path inside ``dest`` that corresponds to ``root``, so a check can run on
    exactly what would be committed. Only writes into ``dest``; the repository is untouched.
    """
    top = repo_top(root)
    prefix = str(dest.resolve()) + "/"
    proc = subprocess.run(["git", "-C", str(top), "checkout-index", "--all", "--force", f"--prefix={prefix}"],
                          capture_output=True, text=True, timeout=120, check=False)
    if proc.returncode != 0:
        raise GitError(proc.stderr.strip() or "git checkout-index failed")
    return dest.resolve() / root.resolve().relative_to(top)


@contextmanager
def staged_tree(root: Path) -> Iterator[Path]:
    """Own the lifetime of the exported index, including failed checks."""
    with tempfile.TemporaryDirectory(prefix="cleararch-index-") as dest:
        yield snapshot_index(root, Path(dest))


def submodules(root: Path) -> list[str]:
    """Paths (relative to ``root``) of git submodules checked out below ``root``."""
    try:
        out = _git(root, "ls-files", "-s", "-z")
    except GitError:
        return []
    return sorted(e.split("\t", 1)[1] for e in out.split("\0") if e.startswith("160000 ") and "\t" in e)


run = _git


def is_project_root(root: Path) -> bool:
    """Only write arch.yml at the top of a git work tree or a directory with a build file."""
    if root == Path.home():
        return False
    if (root / "build.sh").is_file() and (root / "Sources").is_dir():
        return True
    if any((root / m).exists() for m in PROJECT_MARKERS):
        return True
    try:
        top = _git(root, "rev-parse", "--show-toplevel").strip()
    except GitError:
        return False
    return bool(top) and Path(top).resolve() == root.resolve()




def commits(root: Path, days: int) -> list[list[str]] | None:
    """Return [] for a quiet window and None when history cannot be established."""
    if not _possible_repository(root):
        return None
    try:
        proc = subprocess.run(["git", "-C", str(root), "log", f"--since={int(days)}.days",
                               "--no-merges", "--relative", "--name-only", "-z", "--format=%x00%H", "--", "."],
                              capture_output=True, timeout=30, check=True)
        out = os.fsdecode(proc.stdout)
    except (OSError, subprocess.SubprocessError):
        return None
    result = []
    for record in out.split("\0\0"):
        _, _, paths = record.lstrip("\0").partition("\0")
        files = paths.removeprefix("\n").rstrip("\0")
        if files:
            result.append(files.split("\0"))
    return result


def added_files(root: Path, base: str = "HEAD", *, staged: bool = False) -> list[str]:
    """New paths in the index or work tree. An unborn HEAD has an empty base."""
    if staged:
        revision = [base] if has_commits(root) or base != "HEAD" else []
        return _paths(_git(root, "diff", "--cached", "--relative", "--name-only", "-z",
                           "--diff-filter=A", *revision, "--"))
    try:
        if has_commits(root):
            added = _paths(_git(root, "diff", "--relative", "--name-only", "-z", "--diff-filter=A", base, "--"))
        else:
            added = []
        untracked = _paths(_git(root, "ls-files", "--others", "--exclude-standard", "-z"))
    except GitError:
        return []
    return sorted(set(added) | set(untracked))


def tags(root: Path) -> list[tuple[str, str]]:
    """(tag, commit) pairs, oldest first."""
    try:
        out = _git(root, "for-each-ref", "--sort=creatordate",
                   "--format=%(refname:strip=2) %(objectname) %(*objectname)", "refs/tags")
    except GitError:
        return []
    # Annotated tags point to a tag object. Its peeled ID is the commit to compare with HEAD.
    return [(name, peeled or direct) for name, direct, peeled in
            (line.split(" ", 2) for line in out.splitlines())]
