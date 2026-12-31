"""Observable source dependencies, independent of layer ranks, waivers and baselines."""
from __future__ import annotations

from pathlib import Path

from cleararch.domain import rules

from . import config, documents, extraction, ports
from .graph import Graph


def _topology(cfg: config.Config, graph: Graph, focus: set[str]) -> dict:
    """Keep one reproducible source location per direction. Never infer a layer from an edge."""
    files, components, boundaries = {}, {}, {}
    owners = {}
    layers = set()
    for dep in sorted(graph.deps, key=lambda d: (d.src not in focus, d.src, d.line, d.dst, d.kind)):
        if cfg.is_test(dep.src) or cfg.is_test(dep.dst):
            continue
        for path in (dep.src, dep.dst):
            if path not in owners:
                owners[path] = cfg.component_of(path)
        a, b = owners[dep.src], owners[dep.dst]
        evidence = {"file": dep.src, "line": dep.line, "target": dep.dst, "kind": dep.kind}
        files.setdefault(dep.src, {}).setdefault(dep.dst, evidence)
        if dep.dst not in graph.files:
            reason = "target outside extracted sources"
        elif cfg.is_ignored(dep.src) or cfg.is_ignored(dep.dst):
            reason = "excluded endpoint"
        elif cfg.components and not (a and b):
            reason = "endpoint without a component"
        else:
            reason = ""
        if reason:
            boundaries.setdefault((dep.src, dep.dst), {**evidence, "reason": reason})
        if a and b and a.name != b.name:
            layers.update((a.layer, b.layer))
            components.setdefault(a.name, {}).setdefault(b.name, evidence)
    file_cycles = rules.strongly_connected(files, files)
    cycle_edges = []
    for group in file_cycles:
        members = set(group)
        cycle_edges.extend(files[src][dst] for src in group for dst in sorted(files[src]) if dst in members)
    return {
        "file_cycles": file_cycles, "cycle_edges": cycle_edges,
        "component_cycles": rules.strongly_connected(components, components),
        "component_edges": [{"from": a, "to": b, **components[a][b]}
                            for a in sorted(components) for b in sorted(components[a])],
        "single_layer": next(iter(layers)) if len(layers) == 1 and config.UNCLASSIFIED not in layers else None,
        "boundaries": list(boundaries.values()),
    }


def _profiles(cfg: config.Config, graph: Graph, focus: set[str], edges: list[dict]) -> list[dict]:
    """Small, reproducible evidence from the existing graph, including isolated components."""
    rows = {c.name: {"component": c.name, "layer": c.layer, "files": 0, "examples": [],
                     "imports": [], "imported_by": []} for c in cfg.components}
    for path in sorted(graph.files, key=lambda f: (f not in focus, f)):
        if not cfg.is_test(path) and (owner := cfg.component_of(path)):
            row = rows[owner.name]
            row["files"] += 1
            if len(row["examples"]) < 2:
                row["examples"].append(path)
    for edge in edges:
        rows[edge["from"]]["imports"].append(edge["to"])
        rows[edge["to"]]["imported_by"].append(edge["from"])
    return list(rows.values())


def inspect(root: Path, cfg: config.Config, graph: Graph, sources: list[str],
            selected: set[str] | None, *, lookup=None, doc_base=None) -> dict:
    known = set(sources)
    focus = known if selected is None else known.intersection(selected)
    excluded = {f for f in known if cfg.is_ignored(f)}
    missing = (known - graph.files) | excluded
    disabled = extraction.disabled_owners(root, cfg, missing & focus)
    skipped = []
    for path in sorted(missing & focus):
        pattern = next((p for p in cfg.ignore if config.matches_ignore(path, [p])), None)
        if pattern and path in excluded:
            reason = f"ignored by {pattern}"
        elif path in disabled:
            reason = "available but disabled by arch.yml languages: " + ", ".join(disabled[path])
        else:
            reason = "not returned by a language plugin"
        skipped.append({"file": path, "reason": reason})

    notes = graph.analysis_notes(focus)
    included = sorted(focus & cfg.included_sources & graph.files)
    unowned = [f for f in included if not cfg.component_of(f) and not cfg.is_test(f)]
    facts = _topology(cfg, graph, focus)
    if not cfg.confirmed or facts["single_layer"] or any(c.layer == config.UNCLASSIFIED for c in cfg.components):
        facts["layout_evidence"] = _profiles(cfg, graph, focus, facts["component_edges"])
    gaps = [edge for edge in facts["boundaries"] if edge["file"] in focus]
    unsupported = extraction.unsupported(root, selected)
    pending = any(not cfg.is_test(f) and (owner := cfg.component_of(f))
                  and owner.layer == config.UNCLASSIFIED for f in focus) if facts.get("layout_evidence") else False
    incomplete = (skipped or unowned or notes or gaps or pending or (focus and facts["single_layer"])
                  or any(g["in_scope"] for g in unsupported))
    coverage = {"unsupported": unsupported, "adapter_question": extraction.adapter_question(unsupported),
                "included": included, "unowned": unowned,
                "recognized": len(focus), "skipped": skipped, "excluded_total": len(excluded),
                "source_total": len(known), "extracted_total": len(known & graph.files),
                "diagnostics": list(dict.fromkeys(notes)), "complete": not incomplete}
    return {**facts, "coverage": coverage, **documents.describe(root, graph, selected, lookup, doc_base)}


def observe(root: Path, cfg: config.Config, graph: Graph, sources: list[str],
            selected: set[str] | None, repository: Path, scan_child, dirty=(), *, lookup=None, doc_base="HEAD") -> dict:
    facts = inspect(root, cfg, graph, sources, selected, lookup=lookup, doc_base=doc_base)
    children = []
    # A files-only check may select just the parent caller while its implementation
    # changes in another checkout. Never substitute the worktree for an index scan.
    child_scope = None if selected is None else selected.union(dirty)
    for name in ports.repository().submodules(repository):
        if child_scope is not None and not any(f == name or f.startswith(name + "/") for f in child_scope):
            continue
        path = root / name
        try:
            if root != repository:
                result = {"reason": "staged gitlink only; inspect the pinned revision separately"}
            elif path.resolve() != path or not (path / ".git").exists() or ports.repository().repo_top(path) != path:
                result = {"reason": "checkout unavailable"}
            else:
                result = scan_child(path)
        except (OSError, ValueError, ports.VcsError, ports.PluginError) as exc:
            result = {"reason": str(exc)}
        children.append({"path": name, **result})
    facts["submodules"] = children
    if any(not c.get("policy") or not c.get("coverage", {}).get("complete") for c in children):
        facts["coverage"]["complete"] = False
    return facts
