#!/usr/bin/env python3
"""Install cleararch for this user from a source checkout or an unpacked release.

    python3 install.py            # install and register the MCP server in detected agents
    python3 install.py --help     # options (same as `cleararch install`)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cleararch.adapters.cli import main  # noqa: E402

sys.exit(main(["install", *sys.argv[1:]]))
