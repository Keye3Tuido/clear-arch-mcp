"""Composition root: connect the use cases to their infrastructure."""
from __future__ import annotations

from cleararch.infra import files, git, plugins, storage
from cleararch.core import ports


def configure() -> None:
    ports.DEFAULT = ports.Ports(repository=git, worktree=git, history=git, plugins=plugins,
                                files=files, storage=storage, documents=storage)


def configure_cli() -> None:
    """Plug the outer-layer commands into the CLI (imported lazily: only CLI runs need it)."""
    from cleararch import commands
    commands.register()
