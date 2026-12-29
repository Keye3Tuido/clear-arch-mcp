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
from cleararch.domain import config as _config
from . import configstore, history, ports
from cleararch.domain import autoconfig, metrics as _metrics, rules
from . import assess as _assess
from . import compliance as _compliance
from . import waivers as _waivers
from cleararch.domain.model import Graph, Violation
from cleararch.domain.yamlsubset import loads as loads_yaml

Scope = Literal["changed", "staged", "files", "full"]
SELF_REVIEW = ["CMP-01", "CLS-01", "CMP-06", "DEP-07", "TST-02"]


class ServiceError(ValueError):
    pass


def _root(project_root: str | Path) -> Path:
    root = Path(project_root).expanduser()
    if not root.is_absolute():
        raise ServiceError(f"project_root must be an absolute path: {project_root}")
    root = root.resolve()
    if root.is_file():
        root = root.parent  # a file was passed: use its directory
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


def _inputs(project_root: str | Path, root: Path, paths: Iterable[str]) -> list[str]:
    """Absolute forms of paths given relative to the directory the caller passed, which may
    be below the project top. Falls back to the project top when only that exists."""
    given = _root(project_root)
    out = []
    for p in paths:
        if Path(p).is_absolute():
            out.append(p)
        elif (given / p).exists() or not (root / p).exists():
            out.append(str(given / p))
        else:
            out.append(str(root / p))
    return out


def _source_files(root: Path) -> list[str]:
    try:
        plugins = list(ports.plugins().discover().values())
    except ports.PluginError as e:
        raise ServiceError(str(e)) from e
    return [f for f in ports.files().list_files(root) if any(p.handles(f) for p in plugins)]


class _ConfigLock:
    """Serialises read-modify-write of arch.yml and the baseline across processes.

    The lock file holds the owner's pid and a random token. It is broken only when that
    pid no longer runs, and released only by the owner whose token is still in it, so a
    slow holder can never lose the lock to a waiter or delete someone else's lock.
    """

    def __init__(self, root: Path, wait: float = 60.0):
        self.path = root / ".cleararch" / "arch.lock"
        self.wait = wait

    @staticmethod
    def _alive(pid: int) -> bool:
        import os
        if os.name == "nt":  # os.kill would terminate the process on Windows
            import ctypes
            k32 = ctypes.windll.kernel32
            handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return k32.GetLastError() == 5  # access denied: it exists
            code = ctypes.c_ulong()
            ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
            k32.CloseHandle(handle)
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        return True

    def __enter__(self):
        import os
        import time
        import uuid
        self.path.parent.mkdir(parents=True, exist_ok=True)
        gi = self.path.parent / ".gitignore"
        lines = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
        if "arch.lock" not in lines:  # a lock left by a crash must never be committed
            gi.write_text("\n".join([*lines, "arch.lock"]) + "\n", encoding="utf-8")
        import socket
        self.token = f"{os.getpid()} {socket.gethostname()} {uuid.uuid4().hex}"
        deadline = time.time() + self.wait
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w") as f:
                    f.write(self.token)
                return self
            except FileExistsError:
                try:
                    owner = self.path.read_text().split()
                    same_host = len(owner) >= 2 and owner[1] == socket.gethostname()
                    gone = (same_host and owner[0].isdigit() and not self._alive(int(owner[0]))) or \
                        (not same_host and time.time() - self.path.stat().st_mtime > 3600)
                    if gone:  # owner process ended, or a lock from another host is an hour old
                        self.path.unlink()
                        continue
                except (OSError, ValueError):
                    pass
                if time.time() > deadline:
                    raise ServiceError("another cleararch call is updating arch.yml; try again") from None
                time.sleep(0.05)

    def __exit__(self, *exc):
        try:
            if self.path.read_text() == self.token:
                self.path.unlink()
        except OSError:
            pass


