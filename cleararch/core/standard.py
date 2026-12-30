"""Whole-project policy, independent of the scope and exit status of a check."""
from __future__ import annotations

import dataclasses
import datetime as _dt
from pathlib import Path

from cleararch.domain import rules

from . import assess, autoconfig, compliance, config, extraction, measurements, ports
from .graph import Graph


def _policy(cfg: config.Config, sources: list[str]) -> tuple[config.Config, list[str]]:
    """Restore mandatory rules, inferred ignores and canonical ordering without waivers."""
    _, inferred_ignore = autoconfig.infer(sources)
    allowed_ignore = set(inferred_ignore)
    weakened = []
    for pat in cfg.ignore:
        if pat in allowed_ignore:
            continue
        hidden = [f for f in sources if config.matches_ignore(f, [pat])
                  and not config.matches_ignore(f, inferred_ignore)]
        if hidden:
            weakened.append(f"ignore {pat!r} hides {len(hidden)} source files")
    severity = dict(cfg.severity)
    for rule, sev in config.DEFAULT_SEVERITY.items():
        if sev == "blocking" and cfg.severity.get(rule) != "blocking":
            weakened.append(f"rule {rule} lowered to {cfg.severity.get(rule)}")
            severity[rule] = "blocking"
    # Layer order and inner-layer forbidden libraries come from cleararch, not from arch.yml,
    # so a rewritten file (even with rewritten history) cannot loosen them.
    known = [l for l in autoconfig.LAYERS if l in cfg.layers]
    custom = [l for l in cfg.layers if l not in autoconfig.LAYERS]
    canonical = [l for l in known if l != autoconfig.UNCLASSIFIED] + custom + \
        ([autoconfig.UNCLASSIFIED] if autoconfig.UNCLASSIFIED in cfg.layers else [])
    if [l for l in cfg.layers if l in known] != known:
        weakened.append("layer order differs from cleararch's inner-to-outer order: " + " -> ".join(cfg.layers))
    forbidden = {k: list(v) for k, v in cfg.forbidden.items()}
    for inner in ("entities", "usecases"):
        if inner in cfg.layers:
            missing = [p for p in autoconfig.DEFAULT_FORBIDDEN if p not in forbidden.get(inner, [])]
            if missing:
                weakened.append(f"{len(missing)} default forbidden libraries missing from {inner}")
                forbidden[inner] = [*forbidden.get(inner, []), *missing]
    # No exceptions: whether one is legitimate cannot be proven from repository contents.
    strict = dataclasses.replace(cfg, confirmed=True, severity=severity, ignore=sorted(allowed_ignore),
                                 exceptions=[], layers=canonical, forbidden=forbidden)
    return strict, weakened


def _check_layer_names(rep: dict, cfg: config.Config, strict: config.Config, graph: Graph,
                       extra: list, found: list, today: _dt.date | None, repository: Path) -> None:
    # A layer that differs from what the directory name suggests is fine when git history
    # shows the change (it was then checked by `unlogged_config_changes`). When the first
    # committed arch.yml already has it (hand-written, or history squashed), nothing proves
    # it; re-check under the name-suggested layer and fail if that reveals problems.
    first = compliance.first_config(repository)
    first_layers = {str(c.get("path")): c.get("layer") for c in (first or {}).get("components") or []
                    if isinstance(c, dict)}
    suspects = []
    for c in cfg.components:
        named = autoconfig.layer_of(c.path.rsplit("/", 1)[-1])
        if named and named != c.layer and c.layer != autoconfig.UNCLASSIFIED and \
                (first is None or first_layers.get(c.path) == c.layer):
            suspects.append((c, named))
    if suspects:
        suggested = {s.name: n for s, n in suspects}
        relabelled = dataclasses.replace(strict, components=[
            dataclasses.replace(c, layer=suggested[c.name]) if c.name in suggested else c for c in strict.components],
            layers=[l for l in autoconfig.LAYERS if l in set(strict.layers) | {n for _, n in suspects}] +
                   [l for l in strict.layers if l not in autoconfig.LAYERS])
        extra_found = {(v.rule, v.file, v.subject) for v in rules.evaluate(relabelled, graph, extra=extra, today=today)
                       if v.rule in config.LAYER_RULES and v.severity == "blocking"}
        base_found = {(v.rule, v.file, v.subject) for v in found if v.rule in config.LAYER_RULES}
        hidden_findings = sorted(extra_found - base_found)
        if hidden_findings:
            rep["meets_standard"] = False
            rep["problems"].append(
                f"{len(hidden_findings)} problems appear if " + ", ".join(f"{s.name} used the layer its name suggests "
                                                                f"({n}, not {s.layer})" for s, n in suspects)
                + "; no git history shows this layer was reviewed: " +
                "; ".join(f"{r} {f} -> {target}" for r, f, target in hidden_findings))
    rep["layers_differ_from_names"] = [
        {"component": c.name, "layer": c.layer, "name_suggests": autoconfig.layer_of(c.path.rsplit("/", 1)[-1])}
        for c in cfg.components
        if autoconfig.layer_of(c.path.rsplit("/", 1)[-1]) not in (None, c.layer) and c.layer != autoconfig.UNCLASSIFIED]


