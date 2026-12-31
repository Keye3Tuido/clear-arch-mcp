"""Prepare project layouts and maintain their baseline and audit trail."""
from __future__ import annotations

import datetime as _dt
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Iterable

from . import ServiceError, autoconfig, configstore, documents, extraction, history, ports
from . import baseline as _baseline
from . import compliance as _compliance
from . import config as _config
from .checks import build_graph, inspect_layout
from .yamlsubset import loads as loads_yaml


def root_path(project_root: str | Path) -> Path:
    root = Path(project_root).expanduser()
    if not root.is_absolute():
        raise ServiceError(f"project_root must be an absolute path: {project_root}")
    root = root.resolve()
    if root.is_file():
        root = root.parent  # a file was passed: use its directory
    if not root.is_dir():
        raise ServiceError(f"project_root is not a directory: {root}")
    return root


def relative(root: Path, path: str) -> str:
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


def inputs(project_root: str | Path, root: Path, paths: Iterable[str]) -> list[str]:
    """Absolute forms of paths given relative to the directory the caller passed, which may
    be below the project top. Falls back to the project top when only that exists."""
    given = root_path(project_root)
    out = []
    for p in paths:
        if Path(p).is_absolute():
            out.append(p)
        elif (given / p).exists() or not (root / p).exists():
            out.append(str(given / p))
        else:
            out.append(str(root / p))
    return out


def source_files(root: Path) -> list[str]:
    try:
        return extraction.sources(root)
    except ports.PluginError as e:
        raise ServiceError(str(e)) from e


@contextmanager
def config_lock(root: Path, wait: float = 60.0):
    try:
        with ports.storage().config_lock(root, wait) as lock:
            yield lock
    except ports.LockTimeout as exc:
        raise ServiceError(str(exc)) from exc


def read_state(root: Path) -> dict:
    import json
    try:
        return json.loads(ports.storage().text(root / ".cleararch" / "state.json"))
    except (OSError, ValueError):
        return {}


def _save_state(root: Path, state: dict) -> None:
    import json
    ports.storage().atomic_write(root / ".cleararch" / "state.json", json.dumps(state, indent=2) + "\n")


def _head(root: Path) -> str | None:
    try:
        return ports.vcs().run(root, "rev-parse", "HEAD").strip() if ports.repository().has_commits(root) else None
    except ports.VcsError:
        return None


def record_hashes(root: Path) -> None:
    """Remember what cleararch itself last wrote, so later edits by others are visible."""
    st = read_state(root)
    st["hashes"] = {"arch.yml": _compliance.digest(root / _config.CONFIG_NAME),
                    "baseline": _compliance.digest(root / _baseline.BASELINE_PATH)}
    _save_state(root, st)


def _creation(root: Path) -> str:
    return _compliance.creation_commit(root, read_state(root)) or ""


def _write_config(root: Path, data: dict) -> None:
    path = root / _config.CONFIG_NAME
    old = ports.storage().text(path) if path.is_file() else ""
    text = autoconfig.dump(data, autoconfig.user_comments(old))
    try:
        _config.parse(loads_yaml(text), root)
    except (_config.ConfigError, ValueError) as e:
        raise ServiceError(f"generated arch.yml would be invalid, nothing written: {e}") from e
    ports.storage().atomic_write(root / _config.CONFIG_NAME, text)
    record_hashes(root)


def find_root(project_root: str | Path) -> Path:
    given = root_path(project_root)
    root = configstore.find_root(given)
    if root is None:
        try:
            root = ports.repository().repo_top(given)  # a directory inside a work tree: use its top
        except ports.VcsError:
            root = given
    return root


