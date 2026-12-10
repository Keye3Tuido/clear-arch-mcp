"""Use cases shared by every entry point (CLI, MCP, git hook).

Each function takes an explicit project root and returns plain dicts, so adapters only
translate arguments and format output. Nothing here writes source files or arch.yml.
"""
from __future__ import annotations

import datetime as _dt
import re as _re
import shutil
import tempfile
from dataclasses import asdict
from pathlib import Path, PurePosixPath
from typing import Iterable, Literal

from . import baseline as _baseline
from . import config as _config
from . import autoconfig, gitchanges, metrics as _metrics, plugin_host, projectfiles, rules
from . import waivers as _waivers
from .model import Graph, Violation
from .yamlsubset import loads as loads_yaml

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


def _source_files(root: Path) -> list[str]:
    try:
        plugins = list(plugin_host.discover().values())
    except plugin_host.PluginError as e:
        raise ServiceError(str(e)) from e
    return [f for f in projectfiles.list_files(root) if any(p.handles(f) for p in plugins)]


def _write_config(root: Path, data: dict) -> None:
    text = autoconfig.dump(data)
    try:
        _config.parse(loads_yaml(text), root)
    except (_config.ConfigError, ValueError) as e:
        raise ServiceError(f"generated arch.yml would be invalid, nothing written: {e}") from e
    _waivers._atomic_write(root / _config.CONFIG_NAME, text)


def prepare(project_root: str | Path) -> tuple[Path, list[str]]:
    """Make the project ready without any human step: find its arch.yml, generate one
    (plus a baseline of existing problems) when the project has none, and keep an
    auto-maintained one in step with the source tree. Returns (root, notes)."""
    given = _root(project_root)
    root = _config.find_root(given)
    if root is None:
        try:
            root = gitchanges.repo_top(given)  # a directory inside a work tree: use its top
        except gitchanges.GitError:
            root = given
    notes: list[str] = []
    path = root / _config.CONFIG_NAME
    if not path.is_file():
        if not autoconfig.is_project_root(root):
            raise ServiceError(f"{root} has no {_config.CONFIG_NAME} and is not a project root (no git "
                               "work tree top or build file); pass the project's top directory")
        files = _source_files(root)
        if not files:
            raise ServiceError(f"no source files that a cleararch language plugin understands under {root}")
        _write_config(root, autoconfig.generate(files))
        entries = write_baseline(root)["entries"]
        notes.append(f"created {_config.CONFIG_NAME} with inferred layers and a baseline of {entries} existing "
                     "problems. Layer rules are warnings until the layout is confirmed: review the components "
                     "(arch_context) and fix or confirm them with arch_layout.")
        return root, notes
    try:
        data = _config.load_data(root)
    except _config.ConfigError as e:
        raise ServiceError(str(e)) from e
    if data.get("auto"):
        new, changes = autoconfig.refresh(data, _source_files(root))
        if changes:
            _write_config(root, new)
            notes += [f"arch.yml: {c}" for c in changes]
    if data.get("confirmed") is False:
        notes.append("layers in arch.yml are inferred and not confirmed yet; layer rules are warnings. "
                     "Review them with arch_context and confirm or fix them with arch_layout.")
    return root, notes


