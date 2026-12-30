"""Frameworks: MCP server, installer, updater, agent client configs and git hook setup."""
from pathlib import Path

from cleararch.domain.version import __version__ as __version__


def running_package() -> Path:
    """Package whose version is advertised by this server and copied by the installer."""
    return Path(__file__).resolve().parent.parent