class NoAdapter(ServiceError):
    """No supported sources. Inspection can still report a non-blocking coverage result."""
    def __init__(self, root: Path, groups: list[dict]):
        self.root = root
        self.groups = groups
        self.question = extraction.adapter_question(groups)
        super().__init__(self.question)

    def facts(self) -> dict:
        return {"policy": None, "coverage": {"complete": False, "recognized": 0, "skipped": [],
                "unsupported": self.groups, "adapter_question": self.question, "diagnostics": [],
                "source_total": 0, "extracted_total": 0, "excluded_total": 0, "included": [], "unowned": []},
                "file_cycles": [], "component_cycles": [], "cycle_edges": [], "component_edges": [],
                "single_layer": None, "boundaries": [], "submodules": []}


def prepare(project_root: str | Path) -> tuple[Path, list[str]]:
    """Make the project ready without any human step: find its arch.yml, generate one
    (plus a baseline of existing problems) when the project has none, and keep an
    auto-maintained one in step with the source tree. Returns (root, notes)."""
    root = find_root(project_root)
    notes = ports.plugins().project_notes(root)
    path = root / _config.CONFIG_NAME
    if not path.is_file():
        if not ports.repository().is_project_root(root) and not documents.is_collection(root):
            # Do not recursively inventory an arbitrary parent (especially HOME).
            if root != Path.home() and root.parent != root:
                try:
                    paths = sorted(f.name for f in root.iterdir() if f.is_file() and not f.name.startswith("."))
                    if groups := extraction.unsupported(root, paths=paths):
                        raise NoAdapter(root, groups)
                except OSError:
                    pass
            raise ServiceError(f"{root} has no {_config.CONFIG_NAME} and is not a project root (no git "
                               "work tree top or build file); pass the project's top directory")
        files = source_files(root)
        subs = [str(root / s) for s in ports.repository().submodules(root)]
        data = autoconfig.generate(files) if files else None
        if not data or not data["components"]:
            if not files and (groups := extraction.unsupported(root)):
                raise NoAdapter(root, groups)
            hint = (" Its code is in git submodules, which are separate projects; pass one as project_root: "
                    + ", ".join(subs)) if subs else ""
            raise ServiceError(f"no source files to check under {root} (outside test, vendor and tool "
                               f"folders), so no {_config.CONFIG_NAME} was created.{hint}"
                               + (" " + " ".join(notes) if notes else "")
                               + " " + extraction.adapter_question(extraction.unsupported(root)))
        created_elsewhere = False
        with config_lock(root):
            created_elsewhere = (root / _config.CONFIG_NAME).is_file()  # another call won the race
            if not created_elsewhere:
                _write_config(root, data)
                _save_state(root, {**read_state(root), "created_at_commit": _head(root)})
                entries = rebaseline_safely(root, initial=True)
        if created_elsewhere:
            return prepare(project_root)  # lock released: use the file the other call wrote
        if subs:
            notes.append("git submodules have independent policies; for full checks pass a submodule's "
                         "path as project_root to check it: " + ", ".join(subs))
        notes.append(f"created {_config.CONFIG_NAME} with inferred layers and a baseline of {entries} existing "
                     "problems in committed files (problems in uncommitted files stay reported). Layer rules are warnings until the layout is confirmed: review the components "
                     "(arch_context) and fix or confirm them with arch_layout.")
        return root, notes
    try:
        data = configstore.load_data(root)
    except _config.ConfigError as e:
        raise ServiceError(str(e)) from e
    if data.get("auto"):
        new, changes = autoconfig.refresh(data, source_files(root))
        if changes:
            with config_lock(root):
                data = configstore.load_data(root)  # re-read under the lock
                new, changes = autoconfig.refresh(data, source_files(root))
                if changes:
                    _write_config(root, new)
            notes += [f"arch.yml: {c}" for c in changes]
    if data.get("confirmed") is False:
        notes.append("layers in arch.yml are inferred and not confirmed yet; layer rules are warnings. "
                     "Review them with arch_context and confirm or fix them with arch_layout.")
    return root, notes


def layout(project_root: str | Path, updates: Iterable[dict] = (), confirm: bool = False,
           tests: Iterable[str] = ()) -> dict:
    """Change layers or public entries of components in an auto-maintained arch.yml, mark
    directories as test code, and optionally confirm the layout (layer rules then block)."""
    root, notes = prepare(project_root)
    updates = list(updates)
    with config_lock(root):
        return _layout_locked(root, notes, updates, confirm, list(tests))


