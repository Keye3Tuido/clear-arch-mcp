#!/usr/bin/env python3
"""Build the release assets that `cleararch update` downloads.

    python3 scripts/build_release.py [--tag v0.2.0] [--out-dir dist]

Writes dist/cleararch.zip and dist/clear-archcheck.zip. The second one exists only so
that 0.1.0 installs (then named archcheck) can update themselves: it holds the bridge in
scripts/legacy_bridge plus the cleararch package. Upload both to the GitHub release of
the tag; GitHub publishes their SHA-256 digests, which updates verify.
"""
import argparse
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def version() -> str:
    text = (ROOT / "cleararch" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__ = "([^"]+)"', text).group(1)


def _files(base: Path) -> list[Path]:
    return sorted(p for p in base.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo"))


def build(path: Path, top: str, v: str, bridge: bool) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{top}/VERSION", v + "\n")
        for extra in ("README.md", "LICENSE", "install.py"):
            z.write(ROOT / extra, f"{top}/{extra}")
        for p in _files(ROOT / "cleararch"):
            z.write(p, f"{top}/{p.relative_to(ROOT).as_posix()}")
        if bridge:
            base = ROOT / "scripts" / "legacy_bridge"
            for p in _files(base):
                text = p.read_text(encoding="utf-8")
                if p.name == "__init__.py" and p.parent.name == "archcheck":
                    text = text.replace('"0.0.0"', f'"{v}"')
                z.writestr(f"{top}/{p.relative_to(base).as_posix()}", text)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag")
    ap.add_argument("--out-dir", default=str(ROOT / "dist"))
    args = ap.parse_args()
    v = version()
    if args.tag and args.tag.lstrip("v") != v:
        print(f"tag {args.tag} does not match cleararch.__version__ {v}", file=sys.stderr)
        return 1
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    build(out / "cleararch.zip", "cleararch", v, bridge=False)
    build(out / "clear-archcheck.zip", "clear-archcheck", v, bridge=True)
    print(out / "cleararch.zip")
    print(out / "clear-archcheck.zip")
    return 0


if __name__ == "__main__":
    sys.exit(main())
