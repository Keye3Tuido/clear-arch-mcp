"""Language-neutral dependency and structure rules.

Implemented here: STR-04, DEP-01, DEP-02, DEP-05, DEP-08 and EXC-01 (expired exception).
Language-specific rules come from plugin ``checks`` output and pass through ``finalize``.
"""
from __future__ import annotations

import datetime as _dt
import fnmatch
from collections.abc import Iterable

from .config import Component, Config
from .model import Graph, Violation


def evaluate(cfg: Config, graph: Graph, *, only_files: Iterable[str] | None = None,
             cycles: bool = False, today: _dt.date | None = None,
             extra: Iterable[Violation] = ()) -> list[Violation]:
    """Return violations after exceptions and severity overrides are applied.

    ``only_files`` limits per-file rules to those files (incremental check). Cycle
    detection always looks at the whole graph, so it should only run on a full graph.
    """
    today = today or _dt.date.today()
    scope = None if only_files is None else set(only_files)
    found: list[Violation] = []
    files = sorted(f for f in graph.files if not cfg.is_ignored(f))
    in_scope = [f for f in files if scope is None or f in scope]

    for f in in_scope:
        if cfg.component_of(f) is None:
            found.append(Violation(
                "STR-04", f, 0, "unregistered",
                f"{f} is not inside any component in arch.yml",
                "Register its directory as a component (with a layer) before adding code."))

    for d in graph.deps:
        if (scope is not None and d.src not in scope) or cfg.is_ignored(d.src) or cfg.is_ignored(d.dst):
            continue
        v = dependency_violation(cfg, d.src, d.dst)
        if v:
            rule, msg, fix = v
            found.append(Violation(rule, d.src, d.line, d.dst, msg, fix))

    for e in graph.external:
        if (scope is not None and e.src not in scope) or cfg.is_ignored(e.src):
            continue
        v = external_violation(cfg, e.src, e.name)
        if v:
            rule, msg, fix = v
            found.append(Violation(rule, e.src, e.line, e.name, msg, fix))

    if cycles:
        found.extend(cycle_violations(cfg, graph))

    for ex in cfg.exceptions:
        if ex.expires is not None and ex.expires < today:
            found.append(Violation(
                "EXC-01", "arch.yml", 0, f"{ex.rule}|{ex.path}",
                f"exception for {ex.rule} on {ex.path} expired on {ex.expires.isoformat()}",
                "Fix the underlying violation, or ask the owner to renew the exception."))

    found.extend(extra)
    return finalize(cfg, found, today)


def finalize(cfg: Config, violations: Iterable[Violation], today: _dt.date) -> list[Violation]:
    out = []
    seen = set()
    for v in violations:
        sev = cfg.severity.get(v.rule, v.severity)
        if sev == "off" or (v.rule != "EXC-01" and cfg.exception_for(v.rule, v.file, today)):
            continue
        v = Violation(v.rule, v.file, v.line, v.subject, v.message, v.fix, sev)  # type: ignore[arg-type]
        if (v.key, v.line) in seen:
            continue
        seen.add((v.key, v.line))
        out.append(v)
    out.sort(key=lambda v: (v.severity != "blocking", v.file, v.line, v.rule, v.subject))
    return out


def dependency_violation(cfg: Config, src: str, dst: str) -> tuple[str, str, str] | None:
    """Check one project-internal dependency. Returns (rule, message, fix) or None."""
    a, b = cfg.component_of(src), cfg.component_of(dst)
    if a is None or b is None or a.name == b.name:
        return None  # unregistered files are reported once by STR-04
    if cfg.layer_rank(a.layer) < cfg.layer_rank(b.layer):
        return ("DEP-01",
                f"{src} depends on {dst} ({a.layer} -> {b.layer}); inner layers must not depend on outer ones",
                f"Define an interface or data structure in {a.layer} and let {b.name} implement or convert it.")
    if not _is_public(b, dst):
        return ("DEP-08",
                f"{src} reaches into {dst}, which is internal to component {b.name}",
                f"Use the public entry of {b.name}: {', '.join(b.public)}.")
    return None


def external_violation(cfg: Config, src: str, name: str) -> tuple[str, str, str] | None:
    comp = cfg.component_of(src)
    if comp is None:
        return None
    for pat in cfg.forbidden.get(comp.layer, []):
        if fnmatch.fnmatchcase(name, pat):
            return ("DEP-05",
                    f"{src} uses {name}, which is forbidden in layer {comp.layer} (pattern {pat!r})",
                    f"Move the {name} usage to an outer layer behind an interface owned by {comp.layer}.")
    return None


def _is_public(comp: Component, file: str) -> bool:
    if not comp.public:
        return True
    return any(file == p or file.startswith(p.rstrip("/") + "/") for p in comp.public)


# ---------------------------------------------------------------- cycles (DEP-02)

def component_edges(cfg: Config, graph: Graph) -> dict[str, dict[str, tuple[str, str, int]]]:
    """Component adjacency, keeping one sample file-level dependency per edge."""
    edges: dict[str, dict[str, tuple[str, str, int]]] = {}
    for d in sorted(graph.deps, key=lambda d: (d.src, d.line, d.dst)):
        if cfg.is_ignored(d.src) or cfg.is_ignored(d.dst):
            continue
        a, b = cfg.component_of(d.src), cfg.component_of(d.dst)
        if a and b and a.name != b.name:
            edges.setdefault(a.name, {}).setdefault(b.name, (d.src, d.dst, d.line))
    return edges


def strongly_connected(nodes: Iterable[str], edges: dict[str, dict]) -> list[list[str]]:
    """Tarjan's algorithm, iterative so deep graphs cannot overflow the stack."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    result: list[list[str]] = []
    counter = 0
    for start in sorted(nodes):
        if start in index:
            continue
        work = [(start, iter(sorted(edges.get(start, {}))))]
        index[start] = low[start] = counter
        counter += 1
        stack.append(start)
        on_stack.add(start)
        while work:
            node, it = work[-1]
            advanced = False
            for nxt in it:
                if nxt not in index:
                    index[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(sorted(edges.get(nxt, {})))))
                    advanced = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                scc = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    scc.append(w)
                    if w == node:
                        break
                if len(scc) > 1:
                    result.append(sorted(scc))
    return sorted(result)


def cycle_violations(cfg: Config, graph: Graph) -> list[Violation]:
    edges = component_edges(cfg, graph)
    out = []
    for scc in strongly_connected([c.name for c in cfg.components], edges):
        members = set(scc)
        for a in scc:
            for b, (src, dst, line) in sorted(edges.get(a, {}).items()):
                if b in members:
                    out.append(Violation(
                        "DEP-02", src, line, dst,
                        f"{src} -> {dst} is part of a dependency cycle between components {', '.join(scc)}",
                        "Break the cycle: invert one of these dependencies with an interface, "
                        "or move the shared part into a new component both can depend on."))
    return out
