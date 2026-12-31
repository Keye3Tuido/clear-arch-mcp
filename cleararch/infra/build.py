"""Read build definitions to find links between source directories (STR-03).

CMake: ``add_library``/``add_executable`` targets are mapped to the directory of their
CMakeLists.txt; ``target_link_libraries(a ... b)`` links a's directory to b's.
npm workspaces: a package.json ``dependencies`` entry naming another workspace package.
Only links between project directories are reported.
"""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

TARGET = re.compile(r"\badd_(?:library|executable)\s*\(\s*([\w.:+-]+)", re.I)
LINK = re.compile(r"\btarget_link_libraries\s*\(\s*([\w.:+-]+)([^)]*)\)", re.I | re.S)
DEPLOY = ("Dockerfile", "package.json", "pyproject.toml", "setup.py", "pom.xml", "build.gradle", "build.gradle.kts",
          "go.mod", "Cargo.toml", "Package.swift", "AndroidManifest.xml")


def _strip(text: str) -> str:
    return re.sub(r"#[^\n]*", "", text)


def links(root: Path, files: list[str]) -> tuple[list[dict], int]:
    """([{"from", "to", "file", "line"}], number of build targets)."""
    cmake, targets = _cmake_links(root, files)
    npm, packages = _package_links(root, files)
    return cmake + npm, targets + packages


def _cmake_links(root: Path, files: list[str]) -> tuple[list[dict], int]:
    targets: dict[str, str] = {}
    raw = []
    for f in files:
        name = PurePosixPath(f).name
        if name != "CMakeLists.txt":
            continue
        try:
            text = _strip((root / f).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        d = str(PurePosixPath(f).parent)
        for m in TARGET.finditer(text):
            targets[m.group(1)] = d
        for m in LINK.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            for dep in re.findall(r"[\w.:+-]+", m.group(2)):
                if dep.upper() not in ("PUBLIC", "PRIVATE", "INTERFACE"):
                    raw.append((m.group(1), dep, f, line))
    out = [{"from": targets[a], "to": targets[b], "file": f, "line": line}
           for a, b, f, line in raw if a in targets and b in targets and targets[a] != targets[b]]
    return out, len(targets)


def _package_links(root: Path, files: list[str]) -> tuple[list[dict], int]:
    out = []
    pkgs: dict[str, str] = {}
    manifests = []
    for f in files:
        if PurePosixPath(f).name == "package.json" and "/" in f:
            try:
                data = json.loads((root / f).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and data.get("name"):
                pkgs[data["name"]] = str(PurePosixPath(f).parent)
                manifests.append((f, data))
    for f, data in manifests:
        for section in ("dependencies", "peerDependencies"):
            for dep in (data.get(section) or {}):
                if dep in pkgs:
                    out.append({"from": str(PurePosixPath(f).parent), "to": pkgs[dep], "file": f, "line": 0})
    return out, len(pkgs)


def deploy_units(files: list[str]) -> list[str]:
    units = set()
    have = set(files)
    for f in files:
        p = PurePosixPath(f)
        if p.name in ("setup.py", "package.json") and str(p.parent / "__init__.py") in have:
            continue  # a module that happens to be called setup.py, not a package definition
        if p.name in DEPLOY or p.name.startswith("Dockerfile"):
            units.add(str(p.parent))
    return sorted(units)
