"""Architecture rule checker. Standard library only, except the optional MCP server.

Importing the package is the composition root: it connects the use cases to git and the
language plugins, and plugs the outer-layer commands (mcp, install, update, setup) into
the CLI, so every entry point, old launchers included, sees the full command set.
"""

from cleararch.domain.version import __version__
from cleararch import wiring as _wiring

_wiring.configure()
_wiring.configure_cli()

__all__ = ["__version__"]
