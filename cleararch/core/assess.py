"""Use case: assess every rule, record decisions, and keep the ADR up to date.

Collects the inputs that ``domain.assessment`` needs (test-code graph, git change history,
build links, saved release metrics), runs it, writes the ADR and returns the results.
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import hashlib
import json
import re
from pathlib import Path

from cleararch.domain import assessment, config as _config, metrics as _metrics
from cleararch.domain.model import Graph

from . import history, ports

ADR_PATH = Path("docs") / "adr" / "architecture-assessment.md"
DECISIONS = Path(".cleararch") / "decisions.jsonl"
_PATH = re.compile(r"[\w@.-]+(?:/[\w@.-]+)*\.\w+")
MAX_FILES_PER_COMMIT = 30


def activity(cfg, graph, commits):
    """Count commits touching each production component once, even for bulk changes."""
    rate = {}
    sources = {f: cfg.component_of(f) for f in graph.files if not cfg.is_test(f) and not cfg.is_ignored(f)}
    for files in commits or ():
        for name in {c.name for f in files if (c := sources.get(f))}:
            rate[name] = rate.get(name, 0) + 1
    return rate


def metric_findings(cfg, graph, metrics, commits, changed=()):
    rate = activity(cfg, graph, commits)
    volatile = set(rate) if commits is not None else None
    if volatile is not None and changed:
        volatile.update(activity(cfg, graph, [changed]))
    return _metrics.violations(cfg, graph, metrics, volatile), rate


def _co_change(commits, sources):
    count: dict[str, int] = {}
    pairs: dict[tuple[str, str], int] = {}
    for files in commits:
        if len(files) > MAX_FILES_PER_COMMIT:
            continue
        fs = sorted(sources.intersection(files))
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
    return out[:200], count


def _digests(root: Path, files) -> dict[str, str | None]:
    out = {}
    for f in sorted(set(files)):
        try:
            out[f] = hashlib.sha256(ports.storage().binary(root / f)).hexdigest()
        except OSError:
            out[f] = None
    return out


def _evidence_files(root: Path, evidence: list[str]) -> list[str]:
    # Prefer the complete path at the start of a finding, including spaces.
    paths = set()
    for entry in evidence:
        text = str(entry)
        candidate = text.split(":", 1)[0]
        names = [candidate] if " " in candidate and Path(candidate).suffix else []
        for name in [*names, *_PATH.findall(text)]:
            relative = Path(name)
            if relative.is_absolute() or ".." in relative.parts or len(name) > 512:
                continue
            try:
                path = root / relative
                if path.is_file() and path.resolve().is_relative_to(root.resolve()):
                    paths.add(name)
                    if name == candidate and names:
                        break
            except (OSError, RuntimeError, ValueError):
                continue
    return sorted(paths)


def _decision_summary(root: Path, journal_root: Path, evidence: dict, *, write: bool = True) -> tuple[list, list]:
    """Keep a small display window. Earlier decisions can still cover current evidence."""
    latest = {}
    pending = {rid: _digests(root, files) for rid, files in evidence.items() if files}
    path = journal_root / DECISIONS
    head = history.journal_head(path)
    for index, d in enumerate(history.newest(path, head), 1):
        rid = d.get("rule")
        if isinstance(rid, str) and rid and d.get("decision") and rid not in latest:
            latest[rid] = {k: v for k, v in d.items() if k != "files"}
        if index >= assessment.ADR_WINDOW or len(latest) == assessment.ADR_DECISIONS:
            break
    settled = []
    if pending:
        decisions = history.decision_index(path, head, write=write)
        settled = [rule for rule, files in pending.items() if any(
            files.items() <= saved.items() for saved in decisions.get(rule, {}).values())]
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
    path = root / DECISIONS
    previous = history.decision_index(path, history.journal_head(path), write=False)
    index = {rule: dict(rows) for rule, rows in previous.items()}
    head = history.append(path, entries)
    history.add_evidence(index, entries)
    history.save_decision_index(path, head, index)


def _release_history(root: Path, cfg, graph: Graph, current: dict) -> dict:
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
        if commit == head and tag not in saved_names:
            try:
                history.save(root, tag, current)
                saved.append(tag)
                saved_names.add(tag)
            except (OSError, ValueError):
                pass
    tagged = {t for t, _ in tags}
    current_tags = {t for t, c in tags if c == head}
    order = [t for t, _ in tags if t in saved_names] + [s for s in saved if s not in tagged]
    out: dict = history.version_window(order)
    prev = [t for t in order if t not in current_tags]
    if prev:
        try:
            out["compared_to"] = prev[-1]
            out["changes"] = _metrics.compare(cfg, current, history.load(root, prev[-1]), prev[-1])
        except (OSError, ValueError, KeyError):
            out["error"] = f"cannot read metrics for {prev[-1]}"
    return out


def _unchanged(root, results, evidence, changed, cfg):
    """A small presentation cache. Never changes enforcement or marks a review settled."""
    try:
        key = hashlib.sha256(str(root.resolve()).encode()).hexdigest()
        path = ports.files().cache_dir() / "cleararch" / "alerts" / (key + ".json")
        today = _dt.date.today().isoformat()
        try:
            saved = json.loads(ports.storage().binary(path))
        except (ValueError, OSError):
            saved = {}
        old = saved.get("rules") if isinstance(saved, dict) and saved.get("day") == today else {}
        old = old if isinstance(old, dict) else {}
        current = {}
        repeated = []
        affected = {c.name for f in changed if (c := cfg.component_of(f)) and not cfg.is_test(f)}
        for r in results:
            if r["status"] != "warn":
                continue
            rule = r["id"]
            # Include evidence beyond the display limit. Changed evidence files
            # are always expanded, even when the message text stayed the same.
            body = json.dumps([r, evidence[rule]], sort_keys=True).encode()
            current[rule] = hashlib.sha256(body).hexdigest()
            if old.get(rule) != current[rule] or changed.intersection(_evidence_files(root, evidence[rule])):
                continue
            if rule.startswith("MET-") or rule == "DEC-03":
                if any(name in str(line) for name in affected for line in evidence[rule]):
                    continue
            repeated.append(rule)
        if current != old:
            history.atomic_write(path, json.dumps({"day": today, "rules": current}).encode())
        return repeated
    except (OSError, RuntimeError, ValueError):
        return []


def run(root: Path, strict, graph: Graph, found: list, changed: set[str] | None, sources: list[str],
        build_graph, debt: int, exceptions: int, expired: int, write: bool = True,
        decisions_root: Path | None = None, commits=None, dirty=(), routine=False) -> dict:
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
    co, counts = _co_change(commits or (), set(graph.files))
    findings, rate = metric_findings(cfg, graph, m, commits, dirty)
    found = [*found, *findings]
    added = set(ports.vcs().added_files(root)) if changed is not None else set()
    all_files = ports.files().list_files(root)
    links, targets = ports.files().build_links(root, all_files)
    inputs = assessment.Inputs(
        cfg=cfg, graph=graph, found=found, metrics=m, summary=_metrics.summary(m), test_graph=test_graph,
        changed=changed, modified=(changed - added) if changed is not None else set(),
        co_change=co, change_rate=rate, window_days=cfg.volatility_days, history_available=commits is not None,
        build_links=links, build_targets=targets,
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
    recent, settled = _decision_summary(root, decisions_root or root, evidence, write=write or routine)
    focused = routine and changed is not None
    repeated = _unchanged(root, results, full_evidence, changed, cfg) if focused else []
    checklist = [r for r in asks if not evidence[r["id"]]]
    if focused:
        active = assessment.relevant_questions(inputs)
        checklist = [r for r in checklist if r["id"] in active or
                     (r["status"] in ("warn", "fail") and r["id"] not in repeated)]
    adr_file = None
    if write:
        text = assessment.adr(results, root.name, recent)
        path = root / ADR_PATH
        try:
            old = ports.storage().text(path) if path.is_file() else None
            if old != text:
                history.atomic_write(path, text.encode())
            adr_file = str(path)
        except OSError:
            adr_file = None
    return {"overview": overview, "rules": results, "adr": adr_file, "settled": settled,
            "unchanged": repeated,
            "evidence_files": {rid: files for rid, files in evidence.items() if files},
            "review": [{"rule": r["id"], "ask": r["ask"], "evidence": r.get("evidence", [])[:5],
                        "files": evidence[r["id"]]}
                       for r in asks if evidence[r["id"]] and r["id"] not in settled],
            "checklist": [{"rule": r["id"], "ask": r["ask"]} for r in checklist]}