def _review_flat_layout(root: Path, data: dict, updates: list[dict]) -> list[str]:
    """Check the proposed layout before any write, including confirmation in a later call."""
    if len(data["components"]) < 2:
        return []
    cfg = _config.parse(loads_yaml(autoconfig.dump(data)), root)
    assigned = {c.layer for c in cfg.components if c.layer != autoconfig.UNCLASSIFIED}
    if not assigned:
        return []
    graph, _ = build_graph(root, cfg, None)
    connected = set()
    for dep in graph.deps:
        if cfg.is_test(dep.src) or cfg.is_test(dep.dst) or dep.dst not in graph.files:
            continue
        a, b = cfg.component_of(dep.src), cfg.component_of(dep.dst)
        if a and b and a.name != b.name and cfg.ranked(a.layer) and cfg.ranked(b.layer):
            connected.update((a.name, b.name))
    if len({c.layer for c in cfg.components if c.name in connected}) != 1:
        return []
    evidence = {u["component"]: u for u in updates}
    reviewed = []
    for name in sorted(connected):
        entry = evidence.get(name, {})
        src = entry.get("source") or ""
        reason = (entry.get("reason") or "").strip()
        if (not reason or src not in graph.files or cfg.is_test(src)
                or cfg.component_of(src) != cfg.by_name(name)):
            raise ServiceError(
                f"Single-layer evidence missing for {name}. Layer order would check no component edges. "
                "Keep the layout pending and continue development. Review layout_evidence and source roles. "
                "For a deliberate single layer, supply source (owned file) and reason for each connected "
                "component in updates. Do not invent a layer to clear findings.")
        reviewed.append(f"single-layer evidence for {name} at {src}: {reason}")
    return reviewed