def layout(project_root: str | Path, updates: Iterable[dict] = (), confirm: bool = False) -> dict:
    """Change layers or public entries of components in an auto-maintained arch.yml, and
    optionally mark the layout as confirmed (layer rules then block)."""
    root, notes = prepare(project_root)
    data = _config.load_data(root)
    if not data.get("auto"):
        raise ServiceError("arch.yml is maintained by hand (auto is not true); a person edits it")
    comps = {c.get("name"): c for c in data.get("components") or [] if isinstance(c, dict)}
    layers = list(data.get("layers") or [])
    changed = []
    for u in updates:
        name = u.get("component")
        if name not in comps:
            raise ServiceError(f"unknown component {name!r}; known: {', '.join(sorted(map(str, comps)))}")
        if u.get("layer"):
            layer = u["layer"]
            if layer not in autoconfig.LAYERS:
                raise ServiceError(f"layer must be one of {', '.join(autoconfig.LAYERS)}")
            comps[name]["layer"] = layer
            if layer not in layers:
                layers.append(layer)
                layers.sort(key=autoconfig.LAYERS.index)
            changed.append(f"{name} -> {layer}")
        if "public" in u:
            pub = u["public"] or []
            comps[name]["public"] = pub if pub else None
            if not pub:
                comps[name].pop("public", None)
            changed.append(f"{name} public -> {pub or 'none'}")
    used = {c.get("layer") for c in comps.values()}
    data["layers"] = [l for l in layers if l in used or l == autoconfig.UNCLASSIFIED]
    data["forbidden"] = {k: v for k, v in (data.get("forbidden") or {}).items() if k in data["layers"]}
    for inner in ("entities", "usecases"):
        if inner in data["layers"] and inner not in data["forbidden"]:
            data["forbidden"][inner] = list(autoconfig.DEFAULT_FORBIDDEN)
    if not data["forbidden"]:
        data.pop("forbidden")
    if confirm:
        data["confirmed"] = True
        changed.append("layout confirmed: layer rules now block")
    _write_config(root, data)
    if confirm or changed:
        write_baseline(root)  # problems that already exist under the new layout are not new
    return {"root": str(root), "changed": changed, "confirmed": bool(data.get("confirmed")),
            "notes": notes}


def _load(root: Path) -> _config.Config:
    try:
        return _config.load(root)
    except _config.ConfigError as e:
        raise ServiceError(str(e)) from e


def _violation(v: Violation) -> dict:
    return {"rule": v.rule, "file": v.file, "line": v.line, "subject": v.subject,
            "message": v.message, "fix": v.fix, "severity": v.severity, "component": v.component}


# ---------------------------------------------------------------- arch_context

def context(project_root: str | Path, paths: Iterable[str] = ()) -> dict:
    root, notes = prepare(project_root)
    cfg = _load(root)
    paths = [_rel(root, p) for p in paths]
    if not paths:
        return {"root": str(root), "notes": notes, "confirmed": cfg.confirmed, "layers": cfg.layers,
                "components": [{"name": c.name, "layer": c.layer, "path": c.path,
                                "public": list(c.public)} for c in cfg.components],
                "hint": "Only outer layers may depend on inner ones. Layers, innermost first: "
                        + " -> ".join(cfg.layers)}
    out = []
    for p in paths:
        c = cfg.component_of(p)
        if c is None:
            out.append({"path": p, "unregistered": True,
                        "ignored": cfg.is_ignored(p),
                        "hint": ("This path is ignored by arch.yml; no rules apply to it." if cfg.is_ignored(p) else
                                 "Not inside any component. Ask a person to register it in arch.yml (STR-04), "
                                 "or use a registered component.")})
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
    return {"root": str(root), "notes": notes, "confirmed": cfg.confirmed, "paths": out}


# ---------------------------------------------------------------- arch_can_depend

def can_depend(project_root: str | Path, src: str, targets: Iterable[str]) -> dict:
    """Judge each target as it would be written in ``src``: a project path, an import or
    include specifier (resolved by the language plugin, including aliases and include
    directories), or a library name. Problems with one target never fail the whole call."""
    root, notes = prepare(project_root)
    cfg = _load(root)
    src = _rel(root, src)
    if cfg.component_of(src) is None:
        raise ServiceError(f"{src} is not inside any component; ask a person to register it in arch.yml (STR-04)")
    targets = list(targets)
    resolved: dict[str, dict] = {}
    try:
        plugins = plugin_host.select(plugin_host.discover(), root, cfg.languages, [src])
        owner = next((p for p in plugins if p.handles(src)), None)
        if owner:
            resolved = plugin_host.resolve(owner, root, src, targets)
    except plugin_host.PluginError as e:
        raise ServiceError(str(e)) from e
    today = _dt.date.today()
    results = []
    for t in targets:
        try:
            results.append(_judge(root, cfg, src, t, resolved.get(t), today))
        except ServiceError as e:
            results.append({"target": t, "allowed": False, "rule": None, "reason": str(e),
                            "fix": "Pass a path inside the project, an import specifier or a library name."})
    return {"from": src, "results": results, "notes": notes}


