"""Preflight proposed dependencies with the same policy as a source check."""
from __future__ import annotations

import datetime as _dt
from pathlib import Path, PurePosixPath
from typing import Iterable

from cleararch.domain import rules

from . import ServiceError, extraction, ports
from . import config as _config
from .project import NoAdapter, inputs, load, prepare, relative, root_path


def can_depend(project_root: str | Path, src: str, targets: Iterable[str]) -> dict:
    """Judge each target as it would be written in ``src``: a project path, an import or
    include specifier (resolved by the language plugin, including aliases and include
    directories), or a library name. Problems with one target never fail the whole call."""
    try:
        root, notes = prepare(project_root)
    except NoAdapter as gap:
        root, notes = gap.root, []
    src = relative(root, inputs(project_root, root, [src])[0])
    host: ports.PluginCatalog = ports.plugins()
    if host.source_language(root, src) and not any(p.handles(src) for p in host.discover(root=root).values()):
        groups = extraction.unsupported(root, paths=[src])
        return {"from": src, "notes": [*notes, extraction.adapter_question(groups)], "results": [
            {"target": t, "allowed": None, "reason": "not checked: no language adapter",
             "fix": "Continue without waiting for an adapter."} for t in targets]}
    cfg = load(root)
    # TST-01 only forbids production code depending on tests: test code may depend on
    # anything inside the project, but targets are still resolved and validated.
    test_src = cfg.is_test(src)
    if cfg.component_of(src) is None and not test_src:
        how = ("create the file, then set the layer of the component cleararch registers for its directory "
               "with arch_layout (or mark it as test code)") if cfg.auto else "ask a person to register it in arch.yml"
        return {"from": src, "notes": notes, "results": [
            {"target": t, "allowed": False, "rule": "STR-04",
             "reason": f"{src} is not inside any component yet, so its dependencies cannot be judged",
             "fix": how[0].upper() + how[1:] + "."} for t in targets]}
    given = root_path(project_root)
    raw = list(targets)
    targets = [str(given / t) if (not Path(t).is_absolute() and given != root and "/" in t
                                  and (given / t).exists() and not (root / t).exists()) else t for t in raw]
    try:
        resolved, resolution_notes = extraction.resolve(root, cfg, src, targets)
        notes = [*notes, *resolution_notes]
    except ports.PluginError as e:
        raise ServiceError(str(e)) from e
    today = _dt.date.today()
    results = []
    for t, shown in zip(targets, raw):
        try:
            target = resolved.get(t)
            res = _judge(root, cfg, src, t, target, today)
            if test_src and not (target and (target.candidates or target.unverified)):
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


def resolved_dependency(root, cfg, src, target):
    """Check an exact project path under an existing snapshot, without re-entering preparation."""
    result = _judge(root, cfg, src, target, ports.Resolution(file=target), _dt.date.today())
    if result.get("allowed") and not cfg.is_test(src):
        result = _unclassified(cfg, src, result)
    return result


def _unclassified(cfg: _config.Config, src: str, res: dict) -> dict:
    """A component without a layer is not checked by layer rules, so it is not a way around them."""
    dst = res.get("resolved")
    for f, what in ((src, "the importing file"), (dst, "the target")):
        if not f:
            continue
        c = cfg.component_of(f)
        if not cfg.is_test(f) and (cfg.is_ignored(f) or c is None):
            reason = "excluded by arch.yml" if cfg.is_ignored(f) else "outside the registered components"
            return {**res, "allowed": False, "rule": None,
                    "reason": f"{what} {f} is {reason}; the dependency cannot be verified",
                    "fix": "Check the owning project and review the boundary before importing."}
        if c is not None and c.layer == _config.UNCLASSIFIED and not cfg.is_test(f):
            msg = f"{what} {f} is in component {c.name}, which has no layer"
            fix = f"Set the layer of {c.name} with arch_layout (or mark it as test code) first."
            if cfg.confirmed:
                return {**res, "allowed": False, "rule": "STR-04", "reason": msg, "fix": fix}
            return {**res, "reason": msg + "; layer rules do not check it yet", "fix": fix}
    return res


def _judge(root: Path, cfg: _config.Config, src: str, t: str, res: ports.Resolution | None, today: _dt.date) -> dict:
    def verdict(v, extra: dict | None = None) -> dict:
        if v and cfg.severity.get(v[0]) != "off" and not cfg.exception_for(v[0], src, today):
            return {"target": t, "allowed": False, "rule": v[0], "reason": v[1], "fix": v[2], **(extra or {})}
        return {"target": t, "allowed": True, **(extra or {})}

    if res and res.unverified:
        return {"target": t, "allowed": None, "reason": res.unverified,
                "fix": "Check the destination, heading and project path before depending on it."}
    if res and res.candidates:
        return {"target": t, "allowed": False, "rule": None,
                "reason": "ambiguous target: " + ", ".join(res.candidates),
                "fix": "Specify the exact project path or configure the search path."}
    if res and res.file:
        if res.inferred and cfg.is_test(res.file) and not cfg.is_test(src):
            return {"target": t, "allowed": None, "reason": (
                f"unverified test header candidate {res.file}; check include paths in compile_commands.json")}
        result = verdict(rules.dependency_violation(cfg, src, res.file), {"resolved": res.file})
        if res.inferred:
            result["reason"] = f"Inferred path {res.file}. " + result.get("reason", "Verify against build settings.")
        return result
    spec = t.strip().strip("<>\"'").replace("\\", "/")
    if Path(spec).is_absolute() and Path(spec).exists():
        spec = relative(root, spec)  # file-system path (CLI); raises when outside the project
    path_like = spec.startswith((".", "/")) or ("/" in spec and (root / spec).exists()) or \
        ("/" in spec and cfg.component_of(spec) is not None) or \
        ("/" in spec and not spec.startswith("@") and (root / spec.split("/")[0]).is_dir())
    if not path_like:
        names = res.libraries if res and res.libraries else (spec,)
        for name in names:
            v = rules.external_violation(cfg, src, name)
            if v:
                return verdict(v)
        return {"target": t, "allowed": True}
    # A project path that does not resolve (yet): judge by where it would live.
    cand = _normpath(str(PurePosixPath(src).parent / spec) if spec.startswith(".") else spec.lstrip("/"))
    if cfg.component_of(cand) is None and not cfg.is_test(cand):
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
