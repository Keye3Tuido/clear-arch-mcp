"""Interfaces the use cases need from the outside world, and the errors they raise.

Use cases never import git or plugin code. ``cleararch/wiring.py`` (the main component)
plugs implementations from ``cleararch.infra`` in with ``configure`` when the package is
imported; tests may plug in fakes the same way.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from cleararch.domain.model import Graph, Violation


class VcsError(RuntimeError):
    """A git command failed or the directory is not a work tree."""


class PluginError(RuntimeError):
    """A language plugin could not be run or returned invalid output."""


class Vcs(Protocol):
    def run(self, root: Path, *args: str) -> str: ...
    def in_work_tree(self, root: Path) -> bool: ...
    def has_commits(self, root: Path) -> bool: ...
    def repo_top(self, root: Path) -> Path: ...
    def changed(self, root: Path, base: str = "HEAD") -> list[str]: ...
    def staged(self, root: Path) -> list[str]: ...
    def all_files(self, root: Path) -> list[str]: ...
    def submodules(self, root: Path) -> list[str]: ...
    def snapshot_index(self, root: Path, dest: Path) -> Path: ...
    def is_project_root(self, root: Path) -> bool: ...
    def commits(self, root: Path, days: int) -> list[list[str]] | None: ...
    def added_files(self, root: Path, base: str = "HEAD") -> list[str]: ...
    def tags(self, root: Path) -> list[tuple[str, str]]: ...


class Plugins(Protocol):
    def discover(self, paths: list[Path] | None = None) -> dict[str, Any]: ...
    def select(self, available: dict, root: Path, languages: list[str], files: list[str]) -> list: ...
    def partition(self, plugins: list, files: list[str]) -> dict[str, list[str]]: ...
    def extract(self, plugin: Any, root: Path, files: list[str]) -> Graph: ...
    def checks(self, plugin: Any, root: Path, files: list[str], config: dict) -> list[Violation]: ...
    def resolve(self, plugin: Any, root: Path, src: str, specs: list[str]) -> dict[str, dict]: ...


class Files(Protocol):
    def cache_dir(self) -> Path: ...
    def list_files(self, root: Path) -> list[str]: ...
    def build_links(self, root: Path, files: list[str]) -> tuple[list[dict], int]: ...
    def deploy_units(self, files: list[str]) -> list[str]: ...


@dataclass
class Ports:
    vcs: Vcs
    plugins: Plugins
    files: Files


_ports: Ports | None = None


def configure(ports: Ports) -> None:
    global _ports
    _ports = ports


def _get() -> Ports:
    if _ports is None:
        raise RuntimeError("cleararch ports are not configured; import the cleararch package")
    return _ports


def vcs() -> Vcs:
    return _get().vcs


def plugins() -> Plugins:
    return _get().plugins


def files() -> Files:
    return _get().files
