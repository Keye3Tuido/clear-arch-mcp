"""Scan a project, generate ``arch.yml`` and keep it in step with the source tree.

Generated files carry ``auto: true``: on every refresh, components are added for new
source directories and dropped when their directory no longer holds source files.
Existing components keep whatever layer and public entry they have, so a person can fix
an inferred layer and it stays fixed. ``auto: false`` freezes the file.

Generated files also carry ``confirmed: false``. Until a person sets it to true, rules
that depend on inferred layers are reported as warnings (see ``LAYER_RULES``); rules
that do not depend on layers (cycles, tests, unregistered files) keep their severity.

How components are found: every top-level directory that holds source files is a
source root, except test, third-party and build directories. A root whose name is a
layer keyword (``platform``, ``domain``...) is one component. Otherwise single-child
chains are skipped (``include/jelly`` -> ``include/jelly/*``) and each child directory
holding source files becomes a component. A child whose own subdirectories are layer
keywords (``order/entities``, ``order/web``) is split one level further. Layers come from
name keywords; directories without one are ``unclassified``, which no layer rule uses.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Iterable

from .config import LAYER_RULES, UNCLASSIFIED  # noqa: F401  (LAYER_RULES documented above)

LAYERS = ["entities", "usecases", "adapters", "frameworks", "main", UNCLASSIFIED]

KEYWORDS = {
    "entities": {"entities", "entity", "domain", "model", "models", "core", "kernel", "contracts", "contract",
                 "interfaces", "ports", "abstractions"},
    "usecases": {"usecases", "usecase", "application", "services", "service", "interactors", "interactor",
                 "logic", "business", "workflows"},
    "adapters": {"adapters", "adapter", "controllers", "controller", "presenters", "presenter", "gateways",
                 "gateway", "handlers", "handler", "api", "mappers", "viewmodels", "viewmodel"},
    "frameworks": {"frameworks", "framework", "infrastructure", "infra", "platform", "platforms", "db",
                   "database", "persistence", "storage", "web", "ui", "view", "views", "gui", "hal", "osal",
                   "drivers", "driver", "rendering", "render", "network", "net", "http", "io"},
    "main": {"main", "cmd", "bootstrap", "startup", "entry", "launcher", "composition"},
}
SKIP_ROOTS = {"tests", "test", "spec", "specs", "__tests__", "third_party", "thirdparty", "3rdparty", "vendor",
              "vendors", "external", "externals", "deps", "dependencies", "node_modules", "build", "builds",
              "dist", "out", "target", "bin", "obj", "generated", "gen", "docs", "doc", "examples", "example",
              "samples", "sample", "tools", "scripts", "ref", "benchmarks", "bench"}
PROJECT_MARKERS = ("CMakeLists.txt", "package.json", "pyproject.toml", "setup.py", "setup.cfg", "pom.xml",
                   "build.gradle", "build.gradle.kts", "go.mod", "Cargo.toml", "Makefile", "meson.build")
DEFAULT_FORBIDDEN = ["windows.h", "sqlite3*", "cocos2d*", "qt*", "sdl*", "gl/*", "vulkan/*",
                     "react*", "vue", "express", "@nestjs/*", "typeorm", "prisma", "@prisma/*",
                     "django*", "flask*", "fastapi*", "sqlalchemy*", "requests",
                     "java.sql.*", "javax.*", "jakarta.*", "org.springframework*", "android.*"]
HEADER = ("# Generated and maintained by cleararch (auto: true). Components follow the source tree;\n"
          "# fix a layer by editing it, and set confirmed: true once the layers are right.\n"
          "# Set auto: false to stop automatic updates. Comments are not preserved.\n")


def tokens(name: str) -> list[str]:
    parts = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [t.lower() for t in re.split(r"[^A-Za-z0-9]+", parts) if t]


def layer_of(name: str) -> str | None:
    toks = tokens(name)
    for layer, words in KEYWORDS.items():  # dict order = inner to outer; first hit wins
        if name.lower() in words:
            return layer
    for t in reversed(toks):  # "MetaGameView" -> view; the last word names what it is
        for layer, words in KEYWORDS.items():
            if t in words:
                return layer
    return None


def _skip(part: str) -> bool:
    return part.lower() in SKIP_ROOTS or part.startswith(".")


def source_dirs(files: Iterable[str]) -> set[str]:
    out = set()
    for f in files:
        parent = str(PurePosixPath(f).parent)
        out.add("" if parent == "." else parent)
    return out


def infer(files: list[str]) -> tuple[list[dict], list[str]]:
    """(components, ignore patterns) for the given source files."""
    dirs = source_dirs(files)
    ignore = sorted({f"{f.split('/')[0]}/**" for f in files if "/" in f and _skip(f.split("/")[0])})
    keep = [f for f in files if "/" not in f or not _skip(f.split("/")[0])]
    comps: list[dict] = []

    def has_sources(d: str) -> bool:
        return any(x == d or x.startswith(d + "/") for x in dirs)

    def children(d: str) -> list[str]:
        prefix = d + "/" if d else ""
        out = set()
        for x in dirs:
            if x.startswith(prefix) and x != d:
                rest = x[len(prefix):].split("/")[0]
                if rest and not rest.startswith("."):
                    out.add(prefix + rest)
        return sorted(out)

    def add(path: str, layer: str | None) -> None:
        comps.append({"name": re.sub(r"[^A-Za-z0-9]+", "-", path).strip("-").lower() or "root",
                      "layer": layer or UNCLASSIFIED, "path": path or "."})

    roots = sorted({f.split("/")[0] for f in keep if "/" in f})
    if any("/" not in f for f in keep):
        add("", None)  # files in the project root
    for root in roots:
        if layer_of(root):
            add(root, layer_of(root))
            continue
        d = root
        while d not in dirs and len(children(d)) == 1:
            d = children(d)[0]
        kids = [k for k in children(d) if has_sources(k) and not _skip(k.rsplit("/", 1)[-1])]
        if d in dirs or not kids:
            add(d, None)  # loose files here, or nothing to split
        for k in kids:
            sub = [g for g in children(k) if has_sources(g) and layer_of(g.rsplit("/", 1)[-1])]
            if len(sub) >= 2 and not layer_of(k.rsplit("/", 1)[-1]):
                if k in dirs or len(sub) < len([g for g in children(k) if has_sources(g)]):
                    add(k, None)
                for g in sub:
                    add(g, layer_of(g.rsplit("/", 1)[-1]))
            else:
                add(k, layer_of(k.rsplit("/", 1)[-1]))
    seen, unique = set(), []
    for c in comps:
        while c["name"] in seen:
            c["name"] += "-x"
        seen.add(c["name"])
        unique.append(c)
    return unique, ignore


def generate(files: list[str]) -> dict:
    comps, ignore = infer(files)
    layers = [l for l in LAYERS if l == UNCLASSIFIED or any(c["layer"] == l for c in comps)]
    inner = [l for l in ("entities", "usecases") if l in layers]
    data: dict = {"version": 1, "auto": True, "confirmed": False, "layers": layers, "components": comps}
    if inner:
        data["forbidden"] = {l: list(DEFAULT_FORBIDDEN) for l in inner}
    if ignore:
        data["ignore"] = ignore
    return data


def refresh(data: dict, files: list[str]) -> tuple[dict, list[str]]:
    """Add components for new source directories and drop empty ones. Returns (data, changes)."""
    if not data.get("auto"):
        return data, []
    dirs = source_dirs(files)
    current = [c for c in data.get("components") or [] if isinstance(c, dict)]
    changes = []

    def live(path: str) -> bool:
        return path == "." and "" in dirs or any(x == path or x.startswith(path + "/") for x in dirs)

    kept = []
    for c in current:
        if live(str(c.get("path", ""))):
            kept.append(c)
        else:
            changes.append(f"removed component {c.get('name')} ({c.get('path')}): no source files left")
    paths = [str(c.get("path")) for c in kept]

    def covered(path: str) -> bool:
        return any(p == "." or path == p or path.startswith(p + "/") for p in paths)

    inferred, ignore = infer(files)
    names = {c.get("name") for c in kept}
    layers = list(data.get("layers") or [])
    for c in inferred:
        if c["path"] == "." or covered(c["path"]):
            continue
        while c["name"] in names:
            c["name"] += "-x"
        names.add(c["name"])
        kept.append(c)
        paths.append(c["path"])
        if c["layer"] not in layers:
            layers.insert(len(layers) - (1 if UNCLASSIFIED in layers else 0), c["layer"]) \
                if c["layer"] != UNCLASSIFIED else layers.append(UNCLASSIFIED)
        changes.append(f"added component {c['name']} ({c['path']}) as {c['layer']}")
    if not changes and set(ignore) <= set(data.get("ignore") or []):
        return data, []
    out = dict(data)
    out["components"] = kept
    out["layers"] = layers
    if ignore:
        out["ignore"] = sorted(set(data.get("ignore") or []) | set(ignore))
    return out, changes


def is_project_root(root: Path) -> bool:
    """Only write arch.yml at the top of a git work tree or a directory with a build file."""
    if root == Path.home():
        return False
    if any((root / m).exists() for m in PROJECT_MARKERS):
        return True
    try:
        top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return False
    return bool(top) and Path(top).resolve() == root.resolve()


# ---------------------------------------------------------------- writing

def _scalar(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if re.fullmatch(r"[A-Za-z0-9_./*@-]+", s) and s not in ("true", "false", "null", "~") \
            and not re.fullmatch(r"[-+]?[0-9.]+", s) and not s.startswith(("*", "@", "-")):
        return s
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _flow(v) -> str:
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k}: {_flow(x)}" for k, x in v.items()) + " }"
    if isinstance(v, list):
        return "[" + ", ".join(_flow(x) for x in v) + "]"
    return _scalar(v)


def dump(data: dict) -> str:
    """YAML in the subset ``yamlsubset`` reads: block keys, one flow item per list entry."""
    lines = [HEADER.rstrip("\n")] if data.get("auto") else []
    for key, value in data.items():
        if isinstance(value, list) and value and all(isinstance(x, dict) for x in value):
            lines.append(f"{key}:")
            lines += [f"  - {_flow(x)}" for x in value]
        elif isinstance(value, dict):
            lines.append(f"{key}:")
            for k, x in value.items():
                if isinstance(x, dict):
                    lines.append(f"  {k}:")
                    lines += [f"    {kk}: {_flow(xx)}" for kk, xx in x.items()]
                else:
                    lines.append(f"  {k}: {_flow(x)}")
        else:
            lines.append(f"{key}: {_flow(value)}")
    return "\n".join(lines) + "\n"