def evaluate(root: Path, cfg: config.Config, graph: Graph | None, extra: list | None,
             today: _dt.date | None, *, state: dict, sources: list[str], build_graph,
             history: Path | None = None, changed: set[str] | None = None,
             commits=None, dirty=(), routine=False, refresh_adr=True,
             snapshot: measurements.Snapshot | None = None) -> dict:
    """Reuse the graph only for matching source sets, and plugin results only for matching policies."""
    strict, weakened = _policy(cfg, sources)
    if graph is None or extra is None or strict.ignore != cfg.ignore:
        graph, extra = build_graph(root, strict, None)
        snapshot = None  # A different source set can change both fan-in and co-change evidence.
    elif extraction.settings(strict) != extraction.settings(cfg):
        extra = extraction.recheck(root, strict)
    found = rules.evaluate(strict, graph, cycles=True, today=today, extra=extra)
    waived = []
    if cfg.exceptions:
        with_exc = dataclasses.replace(strict, exceptions=cfg.exceptions)
        evaluated = rules.evaluate(with_exc, graph, cycles=True, today=today, extra=extra)
        # Strict checks ignore waivers, but expiry diagnostics need the original entries.
        found.extend(v for v in evaluated if v.rule == "EXC-01" and v not in found)
        still = {v.key for v in evaluated}
        waived = [v for v in found if v.severity == "blocking" and v.key not in still]

    def hides(old: dict, new: dict) -> bool:
        """Does going from ``old`` to ``new`` layout hide any layer-rule problem in the current code?"""
        def parsed(data: dict):
            try:
                c = config.parse(data, root)
            except config.ConfigError:
                return None
            return dataclasses.replace(c, confirmed=True, exceptions=[], ignore=strict.ignore)

        def keys(c):
            return {(v.rule, v.file, v.subject) for v in rules.evaluate(c, graph, extra=extra, today=today)
                    if v.rule in config.LAYER_RULES}  # old debt must not vanish by relabelling either
        a, b = parsed(old), parsed(new)
        if a is None or b is None:
            return True
        # Findings in files the new layout marks as test code are not hidden: TST-01 keeps
        # production code from depending on them.
        return any(not b.is_test(f) for _, f, _ in keys(a) - keys(b))

    rep = compliance.report(root, cfg, found, state, sources, strict.ignore, hides, waived,
                             history or root)
    _check_layer_names(rep, cfg, strict, graph, extra, found, today, history or root)
    if weakened:
        rep["weakened_settings"] = weakened
        rep["problems"].append("arch.yml weakens the standard (not applied here): " + "; ".join(weakened))
        rep["meets_standard"] = False
    else:
        rep["weakened_settings"] = []
    # A clean worktree still has a full dependency graph. Surface incomplete analysis
    # there too, with notes for the current files first.
    rep["analysis_notes"] = ports.plugins().project_notes(history or root) + graph.analysis_notes(changed)
    if commits is None:
        rep["analysis_notes"].append("Git history unavailable. Change coupling and frequency could not be assessed.")
    try:
        rep["assessment"] = assess.run(
            root, strict, graph, found, changed, sources, build_graph, debt=rep.get("debt", 0),
            exceptions=len(cfg.exceptions),
            expired=sum(1 for e in cfg.exceptions if e.expires and e.expires < (today or _dt.date.today())),
            write=refresh_adr and (history is None or history == root), decisions_root=history,
            commits=commits, dirty=dirty, routine=routine, snapshot=snapshot,
            can_review=rep["meets_standard"] and not rep["analysis_notes"])
        rep["analysis_notes"] = list(dict.fromkeys([*rep["analysis_notes"], *rep["assessment"]["analysis_notes"]]))
        errors = rep["assessment"].get("verification_errors", [])
    except Exception as e:  # noqa: BLE001 - the assessment must never break a check
        rep["assessment"] = {"error": f"assessment failed: {e}"}
        errors = [rep["assessment"]["error"]]
    if errors:
        rep["meets_standard"] = False
        rep["problems"].extend(errors)
    rep["summary"] = compliance.summary(rep)
    return rep
