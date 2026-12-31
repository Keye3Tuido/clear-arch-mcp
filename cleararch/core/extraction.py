"""Route files through the language plugins independently of check scope and delivery."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from cleararch.domain.model import Violation

from . import doc_relations, documents, ports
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
    return [f for f in ports.inventory(root) if any(p.handles(f) for p in available)]


def document_context(root: Path, cfg: Config) -> bool:
    """A selected asset, code declaration or heading can change an untouched document."""
    if cfg.languages and "arch4docs" not in cfg.languages:
        return False
    adapter = ports.plugins().discover(root=_project(root)).get("arch4docs")
    return bool(adapter and any(adapter.handles(f) and not cfg.is_ignored(f) for f in ports.inventory(root)))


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
        if owner.name == "arch4docs":
            return documents.resolve(root, cfg, owner, source, targets), []
        return host.resolve(owner, root, source, targets), []
    except ports.PluginError as exc:
        if owner.name == "arch4docs":
            return {t: ports.Resolution(unverified="Arch4Docs could not verify the destination")
                    for t in targets}, [str(exc)]
        return {}, [f"plugin {owner.name} could not resolve targets ({exc}); "
                    "they were judged as paths or library names"]


def settings(cfg: Config) -> dict:
    # The public plugin protocol only exposes layer placement and forbidden libraries.
    return {"layers": cfg.layers, "forbidden": cfg.forbidden,
            "components": [{"name": c.name, "layer": c.layer, "path": c.path} for c in cfg.components]}


def _assign(host: ports.PluginCatalog, root: Path, cfg: Config, files: list[str] | None, *, inventory=None):
    if files is None:
        listed = inventory if inventory is not None else ports.inventory(root)
    else:
        listed = [f for f in files if (root / f).is_file()]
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


def _assemble(root: Path, cfg: Config, files: list[str] | None, policy: dict | None) -> tuple[Graph, list[Violation]]:
    """Merge all declarations before resolving references, including in read-only layout previews."""
    host = ports.plugins()
    graph = Graph()
    extra: list[Violation] = []
    inventory = ports.inventory(root) if files is None else None
    is_document = None
    for plugin, assigned in _assign(host, root, cfg, files, inventory=inventory):
        if plugin.name == "arch4docs":
            is_document = plugin.handles
        if not assigned and policy is None:
            continue
        fragment = host.extract(plugin, root, assigned)
        graph.merge(fragment)
        for path in sorted(set(assigned) - fragment.files):
            graph.notes.append({"file": path, "line": 0,
                                "message": f"plugin {plugin.name} omitted this file. Analysis may be incomplete."})
        if policy is not None:
            extra.extend(host.checks(plugin, root, assigned, policy))
    extra.extend(documents.link(root, graph, inventory, is_document=is_document))
    return _verify_includes(graph, cfg), extra


def build(root: Path, cfg: Config, files: list[str] | None) -> tuple[Graph, list[Violation]]:
    graph, extra = _assemble(root, cfg, files, settings(cfg))
    if files is None and (not cfg.languages or "arch4docs" in cfg.languages):
        # Even the last document's deletion must leave a reviewable record at a
        # surviving code endpoint. In staged checks use only the staged journal.
        doc_relations.restore(root, graph)
        if any(f["kind"] == "doc.file" for f in graph.facts):
            documents.compare(graph)
    return graph, extra


def dependencies(root: Path, cfg: Config, files: list[str]) -> Graph:
    """Extract facts without running optional policy checks or writing project state."""
    graph, _ = _assemble(root, cfg, files, None)
    return graph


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
    for path in ports.inventory(root) if paths is None else paths:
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
