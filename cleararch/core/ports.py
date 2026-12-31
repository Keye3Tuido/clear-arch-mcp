"""Narrow interfaces used by checks. The composition root supplies immutable defaults.

A test or embedding application can override them for its own execution context.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ContextManager, Iterator, Protocol

from .graph import Graph
from cleararch.domain.model import Violation


class VcsError(RuntimeError):
    """A git command failed or the directory is not a work tree."""


class PluginError(RuntimeError):
    """A language plugin could not be run or returned invalid output."""


class Repository(Protocol):
    def in_work_tree(self, root: Path) -> bool: ...
    def has_commits(self, root: Path) -> bool: ...
    def repo_top(self, root: Path) -> Path: ...
    def submodules(self, root: Path) -> list[str]: ...
    def is_project_root(self, root: Path) -> bool: ...


class Worktree(Protocol):
    def changed(self, root: Path, base: str = "HEAD") -> list[str]: ...
    def staged(self, root: Path) -> list[str]: ...
    def staged_tree(self, root: Path) -> ContextManager[Path]: ...


class RevisionHistory(Protocol):
    def run(self, root: Path, *args: str) -> str: ...
    def commits(self, root: Path, days: int) -> list[list[str]] | None: ...
    def added_files(self, root: Path, base: str = "HEAD", *, staged: bool = False) -> list[str]: ...
    def tags(self, root: Path) -> list[tuple[str, str]]: ...


class Storage(Protocol):
    def default_home(self) -> Path: ...
    def text(self, path: Path) -> str: ...
    def binary(self, path: Path) -> bytes: ...
    def lines(self, path: Path) -> Iterator[bytes]: ...
    def source(self, root: Path, relative: Path, limit: int) -> bytes: ...
    def atomic_write(self, path: Path, data: bytes | str) -> None: ...
    def config_lock(self, root: Path, wait: float) -> ContextManager: ...


class DocumentStorage(Protocol):
    def document_digest(self, root: Path, relative: Path) -> str: ...
    def replace_document(self, root: Path, relative: Path, old: str, data: bytes) -> None: ...
    def export_documents(self, root: Path, folder: Path, expected: dict[str, str],
                         name: str, data: bytes) -> None: ...


class LockTimeout(TimeoutError):
    """A concurrent configuration update did not finish in time."""


@dataclass(frozen=True)
class Resolution:
    """One import target, independent of language-specific plugin JSON."""
    file: str | None = None
    inferred: bool = False
    candidates: tuple[str, ...] = ()
    libraries: tuple[str, ...] = ()
    unverified: str = ""


class PluginCatalog(Protocol):
    def source_language(self, root: Path, path: str) -> str | None: ...
    def project_notes(self, root: Path) -> list[str]: ...
    def discover(self, paths: list[Path] | None = None, *, root: Path | None = None) -> dict[str, Any]: ...
    def select(self, available: dict, root: Path, languages: list[str], files: list[str]) -> list: ...
    def partition(self, plugins: list, files: list[str]) -> dict[str, list[str]]: ...


class PluginRunner(Protocol):
    def extract(self, plugin: Any, root: Path, files: list[str]) -> Graph: ...
    def document_preview(self, root: Path, name: str, raw: bytes) -> Graph: ...
    def checks(self, plugin: Any, root: Path, files: list[str], config: dict) -> list[Violation]: ...
    def resolve(self, plugin: Any, root: Path, src: str, specs: list[str]) -> dict[str, Resolution]: ...


class Plugins(PluginCatalog, PluginRunner, Protocol):
    """One configured host supplies both discovery and execution."""


class Files(Protocol):
    def cache_dir(self) -> Path: ...
    def list_files(self, root: Path) -> list[str]: ...
    def build_links(self, root: Path, files: list[str]) -> tuple[list[dict], int]: ...
    def deploy_units(self, files: list[str]) -> list[str]: ...


@dataclass(frozen=True)
class Ports:
    repository: Repository
    worktree: Worktree
    history: RevisionHistory
    plugins: Plugins
    files: Files
    storage: Storage
    documents: DocumentStorage


# Initialized once during package import. New threads always have a usable default.
DEFAULT: Ports
_OVERRIDE: ContextVar[Ports | None] = ContextVar("cleararch_ports", default=None)
_INVENTORY: ContextVar[dict[Path, list[str]] | None] = ContextVar("cleararch_inventory", default=None)


@contextmanager
def file_snapshot():
    """Share one directory listing across the graph, coverage, and metrics of a read pass."""
    token = _INVENTORY.set({})
    try:
        yield
    finally:
        _INVENTORY.reset(token)


def inventory(root: Path) -> list[str]:
    """Callers treat this list as read-only. Never carry it into another check or edit."""
    snapshot = _INVENTORY.get()
    if snapshot is None:
        return files().list_files(root)
    if root not in snapshot:
        snapshot[root] = files().list_files(root)
    return snapshot[root]


def configure(ports: Ports) -> Token:
    """Use this binding in the current context until reset with its returned token."""
    return _OVERRIDE.set(ports)


def reset(token: Token) -> None:
    _OVERRIDE.reset(token)


def current() -> Ports:
    return _OVERRIDE.get() or DEFAULT


def repository() -> Repository:
    return current().repository


def worktree() -> Worktree:
    return current().worktree


def vcs() -> RevisionHistory:
    return current().history


def plugins() -> Plugins:
    return current().plugins


def files() -> Files:
    return current().files


def storage() -> Storage:
    return current().storage
