"""Use cases shared by every entry point (CLI, MCP, git hook).

Each function takes an explicit project root and returns plain dicts, so adapters only
translate arguments and format output. Nothing here writes source files or arch.yml.
"""
from __future__ import annotations

import datetime as _dt
import re as _re
from dataclasses import asdict
from pathlib import Path, PurePosixPath
from typing import Iterable, Literal

from . import baseline as _baseline
from . import config as _config
from . import gitchanges, metrics as _metrics, plugin_host, rules
from . import waivers as _waivers
from .model import Graph, Violation

Scope = Literal["changed", "staged", "files", "full"]
SELF_REVIEW = ["CMP-01", "CLS-01", "CMP-06", "DEP-07", "TST-02"]


class ServiceError(ValueError):
    pass


def _root(project_root: str | Path) -> Path:
    root = Path(project_root).expanduser()
    if not root.is_absolute():
        raise ServiceError(f"project_root must be an absolute path: {project_root}")
    root = root.resolve()
    if not root.is_dir():
        raise ServiceError(f"project_root is not a directory: {root}")
    return root


def _rel(root: Path, path: str) -> str:
    p = Path(path)
    if p.is_absolute():
        try:
            return p.resolve().relative_to(root).as_posix()
        except ValueError as e:
            raise ServiceError(f"path is outside project_root: {path}") from e
    pp = PurePosixPath(path.replace("\\", "/"))
    if ".." in pp.parts:
        raise ServiceError(f"path must stay inside project_root: {path}")
    return str(pp)


def _load(root: Path) -> _config.Config:
    try:
        return _config.load(root)
    except _config.ConfigError as e:
        raise ServiceError(str(e)) from e


def _violation(v: Violation) -> dict:
    return {"rule": v.rule, "file": v.file, "line": v.line, "subject": v.subject,
            "message": v.message, "fix": v.fix, "severity": v.severity}


# ---------------------------------------------------------------- arch_context

def context(project_root: str | Path, paths: Iterable[str] = ()) -> dict:
    root = _root(project_root)
    cfg = _load(root)
    paths = [_rel(root, p) for p in paths]
    if not paths:
        return {"layers": cfg.layers,
                "components": [{"name": c.name, "layer": c.layer, "path": c.path,
                                "public": list(c.public)} for c in cfg.components],
                "hint": "Only outer layers may depend on inner ones. Layers, innermost first: "
                        + " -> ".join(cfg.layers)}
    out = []
    for p in paths:
        c = cfg.component_of(p)
        if c is None:
            out.append({"path": p, "unregistered": True,
                        "hint": "Register this directory as a component in arch.yml first (STR-04)."})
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
    return {"paths": out}


# ---------------------------------------------------------------- arch_can_depend

def can_depend(project_root: str | Path, src: str, targets: Iterable[str]) -> dict:
    root = _root(project_root)
    cfg = _load(root)
    src = _rel(root, src)
    if cfg.component_of(src) is None:
        raise ServiceError(f"{src} is not inside any component; register it in arch.yml first (STR-04)")
    results = []
    for t in targets:
        internal = "/" in t.replace("\\", "/") and cfg.component_of(_rel(root, t)) is not None
        v = (rules.dependency_violation(cfg, src, _rel(root, t)) if internal
             else rules.external_violation(cfg, src, t))
        if v and cfg.severity.get(v[0]) != "off" and not cfg.exception_for(v[0], src, _dt.date.today()):
            results.append({"target": t, "allowed": False, "rule": v[0], "reason": v[1], "fix": v[2]})
        else:
            results.append({"target": t, "allowed": True})
    return {"from": src, "results": results}


# ---------------------------------------------------------------- arch_check

def _plugins(root: Path, cfg: _config.Config) -> list[plugin_host.Plugin]:
    try:
        return plugin_host.select(plugin_host.discover(), root, cfg.languages)
    except plugin_host.PluginError as e:
        raise ServiceError(str(e)) from e


