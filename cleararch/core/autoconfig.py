"""Scan a project, generate ``arch.yml`` and keep it in step with the source tree.

Generated files carry ``auto: true``: on every refresh, components are added for new
source directories and dropped when their directory no longer holds source files.
Existing components keep whatever layer and public entry they have, so a person can fix
an inferred layer and it stays fixed. ``auto: false`` freezes the file.

Generated files also carry ``confirmed: false``. Until a person sets it to true, rules
that depend on inferred layers are reported as warnings (see ``LAYER_RULES``); rules
that do not depend on layers (cycles, tests, unregistered files) keep their severity.

How components are found: every top-level directory that holds source files is a
source root, except third-party and build directories. Test code is not recognised by
name: the agent marks it with ``arch_layout(tests=[...])``, which moves it out of the
component list into ``tests``. A root whose name is a
layer keyword (``platform``, ``domain``...) is one component. Otherwise single-child
chains are skipped (``include/jelly`` -> ``include/jelly/*``) and each child directory
holding source files becomes a component. A child whose own subdirectories are layer
keywords (``order/entities``, ``order/web``) is split one level further. Layers come from
name keywords; directories without one are ``unclassified``, which no layer rule uses.
"""
from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Iterable

from cleararch.domain.config import LAYER_RULES, UNCLASSIFIED  # noqa: F401  (LAYER_RULES documented above)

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
SKIP_ROOTS = {"third_party", "thirdparty", "3rdparty", "vendor",
              "vendors", "external", "externals", "deps", "dependencies", "node_modules", "build", "builds",
              "dist", "out", "target", "bin", "obj", "generated", "gen", "examples", "example",
              "samples", "sample", "tools", "ref", "benchmarks", "bench"}
PROJECT_MARKERS = ("Package.swift", "CMakeLists.txt", "package.json", "pyproject.toml", "setup.py", "setup.cfg", "pom.xml",
                   "build.gradle", "build.gradle.kts", "go.mod", "Cargo.toml", "Makefile", "meson.build")
DEFAULT_FORBIDDEN = ["windows.h", "sqlite3*", "cocos2d*", "qt*", "sdl*", "gl/*", "vulkan/*",
                     "react*", "vue", "express", "@nestjs/*", "typeorm", "prisma", "@prisma/*",
                     "django*", "flask*", "fastapi*", "sqlalchemy*", "requests",
                     "java.sql.*", "javax.*", "jakarta.*", "org.springframework*", "android.*"]
HEADER = ("# Generated and maintained by cleararch (auto: true). Components follow the source tree;\n"
          "# fix a layer by editing it, and set confirmed: true once the layers are right.\n"
          "# Set auto: false to stop automatic updates. Comments at the top or above a component are kept.\n")


def unique_name(base: str, path: str, taken: set) -> str:
    """Suffix derived from the path, so a name does not depend on discovery order."""
    import hashlib
    h = hashlib.sha1(path.encode("utf-8")).hexdigest()
    for n in range(6, len(h) + 1):
        name = f"{base}-{h[:n]}"
        if name not in taken:
            return name
    return f"{base}-{h}"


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


# Below the top level only names that are clearly not first-party code are skipped:
# "tools", "bin", "docs" or "scripts" inside src/ are usually real modules.
SKIP_NESTED = {"third_party", "thirdparty", "3rdparty", "vendor",
               "vendors", "external", "externals", "node_modules", "generated", "__pycache__"}


def _skip(part: str, nested: bool = False) -> bool:
    return part.startswith(".") or part.lower() in (SKIP_NESTED if nested else SKIP_ROOTS)


def source_dirs(files: Iterable[str]) -> set[str]:
    out = set()
    for f in files:
        parent = str(PurePosixPath(f).parent)
        out.add("" if parent == "." else parent)
    return out


def _skipped_directory(file: str) -> str | None:
    parts = file.split("/")[:-1]
    for index, part in enumerate(parts):
        if _skip(part, nested=index > 0):
            return "/".join(parts[:index + 1])
    return None


