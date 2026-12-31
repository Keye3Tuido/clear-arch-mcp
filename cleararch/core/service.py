"""Use cases shared by every entry point (CLI, MCP, git hook).

Each function takes an explicit project root and returns plain dicts, so adapters only
translate arguments and format output. Project preparation maintains the inferred layout.
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Iterable, get_args

from . import DEFAULT_INCLUDE, Include, Scope, ServiceError
from . import configstore, doc_relations, documents, extraction, measurements, navigation, ports
from . import assess as _assess
from .checks import build_graph, finding, scoped
from . import config as _config
from . import standard as _project_standard
from . import waivers as _waivers
# Keep the established Python lookup API while the catalog owns rule parsing.
from .catalog import (
    SELF_REVIEW, SELF_REVIEW_QUESTIONS as SELF_REVIEW_QUESTIONS, _rule_rows as _rule_rows,
    rule as rule, rule_ids, rules_document as rules_document, self_review as self_review,
)
from .graph import Graph
from .preflight import can_depend as can_depend
from .project import (
    NoAdapter, _log_layout as _log_layout, config_lock as _ConfigLock, find_root, inputs,
    layout as layout, load as _load, prepare, rebaseline_safely as rebaseline_safely,
    record_hashes, relative, root_path, source_files, read_state, write_baseline as write_baseline,
)


# ---------------------------------------------------------------- arch_context

def context(project_root: str | Path, paths: Iterable[str] = (), *, query: str = "", doc_offset: int = 0,
            doc_terms: list[list[str]] | None = None, doc_plan: bool = False) -> dict:
    if doc_plan and (query.strip() or doc_terms is not None):
        raise ServiceError("use doc_plan with optional paths and doc_offset, separately from query or doc_terms")
    if type(doc_offset) is not int or doc_offset < 0:
        raise ServiceError("doc_offset must be a non-negative integer")
    if doc_terms is not None and query.strip():
        raise ServiceError("choose query or doc_terms for this lookup")
    try:
        groups = navigation.phrase_groups(doc_terms)
    except ValueError as exc:
        raise ServiceError(str(exc)) from exc
    try:
        root, notes = prepare(project_root)
    except NoAdapter as gap:
        return {"root": str(gap.root), "architecture": gap.facts(), "notes": [],
                "hint": "No supported sources. Continue normally without setting up a layout."}
    cfg = _load(root)
    paths = [relative(root, p) for p in inputs(project_root, root, paths)]
    try:
        dirty = set(_dirty(root))
        architecture = _project_standard.preview(root, cfg, set(paths) | dirty,
                                                 lookup=(paths, query, doc_offset, groups, doc_plan, dirty))
    except (ports.PluginError, ServiceError, OSError, ValueError) as exc:
        notes.append(f"Dependency analysis unavailable: {exc}")
        architecture = None
    if not paths:
        return {"architecture": architecture, "root": str(root), "notes": notes, "confirmed": cfg.confirmed, "layers": cfg.layers,
                "components": [{"name": c.name, "layer": c.layer, "path": c.path,
                                "public": list(c.public)} for c in cfg.components],
                "hint": "Only outer layers may depend on inner ones. Layers, innermost first: "
                        + " -> ".join(cfg.layers)}
    out = []
    for p in paths:
        c = cfg.component_of(p)
        if c is None or cfg.is_ignored(p):
            out.append({"path": p, "unregistered": c is None,
                        "ignored": cfg.is_ignored(p),
                        "hint": ("Excluded by arch.yml. Selected sources under automatic exclusions still receive scoped checks." if cfg.is_ignored(p) else
                                 ("Not inside any component yet. Once it holds a source file, cleararch registers "
                                  "its directory; set that component's layer with arch_layout (STR-04)."
                                  if cfg.auto else
                                  "Not inside any component. Ask a person to register it in arch.yml (STR-04), "
                                  "or use a registered component."))})
            continue
        rank = cfg.layer_rank(c.layer)
        allowed_layers = cfg.layers[: rank + 1]
        out.append({
            "path": p, "unregistered": False, "component": c.name, "layer": c.layer,
            "public": list(c.public),
            "may_depend_on_layers": allowed_layers,
            "may_depend_on_components": sorted(o.name for o in cfg.components
                                               if o.name != c.name and o.layer in allowed_layers),
            "forbidden_libraries": cfg.forbidden.get(c.layer, []),
        })
    return {"architecture": architecture, "root": str(root), "notes": notes, "confirmed": cfg.confirmed, "paths": out}


# ---------------------------------------------------------------- arch_check

def _scope_files(root: Path, scope: Scope, base: str, files: Iterable[str]) -> list[str] | None:
    try:
        if scope == "full":
            return None
        if scope == "changed":
            return ports.worktree().changed(root, base)
        if scope == "files":
            out = set()
            for f in files:
                rel = relative(root, f)
                if (root / rel).is_dir():  # a directory: every source file under it
                    prefix = "" if rel in (".", "") else rel.rstrip("/") + "/"
                    out |= {x for x in source_files(root) if x.startswith(prefix)}
                    out |= {s for s in ports.repository().submodules(root)
                            if s.startswith(prefix) or rel == s or rel.startswith(s + "/")}
                else:
                    out.add(rel)
            return sorted(out)
    except ports.VcsError as e:
        raise ServiceError(f"git: {e}") from e
    raise ServiceError(f"unknown scope: {scope}")


def check(project_root: str | Path, scope: Scope = "changed", base: str = "HEAD",
          files: Iterable[str] = (), include: Iterable[str] = DEFAULT_INCLUDE,
          use_baseline: bool = True, today: _dt.date | None = None,
          *, routine: bool = False, refresh_adr: bool = True) -> dict:
    include = set(include) or set(DEFAULT_INCLUDE)
    unknown = include.difference(get_args(Include))
    if unknown:
        raise ServiceError(f"unknown include values: {', '.join(sorted(unknown))}")
    try:
        if scope == "staged":
            root = find_root(project_root)
            if ports.repository().in_work_tree(root):
                return _check_staged(root, include, use_baseline, today, routine=routine)
        root, prep_notes = prepare(project_root)
    except NoAdapter as gap:
        return {"architecture": gap.facts(), "scope": scope, "files_checked": 0, "blocking": [],
                "warnings": [], "baseline_hits": 0, "self_review": [], "metrics": None,
                "notes": ["No supported sources. No layout or baseline created."], "standard": None}
    files = inputs(project_root, root, files)
    if scope == "staged" or (scope == "changed" and not ports.repository().in_work_tree(root)):
        prep_notes = [*prep_notes, f"{root} is not a git work tree, so the whole project was checked"]
        scope = "full"
    selected = _scope_files(root, scope, base, files)
    return _check_tree(root, root, scope, selected, include, use_baseline, today, prep_notes,
                       routine=routine, refresh_adr=refresh_adr, base=base if scope == "changed" else "")


def _check_staged(root: Path, include: set[str], use_baseline: bool, today: _dt.date | None,
                  *, routine: bool) -> dict:
    """Read staged policy first, even when the working copy is incomplete."""
    worktree = ports.worktree()
    try:
        selected = worktree.staged(root)
        with worktree.staged_tree(root) as tree, extraction.snapshot_plugins(tree, root):
            notes = ["checked the staged (index) version of each file"]
            if not (tree / _config.CONFIG_NAME).is_file():
                _, local_notes = prepare(root)
                notes.append("arch.yml is absent from the index; using the local layout")
                notes.extend(local_notes)
            layout_notes = configstore.prepare_index(root, tree, source_files(tree))
            if layout_notes:
                # Maintain the local layout as usual, without feeding its contents into the check.
                try:
                    prepare(root)
                except ServiceError as e:
                    notes.append(f"could not refresh the working copy of arch.yml: {e}")
                notes.extend(layout_notes)
            return _check_tree(root, tree, "staged", selected, include, use_baseline, today, notes,
                               routine=routine, refresh_adr=False)
    except ports.VcsError as e:
        raise ServiceError(f"git: {e}") from e
    except (_config.ConfigError, OSError) as e:
        raise ServiceError(f"staged check: {e}") from e


def _dirty(root):
    try:
        return ports.worktree().changed(root)
    except ports.VcsError:
        return []


@ports.file_snapshot()
def _check_tree(root: Path, tree: Path, scope: str, selected: list[str] | None, include: set[str],
                use_baseline: bool, today: _dt.date | None, notes: list[str],
                *, routine=False, refresh_adr=True, base="HEAD") -> dict:
    """Run the check on ``tree`` (the project, or a snapshot of its index)."""
    cfg = _load(tree)
    commits = ports.vcs().commits(root, cfg.volatility_days)
    dirty = (selected or []) if scope in ("changed", "staged") else _dirty(root)
    # A hand-edited layout can change any result. An auto-layout refresh alone cannot.
    cfg = _project_standard.include_edits(cfg, selected or dirty)
    config_changed = selected is not None and _config.CONFIG_NAME in selected and not cfg.auto
    decision_changed = selected is not None and any(
        p == doc_relations.JOURNAL.as_posix() or p.startswith(".cleararch/archive/decisions/") for p in selected)
    only = None if config_changed else selected
    needs_full = only is None or bool(include & {"cycles", "metrics"})
    if only and not needs_full:
        # Even a deps-only check needs unchanged referrers on deletion. Reuse this
        # complete graph for the project standard instead of extracting it twice.
        needs_full = extraction.document_context(tree, cfg)
    graph = None
    extra = None
    snapshot = None
    if only != [] or "metrics" in include:
        graph, extra = build_graph(tree, cfg, None if needs_full else only)
        if only:
            affected = documents.wiki_affected(root, graph, set(only), base, notes)
            if decision_changed:
                affected.update(doc_relations.changed_endpoints(root, tree, base, graph))
            if affected:
                only = sorted(set(only).union(affected))
        if "metrics" in include:
            snapshot = measurements.measure(cfg, graph, commits, dirty)

    standard = _standard(tree, cfg, graph if needs_full else None, extra if needs_full else None,
                         today, history=root, changed=None if only is None else set(only),
                         commits=commits, dirty=dirty, snapshot=snapshot,
                         routine=routine, refresh_adr=refresh_adr,
                         doc_base=base if scope == "changed" else None)
    architecture = standard.pop("architecture")
    architecture["policy"]["meets_standard"] = standard["meets_standard"]
    notes = list(dict.fromkeys([*notes, *standard["analysis_notes"]]))
    metrics_out = snapshot.payload() if snapshot is not None else None
    if only == []:
        return {"architecture": architecture, "scope": scope, "files_checked": 0, "blocking": [], "warnings": [],
                "baseline_hits": 0, "self_review": [], "metrics": metrics_out,
                "notes": notes, "standard": standard}

    assert graph is not None and extra is not None
    findings = scoped(tree, cfg, graph, extra, only, cycles="cycles" in include, today=today,
                      use_baseline=use_baseline, metrics=snapshot.alerts if snapshot else [])
    for item in architecture["coverage"]["skipped"]:
        findings["warnings"].append({
            "rule": "COVERAGE", "severity": "warning", "file": item["file"], "line": 0,
            "component": "", "subject": item["reason"], "message": "Source outside policy checks: " + item["reason"],
            "fix": "Verify the exclusion and language settings before relying on this result."})
    touched_source = only is None or any(not f.endswith(".yml") for f in (only or []))
    return {
        "architecture": architecture,
        "scope": scope,
        "files_checked": len(graph.files) if only is None else len(set(only) & graph.files),
        **findings,
        "self_review": _self_review(standard) if touched_source else [],
        "metrics": metrics_out,
        "notes": notes,
        "standard": standard,
    }


def _self_review(standard: dict) -> list[str]:
    a = standard.get("assessment") or {}
    if "error" in a or "review" not in a:  # the assessment failed: fall back to the fixed list
        return list(SELF_REVIEW)
    return [r["rule"] for r in a["review"]]


def _standard(root: Path, cfg: _config.Config, graph: Graph | None, extra: list | None,
              today: _dt.date | None, history: Path | None = None, changed: set[str] | None = None,
              commits=None, dirty=(), routine=False, refresh_adr=True,
              snapshot: measurements.Snapshot | None = None, doc_base=None) -> dict:
    try:
        return _project_standard.evaluate(
            root, cfg, graph, extra, today, state=read_state(root), sources=source_files(root), build_graph=build_graph,
            history=history, changed=changed, commits=commits, dirty=dirty, routine=routine,
            refresh_adr=refresh_adr, snapshot=snapshot, doc_base=doc_base)
    except ports.PluginError as exc:
        raise ServiceError(str(exc)) from exc


# ---------------------------------------------------------------- arch_metrics

def metrics(project_root: str | Path, components: Iterable[str] = (), compare_to: str | None = None,
            save_as: str | None = None) -> dict:
    root, notes = prepare(project_root)
    cfg = _load(root)
    graph, _ = build_graph(root, cfg, None)
    commits = ports.vcs().commits(root, cfg.volatility_days)
    notes = [*notes, *graph.analysis_notes()]
    if commits is None:
        notes.append("Git history unavailable. Component volatility is unknown.")
    snapshot = measurements.measure(cfg, graph, commits, _dirty(root), include_pairs=False)
    wanted = set(components)
    out = measurements.report(root, cfg, snapshot, wanted, compare_to, save_as)
    out["warnings"] = [finding(v) for v in snapshot.alerts if not wanted or v.component in wanted]
    out["notes"] = notes
    return out


# ---------------------------------------------------------------- exceptions (arch_request_exception)

def request_exception(project_root: str | Path, rule: str, path: str, reason: str, expires: str) -> dict:
    root, _ = prepare(project_root)
    path = inputs(project_root, root, [path])[0]
    try:
        known = rule_ids() | set(_config.DEFAULT_SEVERITY)
        return _waivers.request(root, rule, path, reason, expires, known_rules=known)
    except _waivers.WaiverError as e:
        raise ServiceError(str(e)) from e


def pending_exceptions(project_root: str | Path) -> list[dict]:
    try:
        return _waivers.pending(prepare(project_root)[0])
    except _waivers.WaiverError as e:
        raise ServiceError(str(e)) from e


def decide_exception(project_root: str | Path, request_id: str, approve: bool, by: str) -> dict:
    """Human-only step (CLI). Never exposed over MCP."""
    root = root_path(project_root)
    try:
        with _ConfigLock(root):
            out = _waivers.approve(root, request_id, by) if approve else _waivers.reject(root, request_id, by)
            record_hashes(root)
            return out
    except _waivers.WaiverError as e:
        raise ServiceError(str(e)) from e


# ---------------------------------------------------------------- decisions (arch_record_decision)

def record_decision(project_root: str | Path, rule: str, decision: str, reason: str = "", by: str = "agent") -> dict:
    """Record the conclusion for a rule that needs judgement; it is written into the ADR."""
    out = record_decisions(project_root, [{"rule": rule, "decision": decision, "reason": reason}], by)
    return {"recorded": out["recorded"], "adr": out["adr"], "next_step": out["next_step"]}


def _review_files(project_root: str | Path, rules_wanted: set[str], tokens: dict[str, str], *,
                  full_project: bool) -> tuple[dict[str, list[str]], dict[str, str]]:
    """A full review binds all evidence. Otherwise prefer the change, falling back to full."""
    out: dict[str, list[str]] = {}
    signatures = {}
    for scope in (("full",) if full_project else ("changed", "full")):
        if not full_project and scope == "full" and rules_wanted <= set(out) | tokens.keys():
            break
        try:
            a = check(project_root, scope=scope, refresh_adr=False)["standard"].get("assessment") or {}
        except ServiceError:
            if tokens or full_project:
                raise
            continue
        if tokens:
            current = {r["id"]: r.get("review_token") for r in a.get("rules", [])}
            for rule, token in tokens.items():
                if current.get(rule) != token:
                    raise ServiceError(f"{rule}: stale or unavailable evidence. Recheck and review the current findings.")
        # Every rule with file evidence, including ones already settled, so re-recording a
        # settled rule keeps it bound to its files.
        current = _assess.document_reviews(a.get("rules", []))
        for rule, files in (a.get("evidence_files") or {}).items():
            if rule not in out:
                out[rule] = files
                if rule in current:
                    signatures[rule] = current[rule]
    return out, signatures


def record_decisions(project_root: str | Path, items: Iterable[dict], by: str = "agent",
                     *, full_project: bool = False) -> dict:
    """Record several conclusions in one call. All are validated before any is written."""
    root, _ = prepare(project_root)
    items = list(items)
    if not items:
        raise ServiceError("no decisions given")
    rows = rule_ids()
    clean = []
    tokens = {}
    bindings = {}
    for it in items:
        if not isinstance(it, dict) or not all(isinstance(it.get(k, ""), str) for k in ("rule", "decision", "reason")):
            raise ServiceError("each decision needs text fields rule, decision and (optional) reason")
        rule = it.get("rule", "").strip().upper()
        if rule not in rows:
            raise ServiceError(f"unknown rule {it.get('rule')}; see arch_rule for valid ids")
        if not it.get("decision", "").strip():
            raise ServiceError(f"decision for {rule} must not be empty")
        relations = it.get("doc_relations", [])
        retired = it.get("retire_doc_relations", [])
        if not isinstance(relations, list) or not isinstance(retired, list) or len(relations) + len(retired) > 64:
            raise ServiceError("provide lists of at most 64 document relation changes per decision")
        if relations or retired:
            if not it.get("reason", "").strip() or it.get("review_token") or rule in ("CMP-02", "DEC-03"):
                raise ServiceError("a document relation requires a reason and a separate non-history decision")
            bindings[len(clean)] = (relations, retired)
        token = it.get("review_token", "")
        if token:
            if not isinstance(token, str) or not it.get("reason", "").strip():
                raise ServiceError("a history review requires a review token and supporting reason")
            tokens[rule] = token
        clean.append((rule, it["decision"], it.get("reason", "")))
    if any(sum(r == rule for r, _, _ in clean) != 1 for rule in tokens):
        raise ServiceError("provide one review per history rule")
    # Bind each decision to the rule's evidence as computed now, not to an earlier check.
    reviews = {r for i, (r, _, _) in enumerate(clean) if i not in bindings}
    files, signatures = _review_files(root, reviews, tokens, full_project=full_project) if reviews else ({}, {})
    try:
        entries = [_assess.decision_entry(root, r, d, why, by, [] if i in bindings else files.get(r, []))
                   for i, (r, d, why) in enumerate(clean)]
        for entry in entries:
            if entry["files"] and entry["rule"] in signatures:
                entry["document_review"] = signatures[entry["rule"]]
            if entry["rule"] in tokens:
                entry["review_token"] = tokens[entry["rule"]]
        with _ConfigLock(root):
            # Match the latest journal and file evidence while holding the writer lock.
            # An individual relation never approves all other candidates of the rule.
            if bindings:
                graph, _ = build_graph(root, _load(root), None)
                doc_relations.Endpoints(root, graph).bind(entries, bindings)
            written = _assess.append_decisions(root, entries)
    except (ValueError, OSError) as e:
        raise ServiceError(str(e)) from e
    return {"recorded": entries[0], "recorded_all": entries, "written": written, "adr": str(root / _assess.ADR_PATH),
            "next_step": ("Recheck the source and target paths. Updated units or code require fresh evidence."
                          if bindings else "each decision stays valid until a file in its evidence changes; "
                          "the ADR is regenerated on the next arch_check")}
