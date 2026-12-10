#!/usr/bin/env python3
"""Build dist/clear-archcheck.zip, the asset that `archcheck update` downloads.

    python3 scripts/build_release.py [--tag v0.2.0]

The tag, when given, must equal archcheck.__version__. Upload the zip to the GitHub
release of that tag; GitHub publishes its SHA-256 digest, which updates verify.
"""
import argparse
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOP = "clear-archcheck"


def version() -> str:
    text = (ROOT / "archcheck" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__ = "([^"]+)"', text).group(1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag")
    ap.add_argument("--out", default=str(ROOT / "dist" / f"{TOP}.zip"))
    args = ap.parse_args()
    v = version()
    if args.tag and args.tag.lstrip("v") != v:
        print(f"tag {args.tag} does not match archcheck.__version__ {v}", file=sys.stderr)
        return 1
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in (ROOT / "archcheck").rglob("*")
                   if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo"))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{TOP}/VERSION", v + "\n")
        for extra in ("README.md", "LICENSE", "install.py"):
            z.write(ROOT / extra, f"{TOP}/{extra}")
        for p in files:
            z.write(p, f"{TOP}/{p.relative_to(ROOT).as_posix()}")
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
