"""Whether a project meets the standard right now, independent of how it got there.

The incremental check answers "did this change add problems?" and relies on the baseline
and on who maintained arch.yml. This module answers a different question that must not
depend on that maintained state: does the current tree satisfy every rule? It always
analyses the whole project, counts baselined problems as unresolved debt, and uses git
history (not files cleararch writes) to spot state that changed outside cleararch:

- the creation commit is the commit that added arch.yml, taken from ``git log``;
- the initial baseline is ``.cleararch/baseline.json`` as committed in that commit;
- a baseline entry that is not in the initial baseline and whose file changed since the
  creation commit was accepted later for code written later: it is reported as suspicious;
- arch.yml and the baseline carry hashes of cleararch's last write in ``state.json``; a
  mismatch means someone edited them by hand (state.json can be edited too, so git
  history stays the authority; the hash only gives an early, cheap signal).
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path

from . import baseline as _baseline
from . import config as _config
from . import history, ports

STATE = Path(".cleararch") / "state.json"


def digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(ports.storage().binary(path)).hexdigest()
    except OSError:
        return None


def _git(root: Path, *args: str) -> str | None:
    try:
        return ports.vcs().run(root, *args)
    except ports.VcsError:
        return None


def creation_commit(root: Path, state: dict) -> str | None:
    """The last commit before cleararch started watching the project.

    The commit recorded when arch.yml was generated wins when it is still in the history
    of HEAD. Otherwise git history decides: the parent of the commit that first added
    arch.yml, because code committed together with arch.yml may already be new.
    """
    rec = state.get("created_at_commit")
    if rec and _git(root, "merge-base", "--is-ancestor", rec, "HEAD") is not None:
        return rec
    out = _git(root, "log", "--diff-filter=A", "--format=%H", "--", _config.CONFIG_NAME)
    commits = [c for c in (out or "").split() if c]
    if not commits:
        return None
    parent = _git(root, "rev-parse", "--verify", "-q", f"{commits[-1]}^")
    return parent.strip() if parent else commits[-1]


def adding_commit(root: Path) -> str | None:
    out = _git(root, "log", "--diff-filter=A", "--format=%H", "--", _config.CONFIG_NAME)
    commits = [c for c in (out or "").split() if c]
    return commits[-1] if commits else None


def initial_baseline(root: Path, commit: str | None) -> set[str] | None:
    if not commit:
        return None
    text = _git(root, "show", f"{commit}:{_baseline.BASELINE_PATH.as_posix()}")
    if text is None:
        return set()  # arch.yml was committed without a baseline: nothing was accepted then
    try:
        return {str(k) for k in json.loads(text).get("entries", [])}
    except (ValueError, AttributeError):
        return None


def changed_since(root: Path, commit: str | None) -> set[str] | None:
    if not commit:
        return None
    try:
        return set(ports.worktree().changed(root, commit))
    except ports.VcsError:
        return None


def _config_at(root: Path, commit: str) -> dict:
    from .yamlsubset import YamlError, loads
    text = _git(root, "show", f"{commit}:{_config.CONFIG_NAME}")
    try:
        data = loads(text or "")
    except YamlError:
        return {}
    return data if isinstance(data, dict) else {}


def first_config(root: Path) -> dict | None:
    out = _git(root, "log", "--format=%H", "--reverse", "--", _config.CONFIG_NAME)
    commits = [c for c in (out or "").split() if c]
    return _config_at(root, commits[0]) if commits else None


def logged_changes(root: Path) -> set[str]:
    """Change lines arch_layout recorded in layout-log.jsonl ("name: old -> new", "name public -> ...")."""
    return {str(c) for entry in history.newest(root / ".cleararch" / "layout-log.jsonl")
            for c in entry.get("changes", [])}


def _as_list(v) -> list[str]:
    return [v] if isinstance(v, str) else [str(x) for x in v or []]


def _subject(change: str) -> str:
    """What a weakening change is about (a component name, or the setting), for matching
    a change against what is still in effect in the final version."""
    if change.startswith("component "):
        return change.split()[1]
    if " public -> " in change:
        return change.split(" public -> ")[0]
    if ": " in change and " -> " in change and not change.startswith(("layer order", "forbidden")):
        return change.split(":")[0]
    return change.split(":")[0]


def weakening(old: dict, new: dict, still_has_sources) -> list[str]:
    """Changes from ``old`` to ``new`` arch.yml that make some rule check less."""
    out = []
    ol, nl = list(old.get("layers") or []), list(new.get("layers") or [])
    common = [l for l in ol if l in nl]
    if common != [l for l in nl if l in ol]:
        out.append(f"layer order changed: {' -> '.join(ol)} became {' -> '.join(nl)}")
    of, nf = old.get("forbidden") or {}, new.get("forbidden") or {}
    for layer, pats in of.items() if isinstance(of, dict) else []:
        gone = set(_as_list(pats)) - set(_as_list((nf or {}).get(layer)))
        if gone and layer in nl:
            out.append(f"forbidden libraries removed from {layer}: {', '.join(sorted(gone))}")
    oc = {str(c.get("path")): c for c in old.get("components") or [] if isinstance(c, dict)}
    nc = {str(c.get("path")): c for c in new.get("components") or [] if isinstance(c, dict)}
    for path, c in oc.items():
        name = str(c.get("name"))
        if path not in nc:
            if still_has_sources(path):
                out.append(f"component {name} ({path}) removed although it still holds source files")
            continue
        n = nc[path]
        if c.get("layer") != n.get("layer") and c.get("layer") != "unclassified":
            out.append(f"{name}: {c.get('layer')} -> {n.get('layer')}")
        op, np_ = _as_list(c.get("public")), _as_list(n.get("public"))
        if op and (not np_ or set(np_) - set(op)):
            out.append(f"{name} public -> {np_ or 'none'}")
    ot, nt = set(_as_list(old.get("tests"))), set(_as_list(new.get("tests")))
    if nt - ot:
        out.append(f"tests: {sorted(ot)} -> {sorted(nt)}")  # layout-like: excused when it hides nothing
    for key in ("ignore",):
        added = set(_as_list(new.get(key))) - set(_as_list(old.get(key)))
        if added:
            out.append(f"{key} added: {', '.join(sorted(added))}")
    rules_old, rules_new = old.get("rules") or {}, new.get("rules") or {}
    for rule, sev in (rules_new.items() if isinstance(rules_new, dict) else []):
        if sev in ("warning", "off") and (rules_old or {}).get(rule) != sev:
            out.append(f"rule {rule} set to {sev}")
    if old.get("confirmed") is True and new.get("confirmed") is False:
        out.append("layout set back to unconfirmed")
    if old.get("auto") is True and new.get("auto") is not True:
        out.append("automatic maintenance switched off")
    return out


def unlogged_config_changes(root: Path, sources: list[str], inferred_ignore: list[str],
                            hides=None, history: Path | None = None) -> list[dict]:
    """Weakening changes in the history of arch.yml (committed versions, then the work tree).

    Nothing written in the repository is trusted to excuse a change. Layer and public
    changes made while the previous version was still unconfirmed are the review of the
    inferred layout and are excused (setting a layout back to unconfirmed is itself
    reported). After confirmation a layer or public change is excused only when ``hides(old, new)`` recomputes, on the current code, that it
    hides no problem in the current code. Ignore patterns that
    cleararch itself infers are excused. Everything else is reported."""
    hist = history or root
    out = _git(hist, "log", "--format=%H", "--reverse", "--", _config.CONFIG_NAME)
    commits = [c for c in (out or "").split() if c]
    if not commits:
        return []
    src_dirs = {s.rsplit("/", 1)[0] if "/" in s else "" for s in sources}

    def has_sources(path: str) -> bool:
        return any(d == path or d.startswith(path + "/") for d in src_dirs)

    from .yamlsubset import YamlError, loads
    try:
        work = loads(ports.storage().text(root / _config.CONFIG_NAME))
    except (OSError, YamlError):
        work = None
    versions = [(c[:12], v) for c in commits if (v := _config_at(hist, c))]  # skip unparseable versions
    if isinstance(work, dict):
        versions.append(("work tree", work))  # uncommitted edits count too
    if not versions:
        return []
    final = versions[-1][1]
    found, prev = [], versions[0][1]
    for c, cur in versions[1:]:
        still = set(weakening(prev, final, has_sources))  # only weakening that is still in effect
        for w in weakening(prev, cur, has_sources):
            if w not in still and _subject(w) not in {_subject(s) for s in still}:
                continue  # reverted later
            layoutish = (": " in w and " -> " in w and not w.startswith("layer order")) or " public -> " in w
            if layoutish and prev.get("confirmed") is False:
                continue  # reviewing an inferred layout: correcting guesses is the point
            if layoutish and hides is not None and not hides(prev, cur):
                continue
            if w.startswith("ignore added: ") and all(p in inferred_ignore for p in w[14:].split(", ")):
                continue
            found.append({"commit": c, "change": w})
        prev = cur
    return found


def unapproved_exceptions(root: Path, cfg: _config.Config) -> list[dict]:
    """Exceptions in arch.yml with no approved request under .cleararch/requests.

    Approval is the human step (`cleararch exception approve`); an exception written into
    arch.yml by hand or by an agent skips it."""
    from .yamlsubset import YamlError, loads
    approved = set()
    d = root / ".cleararch" / "requests"
    for p in sorted(d.glob("*.yml")) if d.is_dir() else []:
        try:
            data = loads(ports.storage().text(p))
        except (OSError, YamlError):
            continue
        if isinstance(data, dict) and data.get("status") == "approved":
            approved.add((str(data.get("rule")), str(data.get("path"))))
    return [{"rule": e.rule, "path": e.path, "owner": e.owner} for e in cfg.exceptions
            if (e.rule, e.path) not in approved]


def report(root: Path, cfg: _config.Config, found: list, state: dict,
           sources: Sequence[str] = (), inferred_ignore: Sequence[str] = (), hides=None,
           waived: list | None = None, history: Path | None = None) -> dict:
    """``root`` holds the content checked (the project, or a snapshot of its index);
    ``history`` is the git repository whose history is consulted (default ``root``)."""
    hist = history or root
    """``found``: every violation of a full check, after exceptions, before the baseline."""
    try:
        accepted = _baseline.load(root)
    except ValueError:
        accepted = set()
    commit = creation_commit(hist, state)
    initial = initial_baseline(hist, adding_commit(hist))
    changed = changed_since(hist, commit)
    blocking = [v for v in found if v.severity == "blocking"]
    debt = [v for v in blocking if v.key in accepted]
    unaccepted = [v for v in blocking if v.key not in accepted]
    suspicious = []
    if initial is not None and changed is not None:
        touched = _baseline.touches(changed)
        for v in debt:
            if v.key not in initial and touched(v):
                suspicious.append(v)
    by_rule: dict[str, int] = {}
    for v in blocking:
        by_rule[v.rule] = by_rule.get(v.rule, 0) + 1

    edited = []
    hashes = state.get("hashes") or {}
    if cfg.auto and hashes.get("arch.yml") and hashes["arch.yml"] != digest(root / _config.CONFIG_NAME):
        edited.append("arch.yml")
    bpath = root / _baseline.BASELINE_PATH
    if hashes.get("baseline") and hashes["baseline"] != digest(bpath):
        edited.append(_baseline.BASELINE_PATH.as_posix())

    problems = []
    if unaccepted:
        problems.append(f"{len(unaccepted)} blocking problems are not in the baseline")
    if debt:
        problems.append(f"{len(debt)} blocking problems are accepted as debt in the baseline")
    if suspicious:
        problems.append(f"{len(suspicious)} baseline entries were added later for code changed later "
                        "(likely committed past the check): " + ", ".join(sorted({v.file for v in suspicious})))
    if edited:
        problems.append("edited outside cleararch since its last write: " + ", ".join(edited))
    unapproved = unapproved_exceptions(root, cfg)
    waived = waived or []
    if waived:
        problems.append(f"{len(waived)} blocking problems are covered by exceptions in arch.yml "
                        "(exceptions are not counted as meeting the standard)")
    unlogged = unlogged_config_changes(root, list(sources), list(inferred_ignore), hides, hist)
    if unlogged:
        problems.append(f"{len(unlogged)} committed arch.yml changes weaken the rules and were not made "
                        "through cleararch: " + "; ".join(u["change"] for u in unlogged))
    unclassified = [c.name for c in cfg.components if c.layer == _config.UNCLASSIFIED]
    if unclassified:
        problems.append(f"{len(unclassified)} components have no layer, so layer rules do not check them: "
                        + ", ".join(unclassified))
    if not cfg.confirmed:
        problems.append("the layer layout is inferred and not confirmed, so layer rules were only warnings")
    expired = [e for e in cfg.exceptions if e.expires is None]  # never expire
    n_exceptions = len(cfg.exceptions)
    return {
        "meets_standard": not blocking and cfg.confirmed and not edited and not unlogged and not unclassified,
        "blocking_total": len(blocking),
        "findings": [
            {"rule": v.rule, "file": v.file, "line": v.line, "subject": v.subject,
             "message": v.message, "fix": v.fix, "severity": v.severity,
             **({"component": v.component} if v.component else {}),
             "baseline": v.rule != "EXC-01" and v.key in accepted}
            for v in found
        ],
        "by_rule": dict(sorted(by_rule.items())),
        "unaccepted": len(unaccepted),
        "debt": len(debt),
        "suspicious_debt": [{"rule": v.rule, "file": v.file, "subject": v.subject} for v in suspicious],
        "edited_outside_cleararch": edited,
        "unlogged_config_changes": unlogged,
        "layout_confirmed": cfg.confirmed,
        "unclassified_components": unclassified,
        "exceptions": n_exceptions,
        "unapproved_exceptions": unapproved,  # informational: approval files can be written by anyone
        "waived": [{"rule": v.rule, "file": v.file, "subject": v.subject} for v in waived],
        "exceptions_without_expiry": len(expired),
        "created_at_commit": commit,
        "problems": problems,
    }


def summary(rep: dict) -> str:
    if rep["meets_standard"]:
        return "standard: met (whole project checked, nothing accepted as debt)"
    return "standard: NOT met; " + "; ".join(rep["problems"])
