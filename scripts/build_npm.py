#!/usr/bin/env python3
"""Assemble the npm package in dist/npm (publish with: npm publish ./dist/npm).

The package holds the cleararch Python package and a small Node launcher, so
``npx cleararch ...`` works wherever Python 3.10+ is installed. Its version always
equals cleararch's version.
"""
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    v = re.search(r'__version__ = "([^"]+)"', (ROOT / "cleararch/domain/version.py").read_text()).group(1)
    out = ROOT / "dist" / "npm"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    shutil.copytree(ROOT / "cleararch", out / "cleararch",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    shutil.copytree(ROOT / "npm" / "bin", out / "bin")
    for f in ("README.md", "LICENSE"):
        shutil.copy2(ROOT / f, out / f)
    (out / "VERSION").write_text(v + "\n")
    (out / "package.json").write_text(json.dumps({
        "name": "cleararch",
        "version": v,
        "description": "Language-neutral architecture rule checker for AI-assisted coding",
        "license": "MIT",
        "author": "Keye3Tuido",
        "repository": {"type": "git", "url": "git+https://github.com/Keye3Tuido/clear-arch-mcp.git"},
        "bin": {"cleararch": "bin/cleararch.js"},
        "files": ["bin/", "cleararch/", "VERSION", "README.md", "LICENSE"],
        "engines": {"node": ">=18"},
    }, indent=2) + "\n")
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
