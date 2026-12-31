"""Locate arch.yml and load it through the configured storage implementation."""
from __future__ import annotations

from pathlib import Path

from . import autoconfig, baseline, ports
from .config import CONFIG_NAME, Config, ConfigError, parse
from .yamlsubset import YamlError, loads


def find_root(start: Path) -> Path | None:
    """Walk up from ``start`` to the nearest directory holding ``arch.yml``, but never past
    the top of the git work tree (a directory containing ``.git``), so a stray arch.yml in
    a parent folder cannot capture an unrelated repository."""
    start = start.resolve()
    for d in [start, *start.parents]:
        if (d / CONFIG_NAME).is_file():
            return d
        if (d / ".git").exists():
            return None
    return None


def load_data(root: Path) -> dict:
    path = root / CONFIG_NAME
    if not path.is_file():
        raise ConfigError(f"{CONFIG_NAME} not found in {root}")
    try:
        data = loads(ports.storage().text(path))
    except YamlError as e:
        raise ConfigError(f"{CONFIG_NAME}: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError("top level must be a mapping")
    return data


def load(root: Path) -> Config:
    return parse(load_data(root), root)


def prepare_index(root: Path, tree: Path, sources: list[str]) -> list[str]:
    """Use local metadata only when absent from the index. Refresh against staged sources."""
    storage = ports.storage()
    for relative in (Path(CONFIG_NAME), baseline.BASELINE_PATH):
        if not (tree / relative).is_file() and (root / relative).is_file():
            storage.atomic_write(tree / relative, storage.binary(root / relative))
    data = load_data(tree)
    parse(data, tree)  # Reject malformed staged policy before refreshing any components.
    data, changes = autoconfig.refresh(data, sources)
    if not changes:
        return []
    storage.atomic_write(tree / CONFIG_NAME, autoconfig.dump(data))
    return [*changes, "arch.yml was updated for staged source directories; review and stage it "
            "(git add arch.yml) so the commit includes the new layout"]


