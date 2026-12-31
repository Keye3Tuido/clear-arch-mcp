"""Language-neutral dependency and structure rules.

Implemented here: STR-04, DEP-01, DEP-02, DEP-04, DEP-05, DEP-08, DEP-10, TST-01 and EXC-01
(expired exception). DEP-04 and DEP-10 need ``uses`` from the language plugin.
Language-specific rules come from plugin ``checks`` output and pass through ``finalize``.
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import fnmatch
from collections.abc import Iterable

from .config import (LAYER_RULES, UNCLASSIFIED, Component, DependencyPolicy, FindingPolicy,
                     LayerPolicy, RulePolicy, SourceOwnership)
from .model import DependencyGraph, RuleGraph, TypeUse, Violation


def evaluate(cfg: RulePolicy, graph: RuleGraph, *, only_files: Iterable[str] | None = None,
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
        if cfg.is_test(f):
            continue
        c = cfg.component_of(f)
        if c is None:
            found.append(Violation(
                "STR-04", f, 0, "unregistered",
                f"{f} is not inside any component in arch.yml",
                "Register its directory as a component (with a layer) before adding code, "
                "or list it under tests in arch.yml if it is test code."))
        elif c.layer == UNCLASSIFIED:
            found.append(Violation(
                "STR-04", f, 0, "unclassified",
                f"{f} is in component {c.name}, which has no layer, so no layer rule checks it",
                f"Set the layer of {c.name} with arch_layout, or mark it as test code with arch_layout tests.",
                component=c.name))

    for d in graph.deps:
        # A newly resolvable destination can activate an unchanged document dependency.
        incoming = scope is not None and d.dst in scope and d.kind in {"doc_uses", "doc_embed", "doc_semantic"}
        if (scope is not None and d.src not in scope and not incoming) or cfg.is_ignored(d.src) or cfg.is_test(d.src):
            continue  # test code is the outermost layer: it may depend on anything
        v = dependency_violation(cfg, d.src, d.dst)
        if v:
            rule, msg, fix = v
            if d.kind == "inferred_include":
                msg += " (inferred header path, verify against build settings)"
            found.append(Violation(rule, d.src, d.line, d.dst, msg, fix))

    for e in graph.external:
        if (scope is not None and e.src not in scope) or cfg.is_ignored(e.src) or cfg.is_test(e.src):
            continue
        v = external_violation(cfg, e.src, e.name)
        if v:
            rule, msg, fix = v
            found.append(Violation(rule, e.src, e.line, e.name, msg, fix))

    for u in graph.uses:
        if (scope is not None and u.src not in scope) or cfg.is_ignored(u.src) or cfg.is_test(u.src):
            continue
        v = use_violation(cfg, u)
        if v:
            found.append(Violation(v[0], u.src, u.line, f"{u.kind} {u.name}", v[1], v[2]))

    if cycles:
        found.extend(cycle_violations(cfg, graph, touched=scope))

    for ex in cfg.exceptions:
        if ex.expires is not None and ex.expires < today:
            found.append(Violation(
                "EXC-01", "arch.yml", 0, f"{ex.rule}|{ex.path}",
                f"exception for {ex.rule} on {ex.path} expired on {ex.expires.isoformat()}",
                "Fix the underlying violation, or ask the owner to renew the exception."))

    found.extend(extra)
    return finalize(cfg, found, today)


def finalize(cfg: FindingPolicy, violations: Iterable[Violation], today: _dt.date) -> list[Violation]:
    out = []
    seen = set()
    for v in violations:
        sev = cfg.severity.get(v.rule, v.severity)
        if not cfg.confirmed and sev == "blocking" and (v.rule in LAYER_RULES or
                                                        (v.rule == "STR-04" and v.subject == "unclassified")):
            sev = "warning"  # inferred layers: report, do not block
        if sev == "off" or (v.rule != "EXC-01" and cfg.exception_for(v.rule, v.file, today)):
            continue
        v = dataclasses.replace(v, severity=sev)
        # A baseline key identifies debt across edits. A finding also has a
        # location and content: one line may import multiple forbidden names.
        if v in seen:
            continue
        seen.add(v)
        out.append(v)
    out.sort(key=lambda v: (v.severity != "blocking", v.file, v.line, v.rule, v.subject))
    return out


def dependency_violation(cfg: DependencyPolicy, src: str, dst: str) -> tuple[str, str, str] | None:
    """Check one project-internal dependency. Returns (rule, message, fix) or None."""
    if cfg.is_test(src):
        return None
    a, b = cfg.component_of(src), cfg.component_of(dst)
    # Tests can be nested inside a production component, or have no component at all.
    if a is not None and cfg.is_test(dst):
        return ("TST-01", f"production code {src} depends on test code {dst}",
                "Move what production needs out of the test tree; tests may depend on production, not the reverse.")
    if cfg.is_ignored(dst):
        return None
    if a is None or b is None or a.name == b.name:
        return None  # unregistered files are reported once by STR-04
    if cfg.ranked(a.layer) and cfg.ranked(b.layer) and cfg.layer_rank(a.layer) < cfg.layer_rank(b.layer):
        return ("DEP-01",
                f"{src} depends on {dst} ({a.layer} -> {b.layer}); inner layers must not depend on outer ones",
                f"Define an interface or data structure in {a.layer} and let {b.name} implement or convert it.")
    if not _is_public(b, dst):
        return ("DEP-08",
                f"{src} reaches into {dst}, which is internal to component {b.name}",
                f"Use the public entry of {b.name}: {', '.join(b.public)}.")
    return None


def use_violation(cfg: LayerPolicy, u: TypeUse) -> tuple[str, str, str] | None:
    a = cfg.component_of(u.src)
    if a is None:
        return None
    if u.kind == "new" and u.dst:
        b = cfg.component_of(u.dst)
        if (b and b.name != a.name and cfg.ranked(a.layer) and cfg.ranked(b.layer)
                and cfg.layer_rank(a.layer) < cfg.layer_rank(b.layer)):
            return ("DEP-04", f"{u.src} creates {u.name} from {b.name} ({a.layer} -> {b.layer})",
                    f"Take an interface owned by {a.layer} as a parameter; create {u.name} in the main component.")
    if u.kind in ("extends", "annotation"):
        how = "inherits from" if u.kind == "extends" else "is annotated with"
        for name in u.external:
            for pat in cfg.forbidden.get(a.layer, []):
                if fnmatch.fnmatchcase(name, pat):
                    return ("DEP-10", f"{u.src} {how} {u.name} from {name}, which is forbidden in layer {a.layer}",
                            "Keep the framework at the boundary: use a plain class here and an adapter "
                            "in an outer layer that extends or annotates the framework type.")
    return None


# File access is an I/O detail: inner layers get data through an interface instead.
FILE_IO = {"builtins.open"}
ENV_READS = {"os.environ", "os.getenv", "os.environb", "os.getenvb"}
INNER_LAYERS = {"entities", "usecases"}


def external_violation(cfg: LayerPolicy, src: str, name: str) -> tuple[str, str, str] | None:
    comp = cfg.component_of(src)
    if comp is None:
        return None
    if name in FILE_IO and comp.layer in INNER_LAYERS:
        return ("DEP-05", f"{src} opens files directly ({name}); file I/O does not belong in {comp.layer}",
                "Declare an interface for the data in this layer and read the file in an adapter.")
    if name in ENV_READS and comp.layer in INNER_LAYERS:
        return ("DEP-05", f"{src} reads the process environment ({name}); configuration does not belong in "
                          f"{comp.layer}",
                "Read the setting in main or an adapter and pass the value (or an interface) in.")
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

def component_edges(cfg: SourceOwnership, graph: DependencyGraph,
                    prefer: set[str] | None = None) -> dict[str, dict[str, tuple[str, str, int]]]:
    """Component adjacency, keeping one sample file-level dependency per edge.

    Samples from files in ``prefer`` win, so incremental checks point at the changed file.
    """
    edges: dict[str, dict[str, tuple[str, str, int]]] = {}
    prefer = prefer or set()
    for d in sorted(graph.deps, key=lambda d: (d.src not in prefer, d.src, d.line, d.dst)):
        if cfg.is_ignored(d.src) or cfg.is_ignored(d.dst) or cfg.is_test(d.src) or cfg.is_test(d.dst):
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


def _edge_list(edges: list[tuple[str, str, int]]) -> str:
    return "; ".join(f"{s}:{l} -> {d}" for s, d, l in edges)


def cycle_violations(cfg: DependencyPolicy, graph: DependencyGraph, touched: set[str] | None = None) -> list[Violation]:
    """DEP-02, one finding per cycle, for cycles between components and between
    directories inside one component.

    For component cycles only edges that stay in one layer are listed: outward edges are
    already DEP-01, and outer-to-inner edges are legitimate. A cycle made
    only of DEP-01 edges is not reported again. With ``touched`` (incremental check) a
    cycle is reported when a listed edge starts in a touched file, or when a
    touched destination can activate an existing document use or embed.
    The reported file and line are the first listed edge, so baselines stay stable.
    """
    out = []
    comp = {c.name: c for c in cfg.components}
    pair_edges: dict[tuple[str, str], list[tuple[str, str, int]]] = {}
    dir_pairs: dict[tuple[str, str], list[tuple[str, str, int]]] = {}
    incoming = set()
    for d in sorted(graph.deps, key=lambda d: (d.src, d.line, d.dst)):
        if cfg.is_ignored(d.src) or cfg.is_ignored(d.dst) or cfg.is_test(d.src) or cfg.is_test(d.dst):
            continue
        a, b = cfg.component_of(d.src), cfg.component_of(d.dst)
        if not (a and b):
            continue
        if touched is not None and d.dst in touched and d.kind in {"doc_uses", "doc_embed", "doc_semantic"}:
            incoming.add((d.src, d.dst, d.line))
        if a.name != b.name:
            pair_edges.setdefault((a.name, b.name), []).append((d.src, d.dst, d.line))
        else:
            da, db = d.src.rpartition("/")[0], d.dst.rpartition("/")[0]
            if da != db:
                dir_pairs.setdefault((da, db), []).append((d.src, d.dst, d.line))

    def report(scc, listed, what, fix):
        if not listed or (touched is not None and not any(e[0] in touched or e in incoming for e in listed)):
            return
        s, d, l = listed[0]
        out.append(Violation("DEP-02", s, l, f"cycle:{','.join(scc)}",
                             f"dependency cycle between {what} {', '.join(scc)}: {_edge_list(listed)}", fix,
                             files=tuple(sorted({x for e in listed for x in e[:2]}))))

    adj: dict[str, dict] = {}
    for src, dst in pair_edges:
        adj.setdefault(src, {})[dst] = True
    for scc in strongly_connected(list(comp), adj):
        members = set(scc)
        listed = sorted(e for (a, b), es in pair_edges.items() if a in members and b in members
                        and (not cfg.ranked(comp[a].layer) or not cfg.ranked(comp[b].layer)
                             or cfg.layer_rank(comp[a].layer) == cfg.layer_rank(comp[b].layer)) for e in es)
        report(scc, listed, "components",
               "Break the cycle: invert one listed dependency with an interface, "
               "or move the shared part into a component both can depend on.")

    dadj: dict[str, dict] = {}
    for src, dst in dir_pairs:
        dadj.setdefault(src, {})[dst] = True
    nodes = set(dadj) | {x for v in dadj.values() for x in v}
    for scc in strongly_connected(nodes, dadj):
        members = set(scc)
        listed = sorted(e for (a, b), es in dir_pairs.items() if a in members and b in members for e in es)
        report(scc, listed, "directories",
               "Break the cycle: move the shared code into one directory, or invert one listed dependency.")
    return out
