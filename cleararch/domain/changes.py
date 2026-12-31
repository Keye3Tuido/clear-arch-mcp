"""Production ownership and change coupling shared by architecture measurements."""
from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from .config import Component, SourceOwnership
from .model import DependencyGraph

Pair = tuple[str, str, int, float]
MAX_FILES_PER_COMMIT = 30
_SUPPORT_DIRS = {"ci", "docs", "examples", "samples", "scripts", "tools"}


def intersects(scope):
    """Test each shared candidate group once per snapshot, even for thousands of callers."""
    matched = {}

    def includes(paths):
        if not paths:
            return False
        if len(paths) < 12:
            return not scope.isdisjoint(paths)
        # Keep the tuple alive with the result. Hashing a long tuple also takes linear time.
        ident = id(paths)
        if ident not in matched:
            matched[ident] = (paths, not scope.isdisjoint(paths))
        return matched[ident][1]

    return includes


def production_components(cfg: SourceOwnership, graph: DependencyGraph) -> dict[str, Component]:
    """Use the same endpoints for fan-in, change rates and joint changes."""
    return {path: owner for path in graph.files
            if not cfg.is_test(path) and not cfg.is_ignored(path)
            and (owner := cfg.component_of(path)) is not None}


@dataclass(frozen=True)
class Activity:
    """Committed rates and coupling stay separate from uncommitted volatility."""
    rates: dict[str, int]
    volatile: set[str] | None
    pairs: list[Pair]


def analyze(owners: Mapping[str, Component], commits: Iterable[Sequence[str]] | None,
            changed: Iterable[str] = (), *, include_pairs: bool = True) -> Activity:
    """Measure production activity in one pass. Bulk edits count only toward rates."""
    if commits is None:
        return Activity({}, None, [])
    rates: dict[str, int] = {}
    counts: dict[str, int] = {}
    together: dict[tuple[str, str], int] = {}
    for files in commits:
        paths = {f for f in files if f in owners}
        for name in {owners[f].name for f in paths}:
            rates[name] = rates.get(name, 0) + 1
        if not include_pairs or len(files) > MAX_FILES_PER_COMMIT:
            continue
        ordered = sorted(paths)
        for i, a in enumerate(ordered):
            counts[a] = counts.get(a, 0) + 1
            for b in ordered[i + 1:]:
                together[a, b] = together.get((a, b), 0) + 1
    pairs = []
    for (a, b), n in together.items():
        ratio = n / min(counts[a], counts[b])
        if n >= 3 and ratio >= 0.5:
            pairs.append((a, b, n, round(ratio, 2)))
    pairs.sort(key=lambda p: (-p[2], p[0], p[1]))
    volatile = set(rates) | {owners[f].name for f in changed if f in owners}
    return Activity(rates, volatile, pairs)


def _tooling(path: str) -> bool:
    return any(p in _SUPPORT_DIRS or p.endswith(".app") for p in PurePosixPath(path.lower()).parts)


@dataclass(frozen=True)
class Coupling:
    """One production graph and one set of pairs for reporting and review."""
    owners: dict[str, Component]
    pairs: list[Pair]
    cross: list[Pair]
    forward: dict[str, set[str]]

    def involving(self, components: set[str]) -> list[Pair]:
        return [p for p in self.cross if self.owners[p[0]].name in components
                or self.owners[p[1]].name in components]


def coupling(cfg: SourceOwnership, graph: DependencyGraph, observed: Iterable[Pair]) -> Coupling:
    owners = production_components(cfg, graph)
    pairs = [p for p in observed if p[0] in owners and p[1] in owners]
    cross = [p for p in pairs if owners[p[0]].name != owners[p[1]].name]
    forward: dict[str, set[str]] = {}
    for d in graph.deps:
        if d.src in owners and d.dst in owners:
            forward.setdefault(d.src, set()).add(d.dst)
    return Coupling(owners, pairs, cross, forward)


def dependency_paths(coupling: Coupling) -> dict[tuple[str, str], tuple[str, ...]]:
    """Find shortest production paths in either direction, searching once per endpoint."""
    targets: dict[str, set[str]] = {}
    for a, b, _, _ in coupling.cross:
        targets.setdefault(a, set()).add(b)
        targets.setdefault(b, set()).add(a)
    paths: dict[tuple[str, str], tuple[str, ...]] = {}
    if not targets:
        return paths
    adjacency = {src: sorted(destinations) for src, destinations in coupling.forward.items()}
    for source, pending in targets.items():
        parent = {source: source}
        queue = deque([source])
        while queue and pending:
            node = queue.popleft()
            for dest in adjacency.get(node, ()):
                if dest in parent:
                    continue
                parent[dest] = node
                queue.append(dest)
                if dest in pending:
                    pending.remove(dest)
                    path = [dest]
                    while path[-1] != source:
                        path.append(parent[path[-1]])
                    paths[source, dest] = tuple(reversed(path))
    return paths


def refactoring_evidence(coupling: Coupling, documents=frozenset()) -> tuple[dict[str, set[str]], dict[str, Pair]]:
    """An empty caller set denotes tooling-only fan-in. Independent co-changes still count."""
    callers: dict[str, set[str]] = {}
    owners = coupling.owners
    for src, targets in coupling.forward.items():
        for dst in targets:
            if owners[src].name == owners[dst].name:
                continue
            clients = callers.setdefault(owners[dst].name, set())
            if src in documents or not _tooling(src):
                clients.add(src)

    # Rank eligible pairs per endpoint. A stronger tooling pair must not mask
    # a production pair for a component whose callers all come from tooling.
    support_only = {name for name, clients in callers.items() if not clients}
    links: dict[str, Pair] = {}
    for pair in coupling.cross:
        a, b, count, ratio = pair
        for name in (owners[a].name, owners[b].name):
            if name in support_only and any(p not in documents and _tooling(p) for p in (a, b)):
                continue
            previous = links.get(name)
            if previous is None or (count, ratio) > previous[2:]:
                links[name] = pair
    return callers, links