def infer(files: list[str]) -> tuple[list[dict], list[str]]:
    """(components, ignore patterns) for the given source files."""
    ignore_set, keep = set(), []
    for f in files:
        skipped = _skipped_directory(f)
        if skipped is None:
            keep.append(f)
        else:
            ignore_set.add(skipped + "/**")
    ignore = sorted(p for p in ignore_set if not any(p != q and p.startswith(q[:-2] + "/") for q in ignore_set))
    dirs = source_dirs(keep)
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
        comps.append({"name": re.sub(r"[\W_]+", "-", path).strip("-").lower() or "root",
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
        kids = [k for k in children(d) if has_sources(k) and not _skip(k.rsplit("/", 1)[-1], nested=True)]
        if d in dirs or not kids:  # loose files here, or nothing to split
            add(d, layer_of(d.rsplit("/", 1)[-1]) if d != root else None)
        for k in kids:
            sub = [g for g in children(k) if has_sources(g) and layer_of(g.rsplit("/", 1)[-1])]
            if len(sub) >= 2 and not layer_of(k.rsplit("/", 1)[-1]):
                if k in dirs or len(sub) < len([g for g in children(k) if has_sources(g)]):
                    add(k, None)
                for g in sub:
                    add(g, layer_of(g.rsplit("/", 1)[-1]))
            else:
                add(k, layer_of(k.rsplit("/", 1)[-1]))
    seen: set[str] = set()
    for c in comps:
        if c["name"] in seen:
            c["name"] = unique_name(c["name"], c["path"], seen)
        seen.add(c["name"])
    return comps, ignore


def insert_layer(layers: list[str], new: str) -> list[str]:
    """Insert ``new`` at its inner-to-outer position; layers unknown to LAYERS keep their place."""
    if new in layers:
        return layers
    out = list(layers)
    if new == UNCLASSIFIED:
        return out + [new]
    rank = LAYERS.index(new) if new in LAYERS else len(LAYERS)
    for i, l in enumerate(out):
        if l == UNCLASSIFIED or (l in LAYERS and LAYERS.index(l) > rank):
            out.insert(i, new)
            return out
    return out + [new]


def add_forbidden(data: dict) -> None:
    forb = dict(data.get("forbidden") or {})
    for inner in ("entities", "usecases"):
        if inner in (data.get("layers") or []) and inner not in forb:
            forb[inner] = list(DEFAULT_FORBIDDEN)
    forb = {k: v for k, v in forb.items() if k in (data.get("layers") or [])}
    if forb:
        data["forbidden"] = forb
    else:
        data.pop("forbidden", None)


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


# Versions before 0.5 ignored these directories by name. Their ignore patterns are moved to
# ``tests`` once, so code that was treated as test code stays test code.
from .config import LEGACY_TEST_DIRS as _OLD_TEST_DIRS  # noqa: E402


def mark_tests(data: dict, paths: list[str]) -> list[str]:
    """Move ``paths`` (directories or patterns) into ``tests`` and drop components inside them."""
    from .config import matches_tests
    pats = sorted({p.rstrip("/") + ("/**" if "*" not in p else "") if p not in (".", "") else p for p in paths})
    current = list(data.get("tests") or [])
    added = [p for p in pats if p not in current]
    data["tests"] = current + added
    data["components"] = [c for c in data.get("components") or []
                          if not (isinstance(c, dict) and matches_tests(str(c.get("path")) + "/x", data["tests"]))]
    return added


def refresh(data: dict, files: list[str]) -> tuple[dict, list[str]]:
    """Add components for new source directories and drop empty ones. Returns (data, changes)."""
    if not data.get("auto"):
        return data, []
    from .config import matches_ignore, matches_tests
    migrated = [p for p in data.get("ignore") or []
                if p.endswith("/**") and p[:-3].rsplit("/", 1)[-1].lower() in _OLD_TEST_DIRS]
    if migrated:
        data = dict(data)
        data["ignore"] = [p for p in data.get("ignore") or [] if p not in migrated]
        if not data["ignore"]:
            data.pop("ignore")
        mark_tests(data, migrated)
    user_ignore = list(data.get("ignore") or [])
    tests = list(data.get("tests") or [])
    sources = [f for f in files if not matches_tests(f, tests)]
    visible = [f for f in sources if not matches_ignore(f, user_ignore)]
    inferred, ignore = infer(visible)
    # A local ignore limits discovery. It does not delete the reviewed owner needed
    # by the strict check, which still sees these sources.
    dirs = source_dirs(f for f in sources if _skipped_directory(f) is None)
    current = [c for c in data.get("components") or [] if isinstance(c, dict)]
    changes = [f"marked {p} as test code (it was ignored by name before)" for p in migrated]

    def live(path: str, directories: set[str]) -> bool:
        return path == "." and "" in directories or any(x == path or x.startswith(path + "/") for x in directories)

    retired = {str(r.get("path")): r for r in data.get("retired") or [] if isinstance(r, dict)}
    kept = []
    for c in current:
        if live(str(c.get("path", "")), dirs):
            kept.append(c)
        else:  # remembered, so its reviewed layer comes back if the files do
            retired[str(c.get("path"))] = c
            changes.append(f"retired component {c.get('name')} ({c.get('path')}): no source files left; "
                           "its layer is restored if files return")
    paths = [str(c.get("path")) for c in kept]

    inferred_paths = {c["path"] for c in inferred}
    # Previous releases could retire an entire component because of a local
    # ignore. Restore its recorded layer without discovering new ignored owners.
    if retired and len(visible) != len(sources):
        visible_dirs = source_dirs(visible)
        for path, previous in retired.items():
            if path not in inferred_paths and live(path, dirs) and not live(path, visible_dirs):
                inferred.append(previous)
                inferred_paths.add(path)

    def covered(path: str) -> bool:
        # "." owns only files directly in the project root, never subdirectories. A parent
        # that inference itself splits into children (it proposes both) does not cover them,
        # so a restructure that adds subpackages gets components for them.
        return any(p != "." and (path == p or (path.startswith(p + "/") and p not in inferred_paths))
                   for p in paths)

    names = {c.get("name") for c in kept}
    layers = list(data.get("layers") or [])
    for c in inferred:
        if (c["path"] == "." and "." in paths) or covered(c["path"]):
            continue
        old = retired.pop(c["path"], None)
        how = ""
        if old:
            c = dict(old)
            how = " (restored)"
        elif data.get("confirmed"):
            c["layer"] = UNCLASSIFIED  # never block on a guessed layer once the layout is reviewed
            how = " (layout is confirmed: set its layer, or mark it as test code, with arch_layout)"
        if c["name"] in names:
            c["name"] = unique_name(c["name"], c["path"], names)
        names.add(c["name"])
        kept.append(c)
        paths.append(c["path"])
        layers = insert_layer(layers, c["layer"])
        changes.append(f"added component {c['name']} ({c['path']}) as {c['layer']}{how}")
    if not changes and set(ignore) <= set(data.get("ignore") or []):
        return data, []
    out = dict(data)
    out["components"] = kept
    out["layers"] = layers
    if retired:
        out["retired"] = list(retired.values())[-50:]  # keep the most recent ones only
    else:
        out.pop("retired", None)
    add_forbidden(out)
    if ignore:
        out["ignore"] = sorted(set(data.get("ignore") or []) | set(ignore))
    return out, changes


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


def user_comments(text: str) -> dict:
    """People's comments in an existing file: {"top": [lines], "<component path>": [lines]}.
    A comment directly above a component entry stays attached to that component."""
    header = set(HEADER.splitlines())
    out: dict = {"top": []}
    pending: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            if line not in header:
                (pending if line.startswith(" ") else out["top"]).append(s)
            continue
        m = re.search(r"path:\s*\"?([^,}\"]+)", line) if s.startswith("- ") else None
        if m and pending:
            out.setdefault(m.group(1).strip(), []).extend(pending)
        pending = []
    return out


def dump(data: dict, keep_comments: dict | None = None) -> str:
    """YAML in the subset ``yamlsubset`` reads: block keys, one flow item per list entry.
    ``keep_comments`` (from ``user_comments``) are written back, so people's notes survive."""
    notes = keep_comments or {}
    lines = [HEADER.rstrip("\n")] if data.get("auto") else []
    lines += list(notes.get("top", []))
    for key, value in data.items():
        if isinstance(value, list) and value and all(isinstance(x, dict) for x in value):
            lines.append(f"{key}:")
            for x in value:
                lines += [f"  {c}" for c in notes.get(str(x.get("path")), [])]
                lines.append(f"  - {_flow(x)}")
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