def build_graph(root: Path, cfg: _config.Config, files: list[str] | None) -> tuple[Graph, list[Violation]]:
    graph, extra = Graph(), []
    try:
        for p in _plugins(root, cfg):
            graph.merge(plugin_host.extract(p, root, files))
            extra.extend(plugin_host.checks(p, root, files, {"layers": cfg.layers}))
    except plugin_host.PluginError as e:
        raise ServiceError(str(e)) from e
    return graph, extra


def _scope_files(root: Path, scope: Scope, base: str, files: Iterable[str]) -> list[str] | None:
    try:
        if scope == "full":
            return None
        if scope == "staged":
            return gitchanges.staged(root)
        if scope == "changed":
            return gitchanges.changed(root, base)
        if scope == "files":
            return sorted({_rel(root, f) for f in files})
    except gitchanges.GitError as e:
        raise ServiceError(f"git: {e}") from e
    raise ServiceError(f"unknown scope: {scope}")


def check(project_root: str | Path, scope: Scope = "changed", base: str = "HEAD",
          files: Iterable[str] = (), include: Iterable[str] = ("deps",),
          use_baseline: bool = True, today: _dt.date | None = None) -> dict:
    root = _root(project_root)
    include = set(include) or {"deps"}
    unknown = include - {"deps", "cycles", "metrics"}
    if unknown:
        raise ServiceError(f"unknown include values: {', '.join(sorted(unknown))}")
    cfg = _load(root)
    selected = _scope_files(root, scope, base, files)
    config_changed = selected is not None and _config.CONFIG_NAME in selected
    notes: list[str] = []
    if scope == "staged" and selected:
        try:
            partial = sorted(set(selected) & set(gitchanges.unstaged(root)))
        except gitchanges.GitError as e:
            raise ServiceError(f"git: {e}") from e
        if partial:
            notes.append("these staged files also have unstaged edits; the work-tree version was checked: "
                         + ", ".join(partial))
    if selected is not None and not selected:
        return {"scope": scope, "files_checked": 0, "blocking": [], "warnings": [],
                "baseline_hits": 0, "self_review": [], "metrics": None, "notes": notes}

    needs_full = config_changed or bool(include & {"cycles", "metrics"})
    graph, extra = build_graph(root, cfg, None if needs_full else selected)
    only = None if config_changed or selected is None else selected
    found = rules.evaluate(cfg, graph, only_files=only, cycles="cycles" in include,
                           today=today, extra=extra)
    metrics_out = None
    if "metrics" in include:
        m = _metrics.compute(cfg, graph)
        found = rules.finalize(cfg, [*found, *_metrics.violations(cfg, graph, m)],
                               today or _dt.date.today())
        metrics_out = {"components": {n: asdict(v) for n, v in m.items()}, "summary": _metrics.summary(m)}

    try:
        known_keys = _baseline.load(root) if use_baseline else set()
    except ValueError as e:
        raise ServiceError(str(e)) from e
    new, known = _baseline.split(found, known_keys)
    touched_source = only is None or any(not f.endswith(".yml") for f in (only or []))
    return {
        "scope": scope,
        "files_checked": len(graph.files) if only is None else len(only),
        "blocking": [_violation(v) for v in new if v.severity == "blocking"],
        "warnings": [_violation(v) for v in new if v.severity == "warning"],
        "baseline_hits": len(known),
        "self_review": SELF_REVIEW if touched_source else [],
        "metrics": metrics_out,
        "notes": notes,
    }


def write_baseline(project_root: str | Path) -> dict:
    """Record every current violation (full check, cycles included) as accepted. Human-run only."""
    root = _root(project_root)
    cfg = _load(root)
    graph, extra = build_graph(root, cfg, None)
    found = rules.evaluate(cfg, graph, cycles=True, extra=extra)
    keys = {v.key for v in found if v.rule != "EXC-01"}
    path = _baseline.save(root, keys)
    return {"path": str(path), "entries": len(keys)}


# ---------------------------------------------------------------- arch_metrics

