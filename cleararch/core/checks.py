"""Checks under the project policy, including plugin findings and baseline comparisons."""
from __future__ import annotations

import datetime as _dt
from pathlib import Path

from cleararch.domain import rules
from cleararch.domain.model import Violation

from . import ServiceError, baseline, extraction, ports
from .config import Config
from .graph import Graph


def build_graph(root: Path, cfg: Config, files: list[str] | None) -> tuple[Graph, list[Violation]]:
    """Run language analysis and translate plugin errors for all service clients."""
    try:
        return extraction.build(root, cfg, files)
    except ports.PluginError as e:
        raise ServiceError(str(e)) from e


def inspect_layout(root: Path, cfg: Config, dirty: set[str] | None = None) -> list[Violation]:
    """Evaluate the proposed layout before saving a baseline or moving a boundary."""
    only = sorted(dirty) if dirty is not None and not extraction.document_context(root, cfg) else None
    graph, extra = build_graph(root, cfg, only)
    return rules.evaluate(cfg, graph, only_files=dirty, cycles=dirty is None, extra=extra)


def finding(v: Violation) -> dict:
    return {"rule": v.rule, "file": v.file, "line": v.line, "subject": v.subject,
            "message": v.message, "fix": v.fix, "severity": v.severity, "component": v.component}


def scoped(tree: Path, cfg: Config, graph: Graph, extra: list[Violation], only: list[str] | None,
           *, cycles: bool, today: _dt.date | None, use_baseline: bool, metrics: list[Violation]) -> dict:
    if only is not None:
        selected_set = set(only)
        touched = baseline.touches(selected_set)
        extra = [v for v in extra if touched(v)]
    if metrics:
        extra = [*extra, *metrics]
    found = rules.evaluate(cfg, graph, only_files=only, cycles=cycles,
                           today=today, extra=extra)
    try:
        known_keys = baseline.load(tree) if use_baseline else set()
    except ValueError as e:
        raise ServiceError(str(e)) from e
    new, known = baseline.split(found, known_keys)
    return {
        "blocking": [finding(v) for v in new if v.severity == "blocking"],
        "warnings": [finding(v) for v in new if v.severity == "warning"],
        "baseline_hits": len(known),
    }