def _judge(root: Path, cfg: _config.Config, src: str, t: str, res: dict | None, today: _dt.date) -> dict:
    def verdict(v, extra: dict | None = None) -> dict:
        if v and cfg.severity.get(v[0]) != "off" and not cfg.exception_for(v[0], src, today):
            return {"target": t, "allowed": False, "rule": v[0], "reason": v[1], "fix": v[2], **(extra or {})}
        return {"target": t, "allowed": True, **(extra or {})}

    if res and res.get("file"):
        return verdict(rules.dependency_violation(cfg, src, res["file"]), {"resolved": res["file"]})
    spec = t.strip().strip("<>\"'").replace("\\", "/")
    if Path(spec).is_absolute() and Path(spec).exists():
        spec = _rel(root, spec)  # file-system path (CLI); raises when outside the project
    path_like = spec.startswith((".", "/")) or ("/" in spec and (root / spec).exists()) or \
        ("/" in spec and cfg.component_of(spec) is not None) or \
        ("/" in spec and not spec.startswith("@") and (root / spec.split("/")[0]).is_dir())
    if not path_like:
        names = (res or {}).get("external") or [spec]
        for name in names:
            v = rules.external_violation(cfg, src, name)
            if v:
                return verdict(v)
        return {"target": t, "allowed": True}
    # A project path that does not resolve (yet): judge by where it would live.
    cand = _normpath(str(PurePosixPath(src).parent / spec) if spec.startswith(".") else spec.lstrip("/"))
    if cfg.component_of(cand) is None:
        return {"target": t, "allowed": False, "rule": "STR-04", "resolved": cand,
                "reason": f"{cand} is not inside any registered component",
                "fix": "Depend on a registered component, or ask a person to register the directory in arch.yml."}
    return verdict(rules.dependency_violation(cfg, src, cand), {"resolved": cand, "exists": (root / cand).exists()})


def _normpath(p: str) -> str:
    parts: list[str] = []
    for part in PurePosixPath(p).parts:
        if part == "..":
            if not parts:
                raise ServiceError(f"path must stay inside project_root: {p}")
            parts.pop()
        elif part != ".":
            parts.append(part)
    return "/".join(parts)


# ---------------------------------------------------------------- arch_check

def _plugin_config(cfg: _config.Config) -> dict:
    """What plugin checks may know about the project: layers and component placement."""
    return {"layers": cfg.layers,
            "components": [{"name": c.name, "layer": c.layer, "path": c.path} for c in cfg.components],
            "forbidden": cfg.forbidden}


def build_graph(root: Path, cfg: _config.Config, files: list[str] | None) -> tuple[Graph, list[Violation]]:
    """Run plugins over ``files`` (None: the whole project). Each file goes to one plugin."""
    listed = projectfiles.list_files(root) if files is None else [f for f in files if (root / f).is_file()]
    listed = [f for f in listed if not cfg.is_ignored(f)]
    graph, extra = Graph(), []
    try:
        plugins = plugin_host.select(plugin_host.discover(), root, cfg.languages, listed)
        parts = plugin_host.partition(plugins, listed)
        pcfg = _plugin_config(cfg)
        for p in plugins:
            graph.merge(plugin_host.extract(p, root, parts[p.name]))
            extra.extend(plugin_host.checks(p, root, parts[p.name], pcfg))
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


DEFAULT_INCLUDE = ("deps", "cycles")


