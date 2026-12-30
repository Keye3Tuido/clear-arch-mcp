"""Language plugin locations and per-user trust for executable project tools."""
from __future__ import annotations

import os
from hashlib import sha256
from pathlib import Path

from cleararch.core.ports import PluginError
from .storage import atomic_write, default_home

PLUGIN_PATH_ENV = "CLEARARCH_PLUGIN_PATH"
BUNDLED = Path(__file__).resolve().parent.parent / "plugins" / "languages"


def project_dir(root: Path) -> Path:
    return root.resolve() / ".cleararch" / "plugins"


def _marker(root: Path) -> Path:
    key = sha256(os.fsencode(root.resolve())).hexdigest()
    return default_home() / "plugin-trust" / key


def trusted(root: Path) -> bool:
    marker = _marker(root)
    try:
        return (not marker.is_symlink() and not marker.resolve().is_relative_to(root.resolve())
                and marker.read_bytes() == os.fsencode(root.resolve()))
    except OSError:
        return False


def set_trust(root: Path, enabled: bool) -> None:
    """One atomic grant per canonical checkout path. Nothing is written to the checkout."""
    marker = _marker(root)
    if not enabled:
        marker.unlink(missing_ok=True)
        return
    directory = project_dir(root)
    if not directory.is_dir() or directory.resolve() != directory:
        raise PluginError(f"expected a local project plugin directory at {directory}")
    if marker.resolve().is_relative_to(root.resolve()):
        raise PluginError("store CLEARARCH_HOME outside the project before trusting plugins")
    atomic_write(marker, os.fsencode(root.resolve()))


def project_notes(root: Path) -> list[str]:
    directory = project_dir(root)
    if not directory.is_dir():
        return []
    if directory.resolve() != directory:
        return ["Skipped linked .cleararch/plugins directory. Use a local directory for project plugins."]
    if not trusted(root):
        return ["Skipped untrusted .cleararch/plugins. Analysis may be incomplete. "
                "After reviewing the executable plugins, a person can run 'cleararch plugins trust' "
                "in the project root."]
    return []


def search_path(root: Path | None = None) -> list[Path]:
    paths = [Path(p).expanduser() for p in os.environ.get(PLUGIN_PATH_ENV, "").split(os.pathsep) if p]
    if root is not None:
        directory = project_dir(root)
        if directory.is_dir() and directory.resolve() == directory and trusted(root):
            paths.append(directory)
    personal = default_home() / "plugins"
    # A relative or project-local CLEARARCH_HOME must not turn repository files into user tools.
    if root is None or not personal.resolve().is_relative_to(root.resolve()):
        paths.append(personal)
    return [*paths, BUNDLED]
