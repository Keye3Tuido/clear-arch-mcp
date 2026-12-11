#!/usr/bin/env python3
"""Build the release assets that `cleararch update` downloads.

    python3 scripts/build_release.py [--tag v0.2.0] [--out-dir dist]

Writes dist/cleararch.zip. Upload it to the GitHub release of the tag; GitHub publishes
its SHA-256 digest, which updates verify.
"""
import argparse
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def version() -> str:
    text = (ROOT / "cleararch" / "domain" / "version.py").read_text(encoding="utf-8")
    return re.search(r'__version__ = "([^"]+)"', text).group(1)


def _files(base: Path) -> list[Path]:
    return sorted(p for p in base.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo"))


def build(path: Path, top: str, v: str) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{top}/VERSION", v + "\n")
        for extra in ("README.md", "LICENSE", "install.py"):
            z.write(ROOT / extra, f"{top}/{extra}")
        for p in _files(ROOT / "cleararch"):
            z.write(p, f"{top}/{p.relative_to(ROOT).as_posix()}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag")
    ap.add_argument("--out-dir", default=str(ROOT / "dist"))
    args = ap.parse_args()
    v = version()
    if args.tag and args.tag.lstrip("v") != v:
        print(f"tag {args.tag} does not match cleararch version {v}", file=sys.stderr)
        return 1
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    build(out / "cleararch.zip", "cleararch", v)
    print(out / "cleararch.zip")
    return 0


if __name__ == "__main__":
    sys.exit(main())
