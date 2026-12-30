"""Read arch.yml from disk. The domain only parses; reading files is a use-case concern."""
from __future__ import annotations

from pathlib import Path

from . import ports
from cleararch.domain.config import CONFIG_NAME, Config, ConfigError, parse
from cleararch.domain.yamlsubset import YamlError, loads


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


