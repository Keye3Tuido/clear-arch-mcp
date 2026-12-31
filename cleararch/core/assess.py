"""Use case: assess every rule, record decisions, and keep the ADR up to date.

Collects the inputs that ``domain.assessment`` needs (test-code graph, git change history,
build links, saved release metrics), runs it, writes the ADR and returns the results.
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import hashlib
import json
from pathlib import Path

from cleararch.domain import assessment

from . import history, measurements, ports, risk_review
from .graph import Graph

ADR_PATH = Path("docs") / "adr" / "architecture-assessment.md"
DECISIONS = Path(".cleararch") / "decisions.jsonl"


def document_reviews(rules):
    return {r["id"]: r["arch4docs"]["signature"] for r in rules if r.get("arch4docs", {}).get("signature")}


def _decision_summary(root: Path, journal_root: Path, evidence: dict, *, write: bool = True,
                      reviews: dict | None = None, signatures: dict | None = None) -> tuple[list, list]:
    """Keep a small display window. Earlier decisions can still cover current evidence."""
    latest = {}
    signatures = signatures or {}
    pending = {rid: risk_review.file_digests(root, files) for rid, files in evidence.items() if files}
    path = journal_root / DECISIONS
    head = history.journal_head(path)
    for index, d in enumerate(history.newest(path, head), 1):
        rid = d.get("rule")
        if isinstance(rid, str) and rid and d.get("decision") and rid not in latest:
            latest[rid] = {k: v for k, v in d.items() if k not in ("files", "doc_relations", "retire_doc_relations")}
            # A decision may still be useful as history even when its evidence changed.
            latest[rid]["evidence_state"] = (
                "evidence matches" if pending.get(rid) and pending[rid] == d.get("files")
                and signatures.get(rid) == d.get("document_review")
                else "historical")
        if index >= assessment.ADR_WINDOW or len(latest) == assessment.ADR_DECISIONS:
            break
    settled = []
    if pending or reviews is not None:
        decisions = history.decision_index(path, head, write=write)
        if reviews is not None:
            reviews.update(decisions.get("@risk", {}))
        settled = [rule for rule, files in pending.items()
                   if decisions.get(rule, {}).get(history.evidence_key(files, signatures.get(rule, ""))) == files]
    return list(latest.values()), sorted(settled)


def decision_entry(root: Path, rule: str, decision: str, reason: str, by: str, files: list[str]) -> dict:
    """A decision bound to the current content of ``files`` (the rule's evidence)."""
    if not decision.strip():
        raise ValueError("decision must not be empty")
    return {"rule": rule.strip().upper(), "decision": decision.strip(), "reason": reason.strip(),
            "by": by.strip() or "agent", "date": _dt.date.today().isoformat(),
            "files": risk_review.file_digests(root, files)}


def append_decisions(root: Path, entries: list[dict]) -> bool:
    """Append all entries in one write, so a batch is recorded whole."""
    path = root / DECISIONS
    head = history.journal_head(path)
    previous = history.decision_index(path, head, write=False)
    current = previous.get("@arch4docs", {})
    if entries and all(e.get("doc_relations") and not e.get("retire_doc_relations") for e in entries):
        # A retry on another day must not refresh the date of the original judgement.
        if all({**current.get(r["key"], {}), "date": r["date"]} == r
               for e in entries for r in history.relation_records(e)):
            return False
    index = {rule: dict(rows) for rule, rows in previous.items()}
    head = history.append(path, entries)
    history.add_evidence(index, entries, appending=True)
    history.save_decision_index(path, head, index)
    return True


def _unchanged(root, evaluation: assessment.Evaluation, changed, cfg):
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
        for r in evaluation.rules:
            if r["status"] != "warn":
                continue
            rule = r["id"]
            # Alerts contain their complete evidence, including repeated findings.
            body = json.dumps(r, sort_keys=True).encode()
            current[rule] = hashlib.sha256(body).hexdigest()
            sources = evaluation.evidence[rule]
            if (old.get(rule) != current[rule] or not changed.isdisjoint(sources.files)
                    or not affected.isdisjoint(sources.components)):
                continue
            repeated.append(rule)
        if current != old:
            history.atomic_write(path, json.dumps({"day": today, "rules": current}).encode())
        return repeated
    except (OSError, RuntimeError, ValueError):
        return []


def run(root: Path, strict, graph: Graph, found: list, changed: set[str] | None, sources: list[str],
        build_graph, debt: int, exceptions: int, expired: int, write: bool = True,
        decisions_root: Path | None = None, commits=None, dirty=(), routine=False,
        snapshot: measurements.Snapshot | None = None, can_review: bool = False) -> dict:
    """``decisions_root`` is the real project when ``root`` is a snapshot of the index."""
    cfg = strict
    if snapshot is None:
        snapshot = measurements.measure(cfg, graph, commits, dirty)
    activity = snapshot.activity
    notes: list[str] = []
    tests = [f for f in sources if cfg.is_test(f)]
    test_graph = Graph()
    test_error = ""
    if tests:
        tcfg = dataclasses.replace(cfg, ignore=[])
        try:
            test_graph, _ = build_graph(root, tcfg, tests)
        except Exception as exc:  # Keep production checks usable and disclose the gap.
            test_error = f"test dependency analysis incomplete (TST-02, TST-03, TST-05): {exc}"
    found = [*found, *snapshot.alerts]
    repository = decisions_root or root
    staged = repository != root
    touched = changed if changed is not None else set(dirty) & graph.files
    added = set(ports.vcs().added_files(repository, staged=staged)) if touched else set()
    all_files = ports.inventory(root)
    links, targets = ports.files().build_links(root, all_files)
    inputs = assessment.Inputs(
        cfg=cfg, graph=graph, found=found, metrics=snapshot.table, summary=snapshot.summary,
        test_graph=test_graph,
        test_error=test_error,
        changed=changed, modified=touched - added,
        co_change=activity.pairs, change_rate=activity.rates, window_days=cfg.volatility_days,
        history_available=activity.volatile is not None,
        build_links=links, build_targets=targets,
        root_files={f for f in all_files if "/" not in f},
        history=measurements.release_history(repository, cfg, snapshot, save=not staged, notes=notes),
        debt=debt, exceptions=exceptions, expired_exceptions=expired,
        deploy_units=ports.files().deploy_units(all_files))
    evaluation = assessment.evaluate(inputs)
    results = evaluation.rules
    asks = [r for r in results if r.get("ask")]
    evidence = {r["id"]: sorted(evaluation.evidence[r["id"]].files) for r in asks}
    notes.extend([test_error] if test_error else test_graph.analysis_notes())
    reviews: dict = {}
    verification_errors: list[str] = []
    try:
        recent, settled = _decision_summary(root, repository, evidence, write=write or routine,
                                            signatures=document_reviews(results),
                                            reviews=reviews if can_review else None)
    except (OSError, ValueError, RuntimeError) as exc:
        recent, settled = [], []
        write = False
        verification_errors.append(f"cannot verify recorded decisions: {exc}")
    if can_review and not verification_errors and not notes:
        try:
            risk_review.apply(root, inputs, evaluation, reviews)
            # History reviews bind to the graph and joint changes, not file lists.
            matched = {r["id"] for r in results if r.get("review_state") == "reviewed"}
            for entry in recent:
                rid = entry["rule"]
                if rid in matched and entry.get("review_token") == reviews[rid]["review_token"]:
                    entry["evidence_state"] = "evidence matches"
        except (OSError, ValueError, RuntimeError) as exc:
            verification_errors.append(f"cannot verify change history review: {exc}")
    overview = assessment.overview(results)
    focused = routine and changed is not None
    repeated = _unchanged(root, evaluation, changed, cfg) if focused else []
    checklist = [r for r in asks if not evidence[r["id"]]]
    if focused:
        active = assessment.relevant_questions(inputs)
        checklist = [r for r in checklist if r["id"] in active or
                     (r["status"] in ("warn", "fail") and r["id"] not in repeated)]
    adr_file = None
    path = root / ADR_PATH
    adr_stale = None
    if write or (not routine and not staged and not verification_errors and path.is_file()):
        try:
            text = assessment.adr(results, root.name, recent, full_project=changed is None)
            if path.resolve() != path or path.is_symlink():
                raise ValueError("linked destination; keeping the existing file")
            old = ports.storage().text(path) if path.is_file() else None
            if write:
                if old is not None and not (
                    old.startswith("# ADR: architecture assessment of ")
                    and "\n\nGenerated by cleararch." in old[:512]
                ):
                    raise ValueError("not a generated assessment; keeping the existing file")
                if old != text:
                    history.atomic_write(path, text.encode())
                adr_file = str(path)
                adr_stale = False
            else:
                adr_stale = old != text
        except (OSError, ValueError) as exc:
            verification_errors.append(f"cannot update {ADR_PATH.as_posix()}: {exc}")
    return {"overview": overview, "rules": results, "adr": adr_file, "adr_stale": adr_stale, "settled": settled,
            "analysis_notes": notes + verification_errors,
            "verification_errors": verification_errors,
            "unchanged": repeated,
            "evidence_files": {rid: files for rid, files in evidence.items() if files},
            "review": [{"rule": r["id"], "ask": r["ask"], "evidence": evaluation.evidence[r["id"]].lines,
                        "files": evidence[r["id"]]}
                       for r in asks if evidence[r["id"]] and r["id"] not in settled],
            "checklist": [{"rule": r["id"], "ask": r["ask"]} for r in checklist]}
