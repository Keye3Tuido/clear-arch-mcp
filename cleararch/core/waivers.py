"""Exception requests: agents propose, people approve.

``request`` only writes ``.cleararch/requests/<id>.yml``. ``approve`` is run by a person
(CLI only): it appends the exception to ``arch.yml``, re-validates the whole file and
rolls back on any error, then marks the request approved.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import os
import re
import tempfile
from pathlib import Path, PurePosixPath

from cleararch.domain import config as _config
from cleararch.domain.yamlsubset import YamlError, loads

REQUESTS_DIR = Path(".cleararch") / "requests"
_RULE = re.compile(r"[A-Z]{3}-[0-9]{2}$")
_ID = re.compile(r"[0-9]{8}-[A-Z]{3}-[0-9]{2}-[0-9a-f]{6}$")
_TOP_KEY = re.compile(r"[A-Za-z_\"'][^:]*:(\s|$)")


class WaiverError(ValueError):
    pass


def _q(value: str) -> str:
    """Double-quoted scalar that the YAML subset parser reads back unchanged."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t") + '"'


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def _norm_path(root: Path, path: str) -> str:
    p = Path(path)
    if p.is_absolute():
        try:
            return p.resolve().relative_to(root).as_posix()
        except ValueError as e:
            raise WaiverError(f"path is outside the project: {path}") from e
    pp = PurePosixPath(path.replace("\\", "/"))
    if not str(pp) or ".." in pp.parts:
        raise WaiverError(f"path must stay inside the project: {path}")
    return str(pp)


def request(root: Path, rule: str, path: str, reason: str, expires: str,
            today: _dt.date | None = None, known_rules: set[str] | None = None) -> dict:
    today = today or _dt.date.today()
    errors = []
    if not _RULE.match(rule):
        errors.append(f"rule must look like DEP-01: {rule!r}")
    elif known_rules is not None and rule not in known_rules:
        errors.append(f"unknown rule {rule}; see arch_rule for valid ids")
    reason = reason.strip()
    if len(reason) < 10:
        errors.append("reason must explain why the rule cannot be followed (at least 10 characters)")
    exp = None
    try:
        exp = _dt.date.fromisoformat(expires)
        if exp <= today:
            errors.append("expires must be in the future")
    except ValueError:
        errors.append(f"expires must be a date like 2027-03-31: {expires!r}")
    rel = ""
    try:
        rel = _norm_path(root, path)
    except WaiverError as e:
        errors.append(str(e))
    if errors:
        raise WaiverError("; ".join(errors))
    digest = hashlib.sha256(f"{rule}|{rel}|{reason}".encode()).hexdigest()[:6]
    rid = f"{today:%Y%m%d}-{rule}-{digest}"
    target = root / REQUESTS_DIR / f"{rid}.yml"
    if not target.exists():
        _atomic_write(target, "".join([
            f"id: {_q(rid)}\n", "status: pending\n", f"rule: {_q(rule)}\n", f"path: {_q(rel)}\n",
            f"reason: {_q(reason)}\n", f"expires: {exp.isoformat()}\n", f"requested: {today.isoformat()}\n"]))
    return {"id": rid, "status": "pending", "file": str(target),
            "next_step": f"A person must review it and run: cleararch exception approve {rid} --owner <name>"}


def _read(root: Path, rid: str) -> tuple[Path, dict]:
    if not _ID.match(rid):
        raise WaiverError(f"invalid request id: {rid!r}")
    path = root / REQUESTS_DIR / f"{rid}.yml"
    if not path.is_file():
        raise WaiverError(f"no such request: {rid}")
    try:
        data = loads(path.read_text(encoding="utf-8"))
    except YamlError as e:
        raise WaiverError(f"{path}: {e}") from e
    if not isinstance(data, dict):
        raise WaiverError(f"{path}: not a request file")
    return path, data


def pending(root: Path) -> list[dict]:
    d = root / REQUESTS_DIR
    out = []
    for p in sorted(d.glob("*.yml")) if d.is_dir() else []:
        if _ID.match(p.stem):
            data = _read(root, p.stem)[1]
            if data.get("status") == "pending":
                out.append({k: str(v) for k, v in data.items()})
    return out


def _insert_exception(text: str, entry: str) -> str:
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    start = next((i for i, l in enumerate(lines) if re.match(r"exceptions:\s*(#.*)?$", l)), None)
    if start is None:
        if any(re.match(r"exceptions:", l) for l in lines):
            raise WaiverError("arch.yml has an inline exceptions value; convert it to a block list first")
        return "".join(lines) + f"exceptions:\n  - {entry}\n"
    end = start + 1
    indent = None
    while end < len(lines):
        line = lines[end]
        if line.strip() and not line.startswith((" ", "-", "#")) and _TOP_KEY.match(line):
            break
        if indent is None and line.lstrip().startswith("- "):
            indent = len(line) - len(line.lstrip())
        end += 1
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    pad = " " * (2 if indent is None else indent)
    return "".join(lines[:end] + [f"{pad}- {entry}\n"] + lines[end:])


def approve(root: Path, rid: str, owner: str, today: _dt.date | None = None) -> dict:
    owner = owner.strip()
    if not owner:
        raise WaiverError("owner is required")
    path, data = _read(root, rid)
    if data.get("status") != "pending":
        raise WaiverError(f"request {rid} is {data.get('status')}, not pending")
    expires = str(data.get("expires"))
    if _dt.date.fromisoformat(expires) <= (today or _dt.date.today()):
        raise WaiverError(f"request {rid} has already expired; ask for a new one")
    entry = (f"{{rule: {_q(str(data['rule']))}, path: {_q(str(data['path']))}, "
             f"reason: {_q(str(data['reason']))}, owner: {_q(owner)}, expires: {expires}}}")
    cfg_path = root / _config.CONFIG_NAME
    old = cfg_path.read_text(encoding="utf-8")
    new = _insert_exception(old, entry)
    try:
        _config.parse(loads(new), root)
    except (YamlError, _config.ConfigError) as e:
        raise WaiverError(f"arch.yml would become invalid, nothing changed: {e}") from e
    _atomic_write(cfg_path, new)
    _set_status(path, "approved", owner)
    return {"id": rid, "status": "approved", "config": str(cfg_path)}


def reject(root: Path, rid: str, by: str) -> dict:
    path, data = _read(root, rid)
    if data.get("status") != "pending":
        raise WaiverError(f"request {rid} is {data.get('status')}, not pending")
    _set_status(path, "rejected", by.strip() or "unknown")
    return {"id": rid, "status": "rejected"}


def _set_status(path: Path, status: str, by: str) -> None:
    text = path.read_text(encoding="utf-8").replace("status: pending\n", f"status: {status}\n", 1)
    _atomic_write(path, text + f"decided_by: {_q(by)}\n")