def _state(root: Path) -> dict:
    import json
    try:
        return json.loads((root / ".cleararch" / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(root: Path, state: dict) -> None:
    import json
    _waivers._atomic_write(root / ".cleararch" / "state.json", json.dumps(state, indent=2) + "\n")


def _head(root: Path) -> str | None:
    try:
        return ports.vcs().run(root, "rev-parse", "HEAD").strip() if ports.vcs().has_commits(root) else None
    except ports.VcsError:
        return None


def _record_hashes(root: Path) -> None:
    """Remember what cleararch itself last wrote, so later edits by others are visible."""
    st = _state(root)
    st["hashes"] = {"arch.yml": _compliance.digest(root / _config.CONFIG_NAME),
                    "baseline": _compliance.digest(root / _baseline.BASELINE_PATH)}
    _save_state(root, st)


def _creation(root: Path) -> str:
    return _compliance.creation_commit(root, _state(root)) or ""


def _write_config(root: Path, data: dict) -> None:
    path = root / _config.CONFIG_NAME
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    text = autoconfig.dump(data, autoconfig.user_comments(old))
    try:
        _config.parse(loads_yaml(text), root)
    except (_config.ConfigError, ValueError) as e:
        raise ServiceError(f"generated arch.yml would be invalid, nothing written: {e}") from e
    _waivers._atomic_write(root / _config.CONFIG_NAME, text)
    _record_hashes(root)


def prepare(project_root: str | Path) -> tuple[Path, list[str]]:
    """Make the project ready without any human step: find its arch.yml, generate one
    (plus a baseline of existing problems) when the project has none, and keep an
    auto-maintained one in step with the source tree. Returns (root, notes)."""
    given = _root(project_root)
    root = configstore.find_root(given)
    if root is None:
        try:
            root = ports.vcs().repo_top(given)  # a directory inside a work tree: use its top
        except ports.VcsError:
            root = given
    notes: list[str] = []
    path = root / _config.CONFIG_NAME
    if not path.is_file():
        if not ports.vcs().is_project_root(root):
            raise ServiceError(f"{root} has no {_config.CONFIG_NAME} and is not a project root (no git "
                               "work tree top or build file); pass the project's top directory")
        files = _source_files(root)
        subs = [str(root / s) for s in ports.vcs().submodules(root)]
        data = autoconfig.generate(files) if files else None
        if not data or not data["components"]:
            hint = (" Its code is in git submodules, which are separate projects; pass one as project_root: "
                    + ", ".join(subs)) if subs else ""
            raise ServiceError(f"no source files to check under {root} (outside test, vendor, tool and docs "
                               f"folders), so no {_config.CONFIG_NAME} was created.{hint}")
        created_elsewhere = False
        with _ConfigLock(root):
            created_elsewhere = (root / _config.CONFIG_NAME).is_file()  # another call won the race
            if not created_elsewhere:
                _write_config(root, data)
                _save_state(root, {**_state(root), "created_at_commit": _head(root)})
                entries = rebaseline_safely(root, initial=True)
        if created_elsewhere:
            return prepare(project_root)  # lock released: use the file the other call wrote
        if subs:
            notes.append("git submodules are separate projects and are not checked here; pass a submodule's "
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
        new, changes = autoconfig.refresh(data, _source_files(root))
        if changes:
            with _ConfigLock(root):
                data = configstore.load_data(root)  # re-read under the lock
                new, changes = autoconfig.refresh(data, _source_files(root))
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
    with _ConfigLock(root):
        return _layout_locked(root, notes, updates, confirm, list(tests))


def _layout_locked(root: Path, notes: list[str], updates: list[dict], confirm: bool,
                   tests: list[str] = ()) -> dict:
    data = configstore.load_data(root)
    if not data.get("auto"):
        raise ServiceError("arch.yml is maintained by hand (auto is not true); a person edits it")
    comps = {c.get("name"): c for c in data.get("components") or [] if isinstance(c, dict)}
    original_layer = {n: c.get("layer") for n, c in comps.items()}
    layers = list(data.get("layers") or [])
    changed = []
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
        rel = _rel(root, t) if not any(ch in t for ch in "*?[") else t
        if rel in (".", ""):
            raise ServiceError("the project root cannot be marked as test code")
        if not any(ch in rel for ch in "*?[") and not (root / rel).exists():
            raise ServiceError(f"{t} does not exist; pass a test directory or file pattern")
    if tests:
        data["components"] = list(comps.values())
        before = dict(comps)
        for p in autoconfig.mark_tests(data, [(_rel(root, t) if not any(ch in t for ch in "*?[") else t)
                                              for t in tests]):
            changed.append(f"tests += {p}")
        comps = {c.get("name"): c for c in data.get("components") or [] if isinstance(c, dict)}
        swallowed = [n for n in before if n not in comps and original_layer.get(n) != autoconfig.UNCLASSIFIED]
        gone = {n for n in before if n not in comps}
        changed = [c for c in changed if c.split(":")[0].split(" public")[0] not in gone]
        if swallowed:
            raise ServiceError("these components have a layer, so they are production code, not tests: "
                               + ", ".join(sorted(swallowed)) + ". Mark only the directories or files that hold tests.")
        srcs = [f for f in _source_files(root) if not _config.matches_ignore(f, data.get("ignore") or [])]
        cfg_now = _load(root)
        emptied = sorted({c.name for f in srcs if (c := cfg_now.component_of(f)) and c.layer != autoconfig.UNCLASSIFIED
                          and not cfg_now.is_test(f)}
                         - {c.name for f in srcs if (c := cfg_now.component_of(f)) and not _config.matches_tests(f, data["tests"])})
        if emptied:
            raise ServiceError("this would mark every file of " + ", ".join(emptied) + " as test code, although "
                               "it has a layer; mark only the files that hold tests")
        if srcs and all(_config.matches_tests(f, data["tests"]) for f in srcs):
            raise ServiceError("this would mark every source file as test code; mark only test directories or files")
    data["components"] = list(comps.values())
    used = {c.get("layer") for c in comps.values()}
    data["layers"] = [l for l in layers if l in used or l == autoconfig.UNCLASSIFIED]
    autoconfig.add_forbidden(data)
    if tests:
        used = _production_uses_tests(root, data)
        if used:
            raise ServiceError("production code depends on code you are marking as tests, so it is not test "
                               "code: " + "; ".join(used[:5]) + ". Mark only directories that hold tests.")
    if updates or tests:
        hidden = _hidden_by(root, data)
        if hidden:
            raise ServiceError("this layout change would hide problems in files that are not committed: "
                               + "; ".join(hidden[:5]) + ". Fix the code, or ask a person for an exception "
                               "with arch_request_exception.")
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
    old_cfg = _load(root)
    return sorted(f"{d.src} -> {d.dst}" for d in graph.deps
                  if new_cfg.is_test(d.dst) and not new_cfg.is_test(d.src) and not old_cfg.is_test(d.dst)
                  and new_cfg.component_of(d.src) is not None and not new_cfg.is_ignored(d.src))


def _hidden_by(root: Path, new_data: dict) -> list[str]:
    """Layer-rule findings in untrusted files that exist now but vanish under ``new_data``.

    Untrusted: uncommitted, or changed since arch.yml was created (commits can skip the hook)."""
    dirty = _untrusted(root)
    if not dirty:
        return []
    old_cfg = _load(root)
    new_cfg = _config.parse(loads_yaml(autoconfig.dump(new_data)), root)

    def keys(cfg):
        graph, extra = build_graph(root, cfg, sorted(dirty))  # plugin checks see this layout
        found = rules.evaluate(cfg, graph, only_files=dirty, extra=extra)
        return {(v.rule, v.file, v.subject) for v in found
                if v.rule in _config.LAYER_RULES or (v.rule == "STR-04" and v.subject != "unclassified")}
    return sorted(f"{r} {f} -> {s}" for r, f, s in keys(old_cfg) - keys(new_cfg) if not new_cfg.is_test(f))


def _log_layout(root: Path, changed: list[str]) -> None:
    history.append(root / ".cleararch" / "layout-log.jsonl",
                   [{"at": _dt.datetime.now().isoformat(timespec="seconds"), "changes": changed}])


def _load(root: Path) -> _config.Config:
    try:
        return configstore.load(root)
    except _config.ConfigError as e:
        raise ServiceError(str(e)) from e


def _violation(v: Violation) -> dict:
    return {"rule": v.rule, "file": v.file, "line": v.line, "subject": v.subject,
            "message": v.message, "fix": v.fix, "severity": v.severity, "component": v.component}


# ---------------------------------------------------------------- arch_context

def context(project_root: str | Path, paths: Iterable[str] = ()) -> dict:
    root, notes = prepare(project_root)
    cfg = _load(root)
    paths = [_rel(root, p) for p in _inputs(project_root, root, paths)]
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
    return {"root": str(root), "notes": notes, "confirmed": cfg.confirmed, "paths": out}


# ---------------------------------------------------------------- arch_can_depend

def can_depend(project_root: str | Path, src: str, targets: Iterable[str]) -> dict:
    """Judge each target as it would be written in ``src``: a project path, an import or
    include specifier (resolved by the language plugin, including aliases and include
    directories), or a library name. Problems with one target never fail the whole call."""
    root, notes = prepare(project_root)
    cfg = _load(root)
    src = _rel(root, _inputs(project_root, root, [src])[0])
    # TST-01 only forbids production code depending on tests: test code may depend on
    # anything inside the project, but targets are still resolved and validated.
    test_src = cfg.component_of(src) is None and cfg.is_test(src)
    if cfg.component_of(src) is None and not test_src:
        how = ("create the file, then set the layer of the component cleararch registers for its directory "
               "with arch_layout (or mark it as test code)") if cfg.auto else "ask a person to register it in arch.yml"
        return {"from": src, "notes": notes, "results": [
            {"target": t, "allowed": False, "rule": "STR-04",
             "reason": f"{src} is not inside any component yet, so its dependencies cannot be judged",
             "fix": how[0].upper() + how[1:] + "."} for t in targets]}
    given = _root(project_root)
    raw = list(targets)
    targets = [str(given / t) if (not Path(t).is_absolute() and given != root and "/" in t
                                  and (given / t).exists() and not (root / t).exists()) else t for t in raw]
    resolved: dict[str, dict] = {}
    try:
        plugins = ports.plugins().select(ports.plugins().discover(), root, cfg.languages, [src])
        owner = next((p for p in plugins if p.handles(src)), None)
        if owner:
            try:
                resolved = ports.plugins().resolve(owner, root, src, targets)
            except ports.PluginError as e:
                notes = [*notes, f"plugin {owner.name} could not resolve targets ({e}); "
                                 "they were judged as paths or library names"]
    except ports.PluginError as e:
        raise ServiceError(str(e)) from e
    today = _dt.date.today()
    results = []
    for t, shown in zip(targets, raw):
        try:
            res = _judge(root, cfg, src, t, resolved.get(t), today)
            if test_src:
                res = {k: v for k, v in res.items() if k in ("target", "resolved", "exists")}
                res.update(allowed=True, reason="test code may depend on any production component or library")
            elif res.get("allowed"):
                res = _unclassified(cfg, src, res)
            res["target"] = shown
            results.append(res)
        except ServiceError as e:
            results.append({"target": shown, "allowed": False, "rule": None, "reason": str(e),
                            "fix": "Pass a path inside the project, an import specifier or a library name."})
    return {"from": src, "results": results, "notes": notes}


def _unclassified(cfg: _config.Config, src: str, res: dict) -> dict:
    """A component without a layer is not checked by layer rules, so it is not a way around them."""
    dst = res.get("resolved")
    for f, what in ((src, "the importing file"), (dst, "the target")):
        c = cfg.component_of(f) if f else None
        if c is not None and c.layer == _config.UNCLASSIFIED and not cfg.is_test(f):
            msg = f"{what} {f} is in component {c.name}, which has no layer"
            fix = f"Set the layer of {c.name} with arch_layout (or mark it as test code) first."
            if cfg.confirmed:
                return {**res, "allowed": False, "rule": "STR-04", "reason": msg, "fix": fix}
            return {**res, "reason": msg + "; layer rules do not check it yet", "fix": fix}
    return res


def _judge(root: Path, cfg: _config.Config, src: str, t: str, res: dict | None, today: _dt.date) -> dict:
    def verdict(v, extra: dict | None = None) -> dict:
        if v and cfg.severity.get(v[0]) != "off" and not cfg.exception_for(v[0], src, today):
            return {"target": t, "allowed": False, "rule": v[0], "reason": v[1], "fix": v[2], **(extra or {})}
        return {"target": t, "allowed": True, **(extra or {})}

    if res and res.get("ambiguous"):
        return {"target": t, "allowed": False, "rule": None,
                "reason": "ambiguous target: " + ", ".join(res["ambiguous"]),
                "fix": "Specify the exact project path or configure the search path."}
    if res and res.get("file"):
        result = verdict(rules.dependency_violation(cfg, src, res["file"]), {"resolved": res["file"]})
        if res.get("inferred"):
            result["reason"] = f"Inferred path {res['file']}. " + result.get("reason", "Verify against build settings.")
        return result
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
    listed = ports.files().list_files(root) if files is None else [f for f in files if (root / f).is_file()]
    listed = [f for f in listed if not cfg.is_ignored(f)]
    graph, extra = Graph(), []
    try:
        plugins = ports.plugins().select(ports.plugins().discover(), root, cfg.languages, listed)
        parts = ports.plugins().partition(plugins, listed)
        pcfg = _plugin_config(cfg)
        for p in plugins:
            graph.merge(ports.plugins().extract(p, root, parts[p.name]))
            extra.extend(ports.plugins().checks(p, root, parts[p.name], pcfg))
    except ports.PluginError as e:
        raise ServiceError(str(e)) from e
    return graph, extra


def _scope_files(root: Path, scope: Scope, base: str, files: Iterable[str]) -> list[str] | None:
    try:
        if scope == "full":
            return None
        if scope == "staged":
            return ports.vcs().staged(root)
        if scope == "changed":
            return ports.vcs().changed(root, base)
        if scope == "files":
            out = set()
            for f in files:
                rel = _rel(root, f)
                if (root / rel).is_dir():  # a directory: every source file under it
                    prefix = "" if rel in (".", "") else rel.rstrip("/") + "/"
                    out |= {x for x in _source_files(root) if x.startswith(prefix)}
                else:
                    out.add(rel)
            return sorted(out)
    except ports.VcsError as e:
        raise ServiceError(f"git: {e}") from e
    raise ServiceError(f"unknown scope: {scope}")


DEFAULT_INCLUDE = ("deps", "cycles")


def check(project_root: str | Path, scope: Scope = "changed", base: str = "HEAD",
          files: Iterable[str] = (), include: Iterable[str] = DEFAULT_INCLUDE,
          use_baseline: bool = True, today: _dt.date | None = None,
          *, routine: bool = False, refresh_adr: bool = True) -> dict:
    root, prep_notes = prepare(project_root)
    include = set(include) or set(DEFAULT_INCLUDE)
    unknown = include - {"deps", "cycles", "metrics"}
    if unknown:
        raise ServiceError(f"unknown include values: {', '.join(sorted(unknown))}")
    _load(root)
    files = _inputs(project_root, root, files)
    if scope in ("changed", "staged") and not ports.vcs().in_work_tree(root):
        prep_notes = [*prep_notes, f"{root} is not a git work tree, so the whole project was checked"]
        scope = "full"
    selected = _scope_files(root, scope, base, files)
    if selected is not None and not selected:
        cfg0 = _load(root)
        standard = _standard(root, cfg0, None, None, today, changed=set(),
                             commits=ports.vcs().commits(root, cfg0.volatility_days),
                             routine=routine, refresh_adr=refresh_adr)
        return {"scope": scope, "files_checked": 0, "blocking": [], "warnings": [],
                "baseline_hits": 0, "self_review": [], "metrics": None,
                "notes": prep_notes + standard["analysis_notes"], "standard": standard}
    if scope != "staged":
        return _check_tree(root, root, scope, selected, include, use_baseline, today, prep_notes,
                           routine=routine, refresh_adr=refresh_adr)
    # Check exactly what would be committed: the index, not the work tree.
    tmp = Path(tempfile.mkdtemp(prefix="cleararch-index-"))
    try:
        try:
            snap = ports.vcs().snapshot_index(root, tmp)
        except ports.VcsError as e:
            raise ServiceError(f"git: {e}") from e
        for keep in (_config.CONFIG_NAME, str(_baseline.BASELINE_PATH)):
            if (root / keep).is_file() and not (snap / keep).is_file():
                (snap / keep).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(root / keep, snap / keep)
        # An auto-maintained arch.yml was refreshed in the work tree by prepare(); check the
        # staged files against that refreshed layout, and remind the user to stage it.
        try:
            auto = configstore.load_data(root).get("auto")
        except _config.ConfigError:
            auto = False
        if auto and (root / _config.CONFIG_NAME).read_bytes() != (snap / _config.CONFIG_NAME).read_bytes():
            shutil.copy2(root / _config.CONFIG_NAME, snap / _config.CONFIG_NAME)
            prep_notes = [*prep_notes, "arch.yml was updated for new source directories; stage it "
                                       "(git add arch.yml) so the commit includes the new layout"]
        return _check_tree(root, snap, scope, selected, include, use_baseline, today,
                           [*prep_notes, "checked the staged (index) version of each file"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _dirty(root):
    try:
        return ports.vcs().changed(root)
    except ports.VcsError:
        return []


def _check_tree(root: Path, tree: Path, scope: str, selected: list[str] | None, include: set[str],
                use_baseline: bool, today: _dt.date | None, notes: list[str],
                *, routine=False, refresh_adr=True) -> dict:
    """Run the check on ``tree`` (the project, or a snapshot of its index)."""
    cfg = _load(tree)
    # Hand edits to arch.yml can change any result, so they need a full check. Edits that
    # cleararch made itself (auto: true) were applied by prepare() and do not.
    config_changed = selected is not None and _config.CONFIG_NAME in selected and not cfg.auto

    needs_full = config_changed or bool(include & {"cycles", "metrics"})
    graph, extra = build_graph(tree, cfg, None if needs_full else selected)
    only = None if config_changed or selected is None else selected
    all_extra = extra
    if only is not None:
        selected_set = set(only)
        extra = [v for v in extra if v.file in selected_set]
    found = rules.evaluate(cfg, graph, only_files=only, cycles="cycles" in include,
                           today=today, extra=extra)
    commits = ports.vcs().commits(root, cfg.volatility_days)
    dirty = selected if scope in ("changed", "staged") else _dirty(root)
    metrics_out = None
    if "metrics" in include:
        m = _metrics.compute(cfg, graph)
        alerts, _ = _assess.metric_findings(cfg, graph, m, commits, dirty)
        found = rules.finalize(cfg, [*found, *alerts],
                               today or _dt.date.today())
        metrics_out = {"components": {n: asdict(v) for n, v in m.items()}, "summary": _metrics.summary(m)}

    standard = _standard(tree, cfg, graph if needs_full or only is None else None,
                         all_extra if needs_full or only is None else None, today, history=root,
                         changed=None if only is None else set(only), commits=commits, dirty=dirty,
                         routine=routine, refresh_adr=refresh_adr)
    try:
        known_keys = _baseline.load(tree) if use_baseline else set()
    except ValueError as e:
        raise ServiceError(str(e)) from e
    new, known = _baseline.split(found, known_keys)
    touched_source = only is None or any(not f.endswith(".yml") for f in (only or []))
    return {
        "scope": scope,
        "files_checked": len(graph.files) if only is None else len(set(only) & graph.files),
        "blocking": [_violation(v) for v in new if v.severity == "blocking"],
        "warnings": [_violation(v) for v in new if v.severity == "warning"],
        "baseline_hits": len(known),
        "self_review": _self_review(standard) if touched_source else [],
        "metrics": metrics_out,
        "notes": notes + standard["analysis_notes"],
        "standard": standard,
    }


def _self_review(standard: dict) -> list[str]:
    a = standard.get("assessment") or {}
    if "error" in a or "review" not in a:  # the assessment failed: fall back to the fixed list
        return list(SELF_REVIEW)
    return [r["rule"] for r in a["review"]]


def _untrusted(root: Path) -> set[str] | None:
    dirty = _uncommitted(root)
    if dirty is None:
        return None
    since = _creation(root)
    if since:
        try:
            dirty |= set(ports.vcs().changed(root, since))
        except ports.VcsError:
            dirty |= set(ports.files().list_files(root))
    return dirty


def _uncommitted(root: Path) -> set[str] | None:
    """Files that differ from HEAD (or are untracked); None outside git."""
    try:
        return set(ports.vcs().changed(root, "HEAD"))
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
    cfg = _load(root)
    graph, extra = build_graph(root, cfg, None)
    found = rules.evaluate(cfg, graph, cycles=True, extra=extra)
    try:
        before = _baseline.load(root)
    except ValueError:
        before = set()
    dirty = _uncommitted(root)
    if since is not None and dirty is not None:
        if since:
            try:
                dirty |= set(ports.vcs().changed(root, since))
            except ports.VcsError:
                dirty |= set(ports.files().list_files(root))
        else:  # arch.yml was created before the first commit: every file is newer
            dirty |= set(ports.files().list_files(root))
    if initial and dirty is not None and not ports.vcs().has_commits(root):
        dirty = None  # no commit yet: nothing tells old problems from new ones
    def accept(v) -> bool:
        if v.key in before:
            return True
        if dirty is None:
            return initial
        return not ({v.file, *v.files} & dirty)

    keys = {v.key for v in found if v.rule != "EXC-01" and accept(v)}
    _baseline.save(root, keys)
    _record_hashes(root)
    return len(keys)


def _standard(root: Path, cfg: _config.Config, graph: Graph | None, extra: list | None,
              today: _dt.date | None, history: Path | None = None, changed: set[str] | None = None,
              commits=None, dirty=(), routine=False, refresh_adr=True) -> dict:
    """Does the whole project meet every rule right now?

    Independent of maintained state: no baseline, the layout counts as confirmed, rules
    that are blocking by default stay blocking whatever arch.yml says, only ignore patterns
    cleararch itself would infer (tests, vendor, build, docs...) apply, and only exceptions
    a person approved with `cleararch exception approve` apply. Every setting in arch.yml
    that weakens this is listed, so a hand edit cannot make the answer "met"."""
    import dataclasses
    files = ports.files().list_files(root)
    plugins = list(ports.plugins().discover().values())
    sources = [f for f in files if any(p.handles(f) for p in plugins)]
    _, inferred_ignore = autoconfig.infer(sources)
    allowed_ignore = set(inferred_ignore)
    weakened = []
    for pat in cfg.ignore:
        if pat in allowed_ignore:
            continue
        hidden = [f for f in sources if _config.matches_ignore(f, [pat])
                  and not _config.matches_ignore(f, inferred_ignore)]
        if hidden:
            weakened.append(f"ignore {pat!r} hides {len(hidden)} source files")
    severity = dict(cfg.severity)
    for rule, sev in _config.DEFAULT_SEVERITY.items():
        if sev == "blocking" and cfg.severity.get(rule) != "blocking":
            weakened.append(f"rule {rule} lowered to {cfg.severity.get(rule)}")
            severity[rule] = "blocking"
    # Layer order and inner-layer forbidden libraries come from cleararch, not from arch.yml,
    # so a rewritten file (even with rewritten history) cannot loosen them.
    known = [l for l in autoconfig.LAYERS if l in cfg.layers]
    custom = [l for l in cfg.layers if l not in autoconfig.LAYERS]
    canonical = [l for l in known if l != autoconfig.UNCLASSIFIED] + custom + \
        ([autoconfig.UNCLASSIFIED] if autoconfig.UNCLASSIFIED in cfg.layers else [])
    if [l for l in cfg.layers if l in known] != known:
        weakened.append("layer order differs from cleararch's inner-to-outer order: " + " -> ".join(cfg.layers))
    forbidden = {k: list(v) for k, v in cfg.forbidden.items()}
    for inner in ("entities", "usecases"):
        if inner in cfg.layers:
            missing = [p for p in autoconfig.DEFAULT_FORBIDDEN if p not in forbidden.get(inner, [])]
            if missing:
                weakened.append(f"{len(missing)} default forbidden libraries missing from {inner}")
                forbidden[inner] = [*forbidden.get(inner, []), *missing]
    # No exceptions: whether one is legitimate cannot be proven from repository contents.
    strict = dataclasses.replace(cfg, confirmed=True, severity=severity, ignore=sorted(allowed_ignore),
                                 exceptions=[], layers=canonical, forbidden=forbidden)
    if graph is None or extra is None or strict.ignore != cfg.ignore:
        graph, extra = build_graph(root, strict, None)
    found = rules.evaluate(strict, graph, cycles=True, today=today, extra=extra)
    with_exc = dataclasses.replace(strict, exceptions=cfg.exceptions)
    still = {v.key for v in rules.evaluate(with_exc, graph, cycles=True, today=today, extra=extra)}
    waived = [v for v in found if v.severity == "blocking" and v.key not in still]
    def hides(old: dict, new: dict) -> bool:
        """Does going from ``old`` to ``new`` layout hide any layer-rule problem in the current code?"""
        def parsed(data: dict):
            try:
                c = _config.parse(data, root)
            except _config.ConfigError:
                return None
            return dataclasses.replace(c, confirmed=True, exceptions=[], ignore=sorted(allowed_ignore))

        def keys(c):
            return {(v.rule, v.file, v.subject) for v in rules.evaluate(c, graph, extra=extra, today=today)
                    if v.rule in _config.LAYER_RULES}  # old debt must not vanish by relabelling either
        a, b = parsed(old), parsed(new)
        if a is None or b is None:
            return True
        # Findings in files the new layout marks as test code are not hidden: TST-01 keeps
        # production code from depending on them.
        return any(not b.is_test(f) for _, f, _ in keys(a) - keys(b))

    rep = _compliance.report(root, cfg, found, _state(root), sources, inferred_ignore, hides, waived,
                             history or root)
    # A layer that differs from what the directory name suggests is fine when git history
    # shows the change (it was then checked by `unlogged_config_changes`). When the first
    # committed arch.yml already has it (hand-written, or history squashed), nothing proves
    # it; re-check under the name-suggested layer and fail if that reveals problems.
    first = _compliance.first_config(history or root)
    first_layers = {str(c.get("path")): c.get("layer") for c in (first or {}).get("components") or []
                    if isinstance(c, dict)}
    suspects = []
    for c in cfg.components:
        named = autoconfig.layer_of(c.path.rsplit("/", 1)[-1])
        if named and named != c.layer and c.layer != autoconfig.UNCLASSIFIED and \
                (first is None or first_layers.get(c.path) == c.layer):
            suspects.append((c, named))
    if suspects:
        relabelled = dataclasses.replace(strict, components=[
            dataclasses.replace(c, layer=dict((s.name, n) for s, n in suspects).get(c.name, c.layer))
            if c.name in {s.name for s, _ in suspects} else c for c in strict.components],
            layers=[l for l in autoconfig.LAYERS if l in set(strict.layers) | {n for _, n in suspects}] +
                   [l for l in strict.layers if l not in autoconfig.LAYERS])
        extra_found = {(v.rule, v.file, v.subject) for v in rules.evaluate(relabelled, graph, extra=extra, today=today)
                       if v.rule in _config.LAYER_RULES and v.severity == "blocking"}
        base_found = {(v.rule, v.file, v.subject) for v in found if v.rule in _config.LAYER_RULES}
        hidden = sorted(extra_found - base_found)
        if hidden:
            rep["meets_standard"] = False
            rep["problems"].append(
                f"{len(hidden)} problems appear if " + ", ".join(f"{s.name} used the layer its name suggests "
                                                                f"({n}, not {s.layer})" for s, n in suspects[:3])
                + "; no git history shows this layer was reviewed: " + "; ".join(f"{r} {f}" for r, f, _ in hidden[:5]))
    rep["layers_differ_from_names"] = [
        {"component": c.name, "layer": c.layer, "name_suggests": autoconfig.layer_of(c.path.rsplit("/", 1)[-1])}
        for c in cfg.components
        if autoconfig.layer_of(c.path.rsplit("/", 1)[-1]) not in (None, c.layer) and c.layer != autoconfig.UNCLASSIFIED]
    if weakened:
        rep["weakened_settings"] = weakened
        rep["problems"].append("arch.yml weakens the standard (not applied here): " + "; ".join(weakened[:5]))
        rep["meets_standard"] = False
    else:
        rep["weakened_settings"] = []
    # A clean worktree still has a full dependency graph. Surface incomplete analysis
    # there too, with notes for the current files first.
    plugin_notes = sorted(graph.notes, key=lambda n: n["file"] not in changed) if changed else graph.notes
    rep["analysis_notes"] = [f"{n['file']}:{n['line']}: {n['message']}" for n in plugin_notes[:20]]
    if len(plugin_notes) > 20:
        rep["analysis_notes"].append(f"... and {len(plugin_notes) - 20} more plugin notes")
    rep["summary"] = _compliance.summary(rep)
    try:
        rep["assessment"] = _assess.run(
            root, strict, graph, found, changed, sources, build_graph, debt=rep.get("debt", 0),
            exceptions=len(cfg.exceptions),
            expired=sum(1 for e in cfg.exceptions if e.expires and e.expires < (today or _dt.date.today())),
            write=refresh_adr and (history is None or history == root), decisions_root=history,
            commits=commits, dirty=dirty, routine=routine)
    except Exception as e:  # noqa: BLE001 - the assessment must never break a check
        rep["assessment"] = {"error": f"assessment failed: {e}"}
    return rep


def write_baseline(project_root: str | Path) -> dict:
    root = _root(project_root)
    with _ConfigLock(root):
        return _write_baseline_unlocked(root)


def _write_baseline_unlocked(root: Path) -> dict:
    """Record every current violation (full check, cycles included) as accepted.

    Human-only (`cleararch baseline`); automatic steps use rebaseline_safely instead."""
    cfg = _load(root)
    graph, extra = build_graph(root, cfg, None)
    found = rules.evaluate(cfg, graph, cycles=True, extra=extra)
    keys = {v.key for v in found if v.rule != "EXC-01"}
    path = _baseline.save(root, keys)
    _record_hashes(root)
    return {"path": str(path), "entries": len(keys)}


# ---------------------------------------------------------------- arch_metrics

def metrics(project_root: str | Path, components: Iterable[str] = (), compare_to: str | None = None,
            save_as: str | None = None) -> dict:
    root, notes = prepare(project_root)
    cfg = _load(root)
    graph, _ = build_graph(root, cfg, None)
    m = _metrics.compute(cfg, graph)
    alerts, _ = _assess.metric_findings(cfg, graph, m, ports.vcs().commits(root, cfg.volatility_days), _dirty(root))
    wanted = set(components)
    unknown = wanted - set(m)
    if unknown:
        raise ServiceError(f"unknown components: {', '.join(sorted(unknown))}")
    out: dict = {"components": {n: asdict(v) for n, v in m.items() if not wanted or n in wanted},
                 "summary": _metrics.summary(m),
                 "warnings": [_violation(v) for v in alerts if not wanted or v.component in wanted], "notes": notes}
    try:
        if compare_to:
            saved = sorted(p.stem for p in (root / history.HISTORY_DIR).glob("*.json"))
            if compare_to not in saved:
                raise ServiceError(f"no saved metrics for version {compare_to!r}; saved versions: "
                                   f"{history.version_summary(saved)}. A person saves one with: cleararch metrics --save <version>")
            out["changes"] = _metrics.compare(cfg, m, history.load(root, compare_to), compare_to)
        if save_as:
            out["saved"] = str(history.save(root, save_as, m))
    except (OSError, ValueError, KeyError) as e:
        raise ServiceError(f"metrics history: {e}") from e
    return out


# ---------------------------------------------------------------- exceptions (arch_request_exception)

def request_exception(project_root: str | Path, rule: str, path: str, reason: str, expires: str) -> dict:
    root, _ = prepare(project_root)
    path = _inputs(project_root, root, [path])[0]
    try:
        known = {r["id"] for r in _rule_rows(rules_document())} | set(_config.DEFAULT_SEVERITY)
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
    root = _root(project_root)
    try:
        with _ConfigLock(root):
            out = _waivers.approve(root, request_id, by) if approve else _waivers.reject(root, request_id, by)
            _record_hashes(root)
            return out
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


# ---------------------------------------------------------------- decisions (arch_record_decision)

def record_decision(project_root: str | Path, rule: str, decision: str, reason: str = "", by: str = "agent") -> dict:
    """Record the conclusion for a rule that needs judgement; it is written into the ADR."""
    out = record_decisions(project_root, [{"rule": rule, "decision": decision, "reason": reason}], by)
    return {"recorded": out["recorded"], "adr": out["adr"], "next_step": out["next_step"]}


def _review_files(project_root: str | Path, rules_wanted: set[str]) -> dict[str, list[str]]:
    """Evidence files per rule, computed now: the change first, then the whole project
    (only when some wanted rule has no evidence in the change)."""
    out: dict[str, list[str]] = {}
    for scope in ("changed", "full"):
        if scope == "full" and rules_wanted <= set(out):
            break
        try:
            a = check(project_root, scope=scope, refresh_adr=False)["standard"].get("assessment") or {}
        except ServiceError:
            continue
        # Every rule with file evidence, including ones already settled, so re-recording a
        # settled rule keeps it bound to its files.
        for rule, files in (a.get("evidence_files") or {}).items():
            out.setdefault(rule, files)
    return out


def record_decisions(project_root: str | Path, items: Iterable[dict], by: str = "agent") -> dict:
    """Record several conclusions in one call. All are validated before any is written."""
    root, _ = prepare(project_root)
    items = list(items)
    if not items:
        raise ServiceError("no decisions given")
    rows = {r["id"] for r in _rule_rows(rules_document())}
    clean = []
    for it in items:
        if not isinstance(it, dict) or not all(isinstance(it.get(k, ""), str) for k in ("rule", "decision", "reason")):
            raise ServiceError("each decision needs text fields rule, decision and (optional) reason")
        rule = it.get("rule", "").strip().upper()
        if rule not in rows:
            raise ServiceError(f"unknown rule {it.get('rule')}; see arch_rule for valid ids")
        if not it.get("decision", "").strip():
            raise ServiceError(f"decision for {rule} must not be empty")
        clean.append((rule, it["decision"], it.get("reason", "")))
    # Bind each decision to the rule's evidence as computed now, not to an earlier check.
    files = _review_files(root, {r for r, _, _ in clean})
    try:
        entries = [_assess.decision_entry(root, r, d, why, by, files.get(r, [])) for r, d, why in clean]
        with _ConfigLock(root):
            _assess.append_decisions(root, entries)
    except (ValueError, OSError) as e:
        raise ServiceError(str(e)) from e
    return {"recorded": entries[0], "recorded_all": entries, "adr": str(root / _assess.ADR_PATH),
            "next_step": "each decision stays valid until a file in its evidence changes; "
                         "the ADR is regenerated on the next arch_check"}
