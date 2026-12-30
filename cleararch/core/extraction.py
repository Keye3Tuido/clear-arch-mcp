"""Route files through the language plugins independently of check scope and delivery."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from cleararch.domain.model import Violation

from . import ports
from .config import Config
from .graph import Graph


_SNAPSHOT: ContextVar[tuple[Path, Path] | None] = ContextVar("plugin_snapshot", default=None)


@contextmanager
def snapshot_plugins(tree: Path, project: Path):
    """Use tools from the checkout, never execute code from the exported index."""
    token = _SNAPSHOT.set((tree, project))
    try:
        yield
    finally:
        _SNAPSHOT.reset(token)


def _project(root: Path) -> Path:
    snapshot = _SNAPSHOT.get()
    return snapshot[1] if snapshot and snapshot[0] == root else root


def sources(root: Path) -> list[str]:
    available = ports.plugins().discover(root=_project(root)).values()
    return [f for f in ports.files().list_files(root) if any(p.handles(f) for p in available)]


def _selection(host: ports.PluginCatalog, root: Path, cfg: Config, files: list[str]):
    """Preflight and extraction must pick the same owner for overlapping languages."""
    project = _project(root)
    available = host.discover(root=project)
    try:
        plugins = host.select(available, root, cfg.languages, files)
    except ports.PluginError as exc:
        notes = list(host.project_notes(project))
        if question := adapter_question(unsupported(root)):
            notes.append(question)
        if notes:
            raise ports.PluginError(f"{exc}. {' '.join(notes)}") from exc
        raise
    return plugins, host.partition(plugins, files)


def resolve(root: Path, cfg: Config, source: str, targets: list[str]) -> tuple[dict[str, ports.Resolution], list[str]]:
    host = ports.plugins()
    plugins, parts = _selection(host, root, cfg, [source])
    owner = next((p for p in plugins if parts[p.name]), None)
    if owner is None:
        return {}, []
    try:
        return host.resolve(owner, root, source, targets), []
    except ports.PluginError as exc:
        return {}, [f"plugin {owner.name} could not resolve targets ({exc}); "
                    "they were judged as paths or library names"]


def settings(cfg: Config) -> dict:
    # The public plugin protocol only exposes layer placement and forbidden libraries.
    return {"layers": cfg.layers, "forbidden": cfg.forbidden,
            "components": [{"name": c.name, "layer": c.layer, "path": c.path} for c in cfg.components]}


def _assign(host: ports.PluginCatalog, root: Path, cfg: Config, files: list[str] | None):
    listed = ports.files().list_files(root) if files is None else [f for f in files if (root / f).is_file()]
    plugins, parts = _selection(host, root, cfg, [f for f in listed if not cfg.is_ignored(f)])
    for plugin in plugins:
        yield plugin, parts[plugin.name]


def recheck(root: Path, cfg: Config) -> list[Violation]:
    """Only checks consume settings. The extracted graph is independent of them."""
    host = ports.plugins()
    policy = settings(cfg)
    return [v for plugin, files in _assign(host, root, cfg, None)
            for v in host.checks(plugin, root, files, policy)]


def _verify_includes(graph: Graph, cfg: Config) -> Graph:
    """A suffix match in a test tree is not evidence of a production dependency."""
    if not cfg.tests:
        return graph
    uncertain = set()
    for dep in graph.deps:
        if dep.kind == "inferred_include" and cfg.is_test(dep.dst) and not cfg.is_test(dep.src):
            uncertain.add((dep.src, dep.dst))
            graph.notes.append({"file": dep.src, "line": dep.line, "candidate": dep.dst,
                                "message": f"unverified test header candidate {dep.dst}; "
                                           "check include paths in compile_commands.json"})
    if uncertain:
        graph.deps = [d for d in graph.deps if d.kind != "inferred_include" or (d.src, d.dst) not in uncertain]
        uncertain.difference_update((d.src, d.dst) for d in graph.deps)
        graph.uses = [u for u in graph.uses if (u.src, u.dst) not in uncertain]
    return graph


def build(root: Path, cfg: Config, files: list[str] | None) -> tuple[Graph, list[Violation]]:
    host = ports.plugins()
    policy = settings(cfg)
    graph = Graph()
    extra: list[Violation] = []
    for plugin, assigned in _assign(host, root, cfg, files):
        fragment = host.extract(plugin, root, assigned)
        graph.merge(fragment)
        for path in sorted(set(assigned) - fragment.files):
            graph.notes.append({"file": path, "line": 0,
                                "message": f"plugin {plugin.name} omitted this file. Analysis may be incomplete."})
        extra.extend(host.checks(plugin, root, assigned, policy))
    return _verify_includes(graph, cfg), extra


def dependencies(root: Path, cfg: Config, files: list[str]) -> Graph:
    """Extract facts without running optional policy checks or writing project state."""
    host = ports.plugins()
    graph = Graph()
    for plugin, assigned in _assign(host, root, cfg, files):
        if assigned:
            graph.merge(host.extract(plugin, root, assigned))
    return _verify_includes(graph, cfg)


def disabled_owners(root: Path, cfg: Config, paths: set[str]) -> dict[str, list[str]]:
    if not cfg.languages or not paths:
        return {}
    available = ports.plugins().discover(root=_project(root))
    owners = {}
    for path in paths:
        names = [name for name, plugin in available.items() if plugin.handles(path)]
        if names and not set(names).intersection(cfg.languages):
            owners[path] = names
    return owners


def unsupported(root: Path, selected: set[str] | None = None, *, paths: list[str] | None = None) -> list[dict]:
    """Inventory uncovered languages independent of a project's enabled subset."""
    host: ports.PluginCatalog = ports.plugins()
    available = host.discover(root=_project(root)).values()
    groups = {}
    for path in ports.files().list_files(root) if paths is None else paths:
        language = host.source_language(root, path)
        if not language or any(p.handles(path) for p in available):
            continue
        entry = groups.setdefault(language, {"language": language, "count": 0, "examples": [], "in_scope": []})
        entry["count"] += 1
        if len(entry["examples"]) < 2:
            entry["examples"].append(path)
        if selected is None or path in selected:
            entry["in_scope"].append(path)
    return [groups[k] for k in sorted(groups)]


def adapter_question(groups: list[dict]) -> str:
    if not groups:
        return ""
    evidence = ", ".join(f"{g['language']} ({g['count']}, e.g. {g['examples'][0]})" for g in groups)
    return (f"No available language adapter for {evidence}. These files are not checked. "
            "Continue the task without waiting. Ask once in the final reply: Would you like me to create "
            "adapters for these languages? No reply means no adapter. Never install or create one without consent.")