def metrics(project_root: str | Path, components: Iterable[str] = (), compare_to: str | None = None,
            save_as: str | None = None) -> dict:
    root = _root(project_root)
    cfg = _load(root)
    graph, _ = build_graph(root, cfg, None)
    m = _metrics.compute(cfg, graph)
    wanted = set(components)
    unknown = wanted - set(m)
    if unknown:
        raise ServiceError(f"unknown components: {', '.join(sorted(unknown))}")
    out: dict = {"components": {n: asdict(v) for n, v in m.items() if not wanted or n in wanted},
                 "summary": _metrics.summary(m),
                 "warnings": [_violation(v) for v in _metrics.violations(cfg, graph, m)]}
    try:
        if compare_to:
            out["changes"] = _metrics.compare(cfg, m, _metrics.load(root, compare_to), compare_to)
        if save_as:
            out["saved"] = str(_metrics.save(root, save_as, m))
    except (OSError, ValueError, KeyError) as e:
        raise ServiceError(f"metrics history: {e}") from e
    return out


# ---------------------------------------------------------------- exceptions (arch_request_exception)

def request_exception(project_root: str | Path, rule: str, path: str, reason: str, expires: str) -> dict:
    root = _root(project_root)
    _load(root)
    try:
        return _waivers.request(root, rule, path, reason, expires)
    except _waivers.WaiverError as e:
        raise ServiceError(str(e)) from e


def pending_exceptions(project_root: str | Path) -> list[dict]:
    try:
        return _waivers.pending(_root(project_root))
    except _waivers.WaiverError as e:
        raise ServiceError(str(e)) from e


def decide_exception(project_root: str | Path, request_id: str, approve: bool, by: str) -> dict:
    """Human-only step (CLI). Never exposed over MCP."""
    root = _root(project_root)
    try:
        return (_waivers.approve(root, request_id, by) if approve else _waivers.reject(root, request_id, by))
    except _waivers.WaiverError as e:
        raise ServiceError(str(e)) from e


# ---------------------------------------------------------------- rules text (arch_rule)

def rules_document() -> str:
    for p in _RULES_DOC_CANDIDATES:
        if p.is_file():
            return p.read_text(encoding="utf-8")
    raise ServiceError("rules document not found; reinstall archcheck")


def rule(rule_id: str) -> dict:
    """Look up one rule (``DEP-07``) or a group (``DEP``) in the rules document."""
    rule_id = rule_id.strip().upper()
    rows = _rule_rows(rules_document())
    if "-" in rule_id:
        hits = [r for r in rows if r["id"] == rule_id]
    else:
        hits = [r for r in rows if r["id"].split("-")[0] == rule_id]
    if not hits:
        raise ServiceError(f"no rule {rule_id}; known groups: "
                           + ", ".join(sorted({r['id'].split('-')[0] for r in rows})))
    return {"query": rule_id, "rules": hits}


def self_review(rule_ids: Iterable[str] = SELF_REVIEW) -> dict:
    found = []
    for rid in rule_ids:
        try:
            found.extend(rule(rid)["rules"])
        except ServiceError:
            continue
    return {"questions": SELF_REVIEW_QUESTIONS, "rules": found}


SELF_REVIEW_QUESTIONS = [
    "CMP-01: Did this change put logic used by different groups of people into one module?",
    "CLS-01: Did it modify existing logic in inner layers where an extension would do?",
    "CMP-06: Did it merge similar code? Do both places always change together?",
    "DEP-07: Is every value crossing a layer boundary a simple data structure?",
    "TST-02: Can the new business logic be tested without UI, database, engine or hardware?",
]


def _rule_rows(doc: str) -> list[dict]:
    """Rows of every markdown table whose first column is a rule id, keyed by header names."""
    rows, header = [], None
    for line in doc.splitlines():
        if not line.startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if all(set(c) <= set("-: ") for c in cells):
            continue
        if header is None:
            header = cells
            continue
        if _RULE_ID.match(cells[0]):
            row = {"id": cells[0]}
            for name, value in zip(header[1:], cells[1:]):
                row[_RULE_FIELDS.get(name, name)] = value
            rows.append(row)
    return rows


_RULE_ID = _re.compile(r"[A-Z]{3}-[0-9]{2}$")
_RULE_FIELDS = {"规则": "rule", "出处": "source", "检查": "check"}
_PKG = Path(__file__).resolve().parent.parent
# The packaged copy is kept identical to docs/architecture-rules.md by a test.
_RULES_DOC_CANDIDATES = [_PKG / "data" / "architecture-rules.md"]
