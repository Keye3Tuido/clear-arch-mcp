"""Composition root: connect the use cases to their infrastructure."""
from __future__ import annotations

from cleararch.infra import files, git, plugins
from cleararch.core import ports


def configure() -> None:
    ports.configure(ports.Ports(vcs=git, plugins=plugins, files=files))


def configure_cli() -> None:
    """Plug the outer-layer commands into the CLI (imported lazily: only CLI runs need it)."""
    from cleararch import commands
    from cleararch.adapters import cli
    cli.register(commands.COMMANDS)