def check(project_root: str | Path, scope: Scope = "changed", base: str = "HEAD",
          files: Iterable[str] = (), include: Iterable[str] = DEFAULT_INCLUDE,
          use_baseline: bool = True, today: _dt.date | None = None) -> dict:
    root, prep_notes = prepare(project_root)
    include = set(include) or set(DEFAULT_INCLUDE)
    unknown = include - {"deps", "cycles", "metrics"}
    if unknown:
        raise ServiceError(f"unknown include values: {', '.join(sorted(unknown))}")
    _load(root)
    selected = _scope_files(root, scope, base, files)
    if selected is not None and not selected:
        return {"scope": scope, "files_checked": 0, "blocking": [], "warnings": [],
                "baseline_hits": 0, "self_review": [], "metrics": None, "notes": prep_notes}
    if scope != "staged":
        return _check_tree(root, root, scope, selected, include, use_baseline, today, prep_notes)
    # Check exactly what would be committed: the index, not the work tree.
    tmp = Path(tempfile.mkdtemp(prefix="cleararch-index-"))
    try:
        try:
            snap = gitchanges.snapshot_index(root, tmp)
        except gitchanges.GitError as e:
            raise ServiceError(f"git: {e}") from e
        for keep in (_config.CONFIG_NAME, str(_baseline.BASELINE_PATH)):
            if (root / keep).is_file() and not (snap / keep).is_file():
                (snap / keep).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(root / keep, snap / keep)
        return _check_tree(root, snap, scope, selected, include, use_baseline, today,
                           [*prep_notes, "checked the staged (index) version of each file"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _check_tree(root: Path, tree: Path, scope: str, selected: list[str] | None, include: set[str],
                use_baseline: bool, today: _dt.date | None, notes: list[str]) -> dict:
    """Run the check on ``tree`` (the project, or a snapshot of its index)."""
    cfg = _load(tree)
    config_changed = selected is not None and _config.CONFIG_NAME in selected

    needs_full = config_changed or bool(include & {"cycles", "metrics"})
    graph, extra = build_graph(tree, cfg, None if needs_full else selected)
    only = None if config_changed or selected is None else selected
    if only is not None:
        extra = [v for v in extra if v.file in set(only)]
    plugin_notes = [n for n in graph.notes if only is None or n["file"] in only]
    notes = notes + [f"{n['file']}:{n['line']}: {n['message']}" for n in plugin_notes[:20]]
    if len(plugin_notes) > 20:
        notes.append(f"... and {len(plugin_notes) - 20} more plugin notes")
    found = rules.evaluate(cfg, graph, only_files=only, cycles="cycles" in include,
                           today=today, extra=extra)
    metrics_out = None
    if "metrics" in include:
        m = _metrics.compute(cfg, graph)
        found = rules.finalize(cfg, [*found, *_metrics.violations(cfg, graph, m)],
                               today or _dt.date.today())
        metrics_out = {"components": {n: asdict(v) for n, v in m.items()}, "summary": _metrics.summary(m)}

    try:
        known_keys = _baseline.load(tree) if use_baseline else set()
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
    """Record every current violation (full check, cycles included) as accepted.

    Run automatically when cleararch creates arch.yml or the layout changes, so only
    problems introduced afterwards are reported as new."""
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
    root, notes = prepare(project_root)
    cfg = _load(root)
    graph, _ = build_graph(root, cfg, None)
    m = _metrics.compute(cfg, graph)
    wanted = set(components)
    unknown = wanted - set(m)
    if unknown:
        raise ServiceError(f"unknown components: {', '.join(sorted(unknown))}")
    out: dict = {"components": {n: asdict(v) for n, v in m.items() if not wanted or n in wanted},
                 "summary": _metrics.summary(m),
                 "warnings": [_violation(v) for v in _metrics.violations(cfg, graph, m)], "notes": notes}
    try:
        if compare_to:
            saved = sorted(p.stem for p in (root / _metrics.HISTORY_DIR).glob("*.json"))
            if compare_to not in saved:
                raise ServiceError(f"no saved metrics for version {compare_to!r}; saved versions: "
                                   f"{', '.join(saved) or 'none'}. A person saves one with: cleararch metrics --save <version>")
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
        known = {r["id"] for r in _rule_rows(rules_document())} | set(_config.DEFAULT_SEVERITY)
        return _waivers.request(root, rule, path, reason, expires, known_rules=known)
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
    raise ServiceError("rules document not found; reinstall cleararch")


def rule(rule_id: str) -> dict:
    """Look up one rule (``DEP-07``) or a group (``DEP``) in the rules document."""
    rule_id = rule_id.strip().upper()
    rows = _rule_rows(rules_document())
    if "-" in rule_id:
        hits = [r for r in rows if r["id"] == rule_id]
    else:
        hits = [r for r in rows if r["id"].split("-")[0] == rule_id]
    examples = _rule_examples()
    hits = [{**r, **({"example": examples[r["id"]]["bad"], "how_to_fix": examples[r["id"]]["fix"]}
                     if r["id"] in examples else {})} for r in hits]
    if not hits:
        raise ServiceError(f"no rule {rule_id}; known groups: "
                           + ", ".join(sorted({r['id'].split('-')[0] for r in rows})))
    return {"query": rule_id, "rules": hits}


def _rule_examples() -> dict:
    import json
    p = _PKG / "data" / "rule-examples.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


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