def _layout_locked(root: Path, notes: list[str], updates: list[dict], confirm: bool,
                   tests: list[str]) -> dict:
    data = configstore.load_data(root)
    if not data.get("auto"):
        raise ServiceError("arch.yml is maintained by hand (auto is not true); a person edits it")
    changed = []
    # Old auto layouts filtered scripts. Restore them only on explicit ownership review.
    ignored = data.get("ignore") or []
    if "scripts/**" in ignored and any(u.get("component") == "scripts" and u.get("layer") for u in updates):
        data["ignore"] = [pattern for pattern in ignored if pattern != "scripts/**"]
        if not data["ignore"]:
            data.pop("ignore")
        data, added = autoconfig.refresh(data, source_files(root))
        if not any(c.get("name") == "scripts" and c.get("path") == "scripts" for c in data["components"]):
            raise ServiceError("no scripts component to restore")
        changed.extend(["removed legacy scripts/** filter", *added])
    comps = {c.get("name"): c for c in data.get("components") or [] if isinstance(c, dict)}
    original_layer = {n: c.get("layer") for n, c in comps.items()}
    layers = list(data.get("layers") or [])
    for u in updates:
        name = u.get("component")
        if name not in comps:
            raise ServiceError(f"unknown component {name!r}; known: {', '.join(sorted(map(str, comps)))}")
        if u.get("layer"):
            layer = u["layer"]
            if layer not in autoconfig.LAYERS and layer not in layers:
                raise ServiceError(f"layer must be one of {', '.join(autoconfig.LAYERS)} or an existing layer")
            old = comps[name].get("layer")
            comps[name]["layer"] = layer
            layers = autoconfig.insert_layer(layers, layer)
            changed.append(f"{name}: {old} -> {layer}")
        if "public" in u:
            pub = u["public"] or []
            comps[name]["public"] = pub if pub else None
            if not pub:
                comps[name].pop("public", None)
            changed.append(f"{name} public -> {pub or 'none'}")
    for t in tests:
        rel = relative(root, t) if not any(ch in t for ch in "*?[") else t
        if rel in (".", ""):
            raise ServiceError("the project root cannot be marked as test code")
        if not any(ch in rel for ch in "*?[") and not (root / rel).exists():
            raise ServiceError(f"{t} does not exist; pass a test directory or file pattern")
    if tests:
        data["components"] = list(comps.values())
        before = dict(comps)
        for p in autoconfig.mark_tests(data, [(relative(root, t) if not any(ch in t for ch in "*?[") else t)
                                              for t in tests]):
            changed.append(f"tests += {p}")
        comps = {c.get("name"): c for c in data.get("components") or [] if isinstance(c, dict)}
        swallowed = [str(n) for n in before if n not in comps and original_layer.get(n) != autoconfig.UNCLASSIFIED]
        gone = {n for n in before if n not in comps}
        changed = [c for c in changed if c.split(":")[0].split(" public")[0] not in gone]
        if swallowed:
            raise ServiceError("these components have a layer, so they are production code, not tests: "
                               + ", ".join(sorted(swallowed)) + ". Mark only the directories or files that hold tests.")
        srcs = [f for f in source_files(root) if not _config.matches_ignore(f, data.get("ignore") or [])]
        cfg_now = load(root)
        emptied = sorted({c.name for f in srcs if (c := cfg_now.component_of(f)) and c.layer != autoconfig.UNCLASSIFIED
                          and not cfg_now.is_test(f)}
                         - {c.name for f in srcs if (c := cfg_now.component_of(f)) and not _config.matches_tests(f, data["tests"])})
        if emptied:
            raise ServiceError("this would mark every file of " + ", ".join(emptied) + " as test code, although "
                               "it has a layer; mark only the files that hold tests")
        if srcs and all(_config.matches_tests(f, data["tests"]) for f in srcs):
            raise ServiceError("this would mark every source file as test code; mark only test directories or files")
    data["components"] = list(comps.values())
    used_layers = {c.get("layer") for c in comps.values()}
    data["layers"] = [l for l in layers if l in used_layers or l == autoconfig.UNCLASSIFIED]
    autoconfig.add_forbidden(data)
    if tests:
        used = _production_uses_tests(root, data)
        if used:
            raise ServiceError("production code depends on code you are marking as tests, so it is not test "
                               "code: " + "; ".join(used) + ". Mark only directories that hold tests.")
    if updates or tests:
        hidden = _hidden_by(root, data)
        if hidden:
            raise ServiceError("this layout change would hide problems in files that are not committed: "
                               + "; ".join(hidden) + ". Fix the code, or ask a person for an exception "
                               "with arch_request_exception.")
    if confirm or (data.get("confirmed") and any(u.get("layer") for u in updates)):
        changed.extend(_review_flat_layout(root, data, updates))
    if confirm:
        data["confirmed"] = True
        changed.append("layout confirmed: layer rules now block")
        notes = [n for n in notes if "not confirmed" not in n]  # written before this call confirmed
    _write_config(root, data)
    if confirm or changed:
        # While unconfirmed, layer rules only warned, so the commit hook let such problems in;
        # accept only problems in files unchanged since arch.yml was created.
        # Problems from commits after arch.yml was created are never accepted, whether they
        # were committed as warnings before confirmation or past the hook afterwards.
        rebaseline_safely(root, since=_creation(root))
        _log_layout(root, changed)
        notes.append("layout changes are logged in .cleararch/layout-log.jsonl for a person to review")
    return {"root": str(root), "changed": changed, "confirmed": bool(data.get("confirmed")),
            "notes": notes}


def _production_uses_tests(root: Path, new_data: dict) -> list[str]:
    """TST-01 findings the new layout would create (production importing newly marked tests)."""
    new_cfg = _config.parse(loads_yaml(autoconfig.dump(new_data)), root)
    graph, _ = build_graph(root, new_cfg, None)
    old_cfg = load(root)
    return sorted(f"{d.src} -> {d.dst}" for d in graph.deps
                  if new_cfg.is_test(d.dst) and not new_cfg.is_test(d.src) and not old_cfg.is_test(d.dst)
                  and new_cfg.component_of(d.src) is not None and not new_cfg.is_ignored(d.src))


