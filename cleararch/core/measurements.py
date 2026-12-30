"""Compute a project measurement once per graph and manage its release snapshots."""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from cleararch.domain import changes, metrics
from cleararch.domain.model import ComponentMetrics, Violation

from . import ServiceError, history, ports
from .config import Config
from .graph import Graph


@dataclass(frozen=True)
class Snapshot:
    table: dict[str, ComponentMetrics]
    alerts: list[Violation]
    activity: changes.Activity
    summary: dict

    def records(self) -> dict[str, dict]:
        return {name: asdict(row) for name, row in self.table.items()}

    def payload(self) -> dict:
        return {"components": self.records(), "summary": self.summary}


def measure(cfg: Config, graph: Graph, commits: Iterable[Sequence[str]] | None,
            dirty: Iterable[str], *, include_pairs: bool = True) -> Snapshot:
    table, alerts, activity = metrics.measure(cfg, graph, commits, dirty, include_pairs=include_pairs)
    return Snapshot(table, alerts, activity, metrics.summary(table))


def report(root: Path, cfg: Config, snapshot: Snapshot, wanted: set[str],
           compare_to: str | None, save_as: str | None) -> dict:
    """Apply component selection to the view only. Persist the complete table."""
    unknown = wanted - snapshot.table.keys()
    if unknown:
        raise ServiceError(f"unknown components: {', '.join(sorted(unknown))}")
    out = snapshot.payload()
    records = out["components"]
    if wanted:
        out["components"] = {n: row for n, row in records.items() if n in wanted}
    try:
        if compare_to:
            saved = sorted(p.stem for p in (root / history.HISTORY_DIR).glob("*.json"))
            if compare_to not in saved:
                raise ServiceError(f"no saved metrics for version {compare_to!r}; saved versions: "
                                   f"{history.version_summary(saved)}. A person saves one with: cleararch metrics --save <version>")
            out["changes"] = metrics.compare(cfg, snapshot.table, history.load(root, compare_to), compare_to)
        if save_as:
            out["saved"] = str(history.save(root, save_as, records))
    except (OSError, ValueError, KeyError) as e:
        raise ServiceError(f"metrics history: {e}") from e
    return out


def release_history(root: Path, cfg: Config, snapshot: Snapshot, *, save: bool,
                    notes: list[str]) -> dict:
    """Save metrics for a tagged HEAD once, and compare with the previous saved release."""
    saved = sorted(p.stem for p in (root / history.HISTORY_DIR).glob("*.json"))
    saved_names = set(saved)
    head = ""
    try:
        head = ports.vcs().run(root, "rev-parse", "HEAD").strip()
    except ports.VcsError:
        pass
    tags = ports.vcs().tags(root)
    for tag, commit in tags:
        if save and commit == head and tag not in saved_names:
            try:
                history.save(root, tag, snapshot.records())
                saved.append(tag)
                saved_names.add(tag)
            except (OSError, ValueError) as exc:
                notes.append(f"MET-07: cannot save metrics for {tag}: {exc}")
    tagged = {t for t, _ in tags}
    current_tags = {t for t, c in tags if c == head}
    order = [t for t, _ in tags if t in saved_names] + [s for s in saved if s not in tagged]
    out: dict = history.version_window(order)
    prev = [t for t in order if t not in current_tags]
    if prev:
        try:
            out["compared_to"] = prev[-1]
            out["changes"] = metrics.compare(cfg, snapshot.table, history.load(root, prev[-1]), prev[-1])
        except (OSError, ValueError, KeyError):
            out["error"] = f"cannot read metrics for {prev[-1]}"
    return out
