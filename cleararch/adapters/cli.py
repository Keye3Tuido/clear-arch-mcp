"""Command-line entry point. Translates arguments into core.service calls and formats results.

Exit codes: 0 passed, 1 blocking violations found, 2 usage, configuration or tool error.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Callable, Protocol

from cleararch.core import config, configstore
from cleararch.domain.version import __version__

from .project_commands import EXIT_OK, EXIT_BLOCKING, EXIT_ERROR, ProjectCommands


class CommandSet(Protocol):
    """Extra commands plugged in by the main component (install, update, mcp, setup...).

    The CLI owns this interface so it never imports outer layers itself."""
    @property
    def errors(self) -> tuple[type[Exception], ...]: ...

    def add(self, sub, cmd: Callable) -> None: ...

    def run(self, args: argparse.Namespace, root: Callable[[], Path]) -> int | None: ...


_project = ProjectCommands()
_extensions: list[CommandSet] = []


def register(commands: CommandSet) -> None:
    if commands not in _extensions:
        _extensions.append(commands)


def _root(arg: str | None) -> Path:
    if arg:
        return Path(arg).expanduser().resolve()
    # No arch.yml yet: use the current directory; the service finds the git top and
    # creates an auto-maintained arch.yml, exactly as the MCP tools do.
    return configstore.find_root(Path.cwd()) or Path.cwd().resolve()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cleararch", description="Check architecture rules for a project.")
    p.add_argument("--version", action="version", version=f"cleararch {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def cmd(name: str, help_: str, fmt: bool = True) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_, description=help_)
        sp.add_argument("--root", help=f"project root (default: nearest directory with {config.CONFIG_NAME})")
        if fmt:
            sp.add_argument("--format", choices=["text", "agent", "json"], default="text")
        return sp

    _project.add(sub, cmd)
    for ext in _extensions:
        ext.add(sub, cmd)
    return p


def run(args: argparse.Namespace) -> int:
    def get_root() -> Path:
        return _root(getattr(args, "root", None))

    for ext in _extensions:
        handled = ext.run(args, get_root)
        if handled is not None:
            return handled
    return _project.run(args, get_root)


def main(argv: list[str] | None = None) -> int:
    """Parse and run project commands and any registered extensions."""
    args = build_parser().parse_args(argv)
    errors = _project.errors + tuple(error for ext in _extensions for error in ext.errors)
    try:
        return run(args)
    except errors as e:
        print(f"cleararch: error: {e}", file=sys.stderr)
        return EXIT_ERROR