def _hidden_by(root: Path, new_data: dict) -> list[str]:
    """Layer-rule findings in untrusted files that exist now but vanish under ``new_data``.

    Untrusted: uncommitted, or changed since arch.yml was created (commits can skip the hook)."""
    dirty = _untrusted(root)
    if not dirty:
        return []
    old_cfg = load(root)
    new_cfg = _config.parse(loads_yaml(autoconfig.dump(new_data)), root)

    def keys(cfg):
        found = inspect_layout(root, cfg, dirty)
        return {(v.rule, v.file, v.subject) for v in found
                if v.rule in _config.LAYER_RULES or (v.rule == "STR-04" and v.subject != "unclassified")}
    return sorted(f"{r} {f} -> {s}" for r, f, s in keys(old_cfg) - keys(new_cfg) if not new_cfg.is_test(f))


def _log_layout(root: Path, changed: list[str]) -> None:
    history.append(root / ".cleararch" / "layout-log.jsonl",
                   [{"at": _dt.datetime.now().isoformat(timespec="seconds"), "changes": changed}])


def load(root: Path) -> _config.Config:
    try:
        return configstore.load(root)
    except _config.ConfigError as e:
        raise ServiceError(str(e)) from e


def _untrusted(root: Path) -> set[str] | None:
    dirty = _uncommitted(root)
    if dirty is None:
        return None
    since = _creation(root)
    if since:
        try:
            dirty |= set(ports.worktree().changed(root, since))
        except ports.VcsError:
            dirty |= set(ports.files().list_files(root))
    return dirty


def _uncommitted(root: Path) -> set[str] | None:
    """Files that differ from HEAD (or are untracked); None outside git."""
    try:
        return set(ports.worktree().changed(root, "HEAD"))
    except ports.VcsError:
        return None


def rebaseline_safely(root: Path, initial: bool = False, since: str | None = None) -> int:
    """Baseline used by automatic steps (first setup, arch_layout).

    Accepts current problems only in files that are committed unchanged, plus problems
    the previous baseline already accepted. A problem in a file the agent is still
    editing is never accepted, so an agent cannot silence what it just introduced.
    Outside git there is no way to tell new from old: the first baseline (``initial``)
    accepts everything; later ones keep only previously accepted problems that still occur.
    A cycle counts as uncommitted when any file on it is.
    """
    cfg = load(root)
    found = inspect_layout(root, cfg)
    try:
        before = _baseline.load(root)
    except ValueError:
        before = set()
    dirty = _uncommitted(root)
    if since is not None and dirty is not None:
        if since:
            try:
                dirty |= set(ports.worktree().changed(root, since))
            except ports.VcsError:
                dirty |= set(ports.files().list_files(root))
        else:  # arch.yml was created before the first commit: every file is newer
            dirty |= set(ports.files().list_files(root))
    if initial and dirty is not None and not ports.repository().has_commits(root):
        dirty = None  # no commit yet: nothing tells old problems from new ones
    touched = _baseline.touches(dirty or set())

    def accept(v) -> bool:
        if v.key in before:
            return True
        if dirty is None:
            return initial
        return not touched(v)

    keys = {v.key for v in found if v.rule != "EXC-01" and accept(v)}
    _baseline.save(root, keys)
    record_hashes(root)
    return len(keys)


def write_baseline(project_root: str | Path) -> dict:
    root = root_path(project_root)
    with config_lock(root):
        return _write_baseline_unlocked(root)


def _write_baseline_unlocked(root: Path) -> dict:
    """Record every current violation (full check, cycles included) as accepted.

    Human-only (`cleararch baseline`); automatic steps use rebaseline_safely instead."""
    cfg = load(root)
    found = inspect_layout(root, cfg)
    keys = {v.key for v in found if v.rule != "EXC-01"}
    path = _baseline.save(root, keys)
    record_hashes(root)
    return {"path": str(path), "entries": len(keys)}
