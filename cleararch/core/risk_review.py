"""Revalidate explicit reviews of risk indicators against the current project."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from cleararch.domain.assessment import Evaluation, Inputs

from . import ports

RULES = ("CMP-02", "DEC-03", "BND-01")


def file_digests(root: Path, files) -> dict[str, str]:
    """Never accept a missing file or a path outside the project as reviewed."""
    result = {}
    base = root.resolve()
    for name in sorted(set(files)):
        path = root / name
        if (Path(name).is_absolute() or ".." in Path(name).parts
                or not path.resolve().is_relative_to(base) or not path.is_file()):
            raise ValueError(f"unavailable review evidence: {name}")
        result[name] = hashlib.sha256(ports.storage().binary(path)).hexdigest()
    return result


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _reachable(start: set[str], edges: dict[str, set[str]]) -> set[str]:
    seen = set(start)
    stack = list(start)
    while stack:
        for dest in edges.get(stack.pop(), ()):
            if dest not in seen:
                seen.add(dest)
                stack.append(dest)
    return seen


def _boundary_token(root: Path, inputs: Inputs, evaluation: Evaluation, rule: dict, digests: dict) -> str:
    """Bind the complete file set and direct callers/callees, never a shortened display sample."""
    owners = evaluation.coupling.owners
    boundary = evaluation.evidence[rule["id"]].files
    edges = sorted((d.src, d.dst, d.kind) for d in inputs.graph.deps
                   if d.src in boundary or d.dst in boundary)
    involved = boundary.union(f for src, dst, _ in edges for f in (src, dst) if f in owners)
    layout = sorted((f, owners[f].name, owners[f].path, owners[f].layer) for f in involved)
    digests.update(file_digests(root, involved - digests.keys()))
    return _digest([rule["id"], sorted(rule["evidence"]), layout, edges,
                    {f: digests[f] for f in sorted(involved)}])


def _tokens(root: Path, inputs: Inputs, evaluation: Evaluation, rules: list[dict]) -> dict[str, str]:
    """Bind each review to its own evidence, including alternative paths between endpoints."""
    cfg = inputs.cfg
    coupling = evaluation.coupling
    owners, forward = coupling.owners, coupling.forward
    reverse: dict[str, set[str]] = {}
    for src, targets in forward.items():
        for dst in targets:
            reverse.setdefault(dst, set()).add(src)
    root = root.resolve()
    digests: dict[str, str] = {}
    tokens = {}
    for rule in rules:
        rid = rule["id"]
        evidence = evaluation.evidence[rid]
        if rid == "BND-01":
            tokens[rid] = _boundary_token(root, inputs, evaluation, rule, digests)
            continue
        candidates, pairs = evidence.components, evidence.pairs
        endpoints = {f for a, b, _, _ in pairs for f in (a, b)}
        # A file on any directed route must both reach and be reachable from endpoints.
        paths = _reachable(endpoints, forward) & _reachable(endpoints, reverse)
        members = {f for f, owner in owners.items() if owner.name in candidates}
        relevant = paths | members
        edges = sorted((src, dst) for src, targets in forward.items() for dst in targets
                       if src in relevant or dst in relevant)
        files = relevant | {src for src, dst in edges if dst in relevant}
        digests.update(file_digests(root, files - digests.keys()))
        # A commit can record code that was already reviewed in the worktree.
        # Recompute rates every time, but bind to the resulting candidates and
        # joint changes rather than the global commit counts or display order.
        names = {owners[f].name for f in files}
        layout = sorted((c.name, c.path, c.layer, list(c.public)) for c in cfg.components if c.name in names)
        content = {f: (owners[f].name, digests[f]) for f in files}
        tokens[rid] = _digest([rid, inputs.window_days, sorted(candidates), sorted(pairs),
                               content, layout, edges])
    return tokens


def apply(root: Path, inputs: Inputs, evaluation: Evaluation, reviews: dict) -> None:
    """Only a clean check with matching evidence can carry forward a review."""
    results = evaluation.rules
    rules = [r for r in results if r["id"] in RULES and r["status"] == "warn"]
    if (not rules or inputs.found or inputs.test_error or not inputs.history_available
            or any(r["status"] == "fail" for r in results)):
        return
    tokens = _tokens(root, inputs, evaluation, rules)
    for r in rules:
        rid = r["id"]
        token = tokens[rid]
        previous = reviews.get(rid, {})
        if previous.get("review_token") != token or not previous.get("reason") or not previous.get("decision"):
            r["review_token"] = token
            if previous.get("review_token"):
                r["summary"] = "Evidence changed. " + r["summary"]
            continue
        r.update(observed_status="warn", status="info", review_state="reviewed",
                 review_decision=previous["decision"], review_reason=previous["reason"])
        r["summary"] = "Reviewed with matching evidence. " + r["summary"]
