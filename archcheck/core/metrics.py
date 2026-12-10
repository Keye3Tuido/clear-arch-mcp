"""Component metrics: Fan-in, Fan-out, I, A, D, zones and history comparison (MET rules).

Counting unit is the file, which equals the class when each file holds one type. A file
counts toward Fan-in when it lies outside the component and depends on a file inside;
toward Fan-out when it lies inside and depends on a file outside.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from .config import Config
from .model import ComponentMetrics, Graph, Violation
from .rules import component_edges

HISTORY_DIR = Path(".archcheck") / "metrics"
PAIN_MAX = 0.3      # zone of pain: A and I both below this
USELESS_MIN = 0.7   # zone of uselessness: A and I both above this
_VERSION = re.compile(r"[A-Za-z0-9._-]+$")


def compute(cfg: Config, graph: Graph) -> dict[str, ComponentMetrics]:
    comp_of = {f: cfg.component_of(f) for f in graph.files if not cfg.is_ignored(f)}
    fan_in: dict[str, set[str]] = {c.name: set() for c in cfg.components}
    fan_out: dict[str, set[str]] = {c.name: set() for c in cfg.components}
    for d in graph.deps:
        a, b = comp_of.get(d.src), comp_of.get(d.dst)
        if a and b and a.name != b.name:
            fan_out[a.name].add(d.src)
            fan_in[b.name].add(d.src)
    classes = {c.name: 0 for c in cfg.components}
    abstracts = {c.name: 0 for c in cfg.components}
    for s in graph.symbols:
        c = comp_of.get(s.file)
        if c:
            classes[c.name] += 1
            abstracts[c.name] += int(s.abstract)

    out = {}
    for c in cfg.components:
        fi, fo = len(fan_in[c.name]), len(fan_out[c.name])
        inst = fo / (fi + fo) if fi + fo else None
        nc, na = classes[c.name], abstracts[c.name]
        abst = na / nc if nc else None
        dist = abs(abst + inst - 1) if inst is not None and abst is not None else None
        zone = None
        if inst is not None and abst is not None:
            if abst < PAIN_MAX and inst < PAIN_MAX:
                zone = "pain"
            elif abst > USELESS_MIN and inst > USELESS_MIN:
                zone = "useless"
        out[c.name] = ComponentMetrics(c.name, fi, fo, _r(inst), nc, na, _r(abst), _r(dist), zone)
    return out


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 3)


def summary(metrics: dict[str, ComponentMetrics]) -> dict[str, float | list[str] | None]:
    """Mean and variance of D, plus components more than one standard deviation above the mean (MET-04)."""
    ds = [m.distance for m in metrics.values() if m.distance is not None]
    if not ds:
        return {"mean": None, "variance": None, "outliers": []}
    mean = sum(ds) / len(ds)
    var = sum((d - mean) ** 2 for d in ds) / len(ds)
    sd = var ** 0.5
    outliers = sorted(m.name for m in metrics.values()
                      if m.distance is not None and sd > 0 and (m.distance - mean) / sd > 1)
    return {"mean": round(mean, 3), "variance": round(var, 3), "outliers": outliers}


def violations(cfg: Config, graph: Graph, metrics: dict[str, ComponentMetrics],
               volatile: set[str] | None = None) -> list[Violation]:
    """MET-01, MET-03, MET-05, MET-06 as warnings (severity may be overridden in config).

    ``volatile`` names components changed within ``volatility_days``. When it is None
    (no history available) every component not listed in ``stable_exempt`` counts as volatile.
    """
    out = []
    path = {c.name: c.path for c in cfg.components}
    for name, m in sorted(metrics.items()):
        if m.distance is not None and m.distance > cfg.d_max:
            out.append(Violation(
                "MET-03", path[name], 0, "distance",
                f"{name} D={m.distance:.2f} > {cfg.d_max:.2f} (A={m.abstractness:.2f}, I={m.instability:.2f})",
                "Move toward the main sequence: extract interfaces if many depend on it, "
                "or reduce what depends on it.", "warning", component=name))
        exempt = name in cfg.stable_exempt
        is_volatile = (name in volatile) if volatile is not None else not exempt
        if m.zone == "pain" and is_volatile and not exempt:
            out.append(Violation(
                "MET-05", path[name], 0, "zone",
                f"{name} is in the zone of pain (A={m.abstractness:.2f}, I={m.instability:.2f})"
                + (" and still changing" if volatile is not None else "; volatility unknown, treated as changing"),
                "Extract interfaces for what dependants use, or list it in metrics.stable_exempt if it no longer changes.",
                "warning", component=name))
        if m.zone == "useless":
            out.append(Violation(
                "MET-06", path[name], 0, "zone",
                f"{name} is in the zone of uselessness (A={m.abstractness:.2f}, I={m.instability:.2f})",
                "Remove abstractions nobody implements or uses, or merge them into their users.", "warning", component=name))

    for a, targets in sorted(component_edges(cfg, graph).items()):
        ia = metrics[a].instability
        for b, (src, dst, line) in sorted(targets.items()):
            ib = metrics[b].instability
            if ia is not None and ib is not None and ib > ia:
                out.append(Violation(
                    "MET-01", src, line, dst,
                    f"{a} (I={ia:.2f}) depends on less stable {b} (I={ib:.2f})",
                    f"Invert the dependency with an interface owned by {a} or by a new stable component.",
                    "warning", component=a))
    return out


# ---------------------------------------------------------------- history (MET-07)

def _history_path(root: Path, version: str) -> Path:
    if not _VERSION.match(version):
        raise ValueError(f"version may contain only letters, digits, '.', '_' and '-': {version!r}")
    return root / HISTORY_DIR / f"{version}.json"


def save(root: Path, version: str, metrics: dict[str, ComponentMetrics]) -> Path:
    path = _history_path(root, version)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"format": 1, "version": version,
                       "components": {n: m.__dict__ for n, m in sorted(metrics.items())}},
                      indent=2, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    return path


def load(root: Path, version: str) -> dict[str, float | None]:
    data = json.loads(_history_path(root, version).read_text(encoding="utf-8"))
    return {n: c.get("distance") for n, c in data["components"].items()}


def compare(cfg: Config, current: dict[str, ComponentMetrics], previous: dict[str, float | None],
            version: str) -> list[dict]:
    """Components whose D rose by more than ``d_jump`` since ``version``."""
    out = []
    for name, m in sorted(current.items()):
        old = previous.get(name)
        if m.distance is not None and old is not None and m.distance - old > cfg.d_jump:
            out.append({"component": name, "rule": "MET-07", "previous": old, "current": m.distance,
                        "since": version, "delta": round(m.distance - old, 3)})
    return out
