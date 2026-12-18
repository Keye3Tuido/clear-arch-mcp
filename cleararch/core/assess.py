"""Use case: assess every rule, record decisions, and keep the ADR up to date.

Collects the inputs that ``domain.assessment`` needs (test-code graph, git change history,
build links, saved release metrics), runs it, writes the ADR and returns the results.
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import hashlib
import re
from pathlib import Path

from cleararch.domain import assessment, config as _config, metrics as _metrics
from cleararch.domain.model import Graph

from . import history, ports

ADR_PATH = Path("docs") / "adr" / "architecture-assessment.md"
DECISIONS = Path(".cleararch") / "decisions.jsonl"
_PATH = re.compile(r"[\w@.-]+(?:/[\w@.-]+)*\.\w+")
WINDOW_DAYS = 90
MAX_FILES_PER_COMMIT = 30


def _co_change(root: Path, days: int) -> tuple[list, dict[str, int], list[list[str]]]:
    commits = [c for c in ports.vcs().commits(root, days) if 0 < len(c) <= MAX_FILES_PER_COMMIT]
    count: dict[str, int] = {}
    pairs: dict[tuple[str, str], int] = {}
    for files in commits:
        fs = sorted(set(files))
        for f in fs:
            count[f] = count.get(f, 0) + 1
        for i, a in enumerate(fs):
            for b in fs[i + 1:]:
                pairs[(a, b)] = pairs.get((a, b), 0) + 1
    out = []
    for (a, b), n in pairs.items():
        ratio = n / min(count[a], count[b])
        if n >= 3 and ratio >= 0.5:
            out.append((a, b, n, round(ratio, 2)))
    out.sort(key=lambda x: (-x[2], x[0], x[1]))
    return out[:200], count, commits


def _digests(root: Path, files) -> dict[str, str | None]:
    out = {}
    for f in sorted(set(files)):
        try:
            out[f] = hashlib.sha256((root / f).read_bytes()).hexdigest()
        except OSError:
            out[f] = None
    return out


def _evidence_files(root: Path, evidence: list[str]) -> list[str]:
    return sorted({m for e in evidence for m in _PATH.findall(str(e)) if (root / m).is_file()})


def _decision_summary(root: Path, journal_root: Path, evidence: dict) -> tuple[list, list]:
    """Keep a small display window. Earlier decisions can still cover current evidence."""
    latest = {}
    pending = {rid: _digests(root, files) for rid, files in evidence.items() if files}
    settled = []
    for index, d in enumerate(history.newest(journal_root / DECISIONS), 1):
        rid = d.get("rule")
        if not isinstance(rid, str) or not rid or not d.get("decision"):
            continue
        if index <= assessment.ADR_WINDOW and len(latest) < assessment.ADR_DECISIONS and rid not in latest:
            latest[rid] = {k: v for k, v in d.items() if k != "files"}
        saved = d.get("files")
        if rid in pending and isinstance(saved, dict) and pending[rid].items() <= saved.items():
            settled.append(rid)
            del pending[rid]
        if not pending and (index >= assessment.ADR_WINDOW or len(latest) == assessment.ADR_DECISIONS):
            break
    return list(latest.values()), sorted(settled)


def decision_entry(root: Path, rule: str, decision: str, reason: str, by: str, files: list[str]) -> dict:
    """A decision bound to the current content of ``files`` (the rule's evidence)."""
    if not decision.strip():
        raise ValueError("decision must not be empty")
    return {"rule": rule.strip().upper(), "decision": decision.strip(), "reason": reason.strip(),
            "by": by.strip() or "agent", "date": _dt.date.today().isoformat(),
            "files": _digests(root, files)}


def append_decisions(root: Path, entries: list[dict]) -> None:
    """Append all entries in one write, so a batch is recorded whole."""
    history.append(root / DECISIONS, entries)


def _release_history(root: Path, cfg, graph: Graph, current: dict) -> dict:
    """Save metrics for a tagged HEAD once, and compare with the previous saved release."""
    saved = sorted(p.stem for p in (root / history.HISTORY_DIR).glob("*.json")) \
        if (root / history.HISTORY_DIR).is_dir() else []
    head = ""
    try:
        head = ports.vcs().run(root, "rev-parse", "HEAD").strip()
    except ports.VcsError:
        pass
    tags = ports.vcs().tags(root)
    for tag, commit in tags:
        if commit == head and tag not in saved:
            try:
                history.save(root, tag, current)
                saved.append(tag)
            except (OSError, ValueError):
                pass
    tagged = {t for t, _ in tags}
    current_tags = {t for t, c in tags if c == head}
    saved_names = set(saved)
    order = [t for t, _ in tags if t in saved_names] + [s for s in saved if s not in tagged]
    out: dict = history.version_window(order)
    prev = [t for t in order if t not in current_tags]
    if prev:
        try:
            out["changes"] = _metrics.compare(cfg, current, history.load(root, prev[-1]), prev[-1])
        except (OSError, ValueError, KeyError):
            out["changes"] = []
    return out


def run(root: Path, strict, graph: Graph, found: list, changed: set[str] | None, sources: list[str],
        build_graph, debt: int, exceptions: int, expired: int, write: bool = True,
        decisions_root: Path | None = None) -> dict:
    """``decisions_root`` is the real project when ``root`` is a snapshot of the index."""
    cfg = strict
    m = _metrics.compute(cfg, graph)
    tests = [f for f in sources if cfg.is_test(f)]
    test_graph = Graph()
    if tests:
        tcfg = dataclasses.replace(cfg, ignore=[])
        try:
            test_graph, _ = build_graph(root, tcfg, tests)
        except Exception:  # noqa: BLE001 - assessment must not fail the check
            test_graph = Graph()
    co, counts, commits = _co_change(root, WINDOW_DAYS)
    rate: dict[str, int] = {}
    for files in commits:
        for name in {c.name for f in files if (c := cfg.component_of(f))}:
            rate[name] = rate.get(name, 0) + 1
    added = set(ports.vcs().added_files(root)) if changed is not None else set()
    all_files = ports.files().list_files(root)
    links, targets = ports.files().build_links(root, all_files)
    inputs = assessment.Inputs(
        cfg=cfg, graph=graph, found=found, metrics=m, summary=_metrics.summary(m), test_graph=test_graph,
        changed=changed, modified=(changed - added) if changed is not None else set(),
        co_change=co, change_rate=rate, window_days=WINDOW_DAYS, build_links=links, build_targets=targets,
        root_files={f for f in all_files if "/" not in f}, history=_release_history(root, cfg, graph, m),
        debt=debt, exceptions=exceptions, expired_exceptions=expired,
        deploy_units=ports.files().deploy_units(all_files))
    results = assessment.assess(inputs)
    full_evidence = {r["id"]: r.pop("_all", r.get("evidence", [])) for r in results}
    overview = assessment.overview(results)
    # Rules whose evidence names files need a recorded decision; it stays valid until one of
    # those files changes. Questions without file evidence are a checklist for the summary.
    # Judged on the full evidence, not the truncated list that is shown.
    asks = [r for r in results if r.get("ask")]
    evidence = {r["id"]: _evidence_files(root, full_evidence[r["id"]]) for r in asks}
    recent, settled = _decision_summary(root, decisions_root or root, evidence)
    adr_file = None
    if write:
        text = assessment.adr(results, root.name, recent)
        path = root / ADR_PATH
        try:
            old = path.read_text(encoding="utf-8") if path.is_file() else None
            if old != text:
                history.atomic_write(path, text.encode())
            adr_file = str(path)
        except OSError:
            adr_file = None
    return {"overview": overview, "rules": results, "adr": adr_file, "settled": settled,
            "evidence_files": {rid: files for rid, files in evidence.items() if files},
            "review": [{"rule": r["id"], "ask": r["ask"], "evidence": r.get("evidence", [])[:5],
                        "files": evidence[r["id"]]}
                       for r in asks if evidence[r["id"]] and r["id"] not in settled],
            "checklist": [{"rule": r["id"], "ask": r["ask"]} for r in asks if not evidence[r["id"]]]}
