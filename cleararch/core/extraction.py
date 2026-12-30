"""Route files through the language plugins independently of check scope and delivery."""
from __future__ import annotations

from pathlib import Path

from cleararch.domain.model import Violation

from . import ports
from .config import Config
from .graph import Graph


def sources(root: Path) -> list[str]:
    available = ports.plugins().discover().values()
    return [f for f in ports.files().list_files(root) if any(p.handles(f) for p in available)]


def _selection(host: ports.Plugins, root: Path, cfg: Config, files: list[str]):
    """Preflight and extraction must pick the same owner for overlapping languages."""
    plugins = host.select(host.discover(), root, cfg.languages, files)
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


def _assign(host: ports.Plugins, root: Path, cfg: Config, files: list[str] | None):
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
    return graph, extra
