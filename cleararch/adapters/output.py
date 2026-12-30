"""Render service results as text for people, one-line records for agents, or JSON."""
from __future__ import annotations

import json
from typing import Any


def _loc(v: dict) -> str:
    return f"{v['file']}:{v['line']}" if v.get("line") else v["file"]


def violation_line(v: dict) -> str:
    fix = f" {v['fix']}" if v.get("fix") else ""
    return f"{v['rule']} {_loc(v)} {v['message']}.{fix}"


def dependency_line(r: dict) -> str:
    if r["allowed"]:
        return f"{r['target']}: allowed" + (f". {r['reason']}" if r.get("reason") else "")
    status = f"denied by {r['rule']}" if r.get("rule") else "unresolved"
    return f"{r['target']}: {status}. {r['reason']}. {r['fix']}"


def _project_findings(result: dict) -> list[dict]:
    """Compare individual dependencies, since the same rule can also block a scoped change."""
    scoped = {(v["rule"], v["file"], v.get("subject")) for v in result["blocking"] + result["warnings"]}
    return [v for v in (result.get("standard") or {}).get("findings", [])
            if (v["rule"], v["file"], v["subject"]) not in scoped]


def _alerts(result: dict) -> list[str]:
    """Surface every triggered rule with a short example for triage."""
    standard = result.get("standard") or {}
    assessment = standard.get("assessment") or {}
    lines = []
    for v in _project_findings(result):
        label = "baseline" if v["baseline"] else "project"
        lines.append(f"{label}: {violation_line(v)}")
    if assessment.get("error"):
        lines.append("warning: " + assessment["error"])
    for rule in assessment.get("rules", []):
        if rule["status"] not in ("fail", "warn"):
            continue
        rid = rule["id"]
        label = f"rule {rid} failed:" if rule["status"] == "fail" else f"warning: {rid}"
        example = next(iter(rule.get("evidence", [])), "")
        lines.append(f"{label} {rule['summary']}" + (f" — {example[:250]}" if example else ""))
    return lines


def check_guidance(result: dict) -> dict[str, str]:
    """Only scoped blockers require triage. Baseline membership cannot establish authorship."""
    guidance = {}
    if result["blocking"]:
        guidance["blocking"] = (
            "Blockers: Verify origin against the diff and history. Fix and recheck only blockers "
            "introduced by this task, directly related to it and safe to fix without architecture changes. "
            "For pre-existing, unrelated or uncertain blockers, architecture decisions or repeated failed fixes, "
            "explain the impact and options, ask the user to decide before proceeding on that part, "
            "and continue unaffected work.")
    standard = result.get("standard") or {}
    assessment = standard.get("assessment") or {}
    blocking_rules = {v["rule"] for v in result["blocking"]}
    advisory = any(r["status"] == "warn" or (r["status"] == "fail" and r["id"] not in blocking_rules)
                   for r in assessment.get("rules", []))
    if (result["warnings"] or advisory or assessment.get("error") or standard.get("analysis_notes")
            or _project_findings(result) or (not blocking_rules and standard.get("problems"))):
        guidance["report"] = (
            "Non-blocking findings: Explicitly report each risk to the user with its location or component, "
            "possible impact and a suggestion, even on a pass. Group duplicates within this task. "
            "Continue without waiting for approval. Let the user decide whether to refactor.")
    return guidance


def check(result: dict, fmt: str) -> str:
    guidance = result.get("guidance")
    if guidance is None:
        guidance = check_guidance(result)
    if fmt == "json":
        return json.dumps({**result, "guidance": guidance}, indent=2, ensure_ascii=False)
    standard = result.get("standard") or {}
    alerts = _alerts(result)
    lines = []
    if fmt == "agent":
        if result["blocking"]:
            lines.append(f"FAILED: {len(result['blocking'])} blocking, {len(result['warnings'])} warnings")
        lines += [violation_line(v) for v in result["blocking"]]
        lines += ["warning: " + violation_line(v) for v in result["warnings"]]
        lines += [f"note: {n}" for n in result.get("notes", [])]
        a = (result.get("standard") or {}).get("assessment") or {}
        lines.extend(guidance.values())
        if standard:
            lines.append(standard["summary"])
        lines += alerts
        if a.get("overview"):
            ov = a["overview"]
            lines.append("rules: " + ", ".join(f"{k} {v}" for k, v in ov["by_status"].items())
                         + (f"; failed: {', '.join(ov['failed'])}" if ov["failed"] else ""))
            for item in a.get("review", [])[:12]:
                lines.append(f"review {item['rule']}: {item['ask']} Evidence: {'; '.join(item.get('evidence', [])[:3])}")
            if a.get("review"):
                lines.append("record the review conclusions in one arch_record_decision call (decisions list); "
                             "each stays valid until a file in its evidence changes (ADR"
                             + (f" {a['adr']}" if a.get("adr") else "") + ")")
            if a.get("checklist"):
                lines.append("checklist (answer briefly in your summary, no need to record): "
                             + " ".join(f"{c['rule']}: {c['ask']}" for c in a["checklist"]))
        return "\n".join(lines)
    for title, key in (("Blocking", "blocking"), ("Warnings", "warnings")):
        if result[key]:
            lines.append(f"{title} ({len(result[key])}):")
            lines += ["  " + violation_line(v) for v in result[key]]
    lines += alerts
    for n in result.get("notes", []):
        lines.append(f"Note: {n}")
    m = result.get("metrics")
    if m:
        lines.append(metrics_table(m["components"]))
    if result.get("standard"):
        lines.append(result["standard"]["summary"])
    status = "FAILED" if result["blocking"] else "passed"
    lines.append(f"cleararch {status}: {result['files_checked']} files checked, "
                 f"{len(result['blocking'])} blocking, {len(result['warnings'])} scoped warnings, "
                 f"{result['baseline_hits']} known (baseline).")
    if "blocking" in guidance:
        lines.append("Check the diff before fixing blockers. Recheck local fixes and agree on any "
                     "pre-existing issues or architecture changes before editing.")
    if "report" in guidance:
        lines.append("Non-blocking findings are advisory. Review their impact and decide whether to adjust the design.")
    return "\n".join(lines)


def _num(x: Any) -> str:
    return "-" if x is None else f"{x:.2f}"


def metrics_table(components: dict) -> str:
    head = f"{'component':<24} {'in':>4} {'out':>4} {'I':>5} {'A':>5} {'D':>5}  zone"
    rows = [head]
    for name, m in sorted(components.items()):
        rows.append(f"{name:<24} {m['fan_in']:>4} {m['fan_out']:>4} {_num(m['instability']):>5} "
                    f"{_num(m['abstractness']):>5} {_num(m['distance']):>5}  {m['zone'] or ''}")
    return "\n".join(rows)


def metrics(result: dict, fmt: str) -> str:
    if fmt == "json":
        return json.dumps(result, indent=2, ensure_ascii=False)
    lines = [metrics_table(result["components"])]
    s = result["summary"]
    if s["mean"] is not None:
        lines.append(f"D mean {s['mean']:.3f}, variance {s['variance']:.3f}"
                     + (f", outliers: {', '.join(s['outliers'])}" if s["outliers"] else ""))
    prefix = "warning: " if fmt == "agent" else "  "
    if result["warnings"]:
        if fmt != "agent":
            lines.append(f"Warnings ({len(result['warnings'])}):")
        lines += [prefix + violation_line(v) for v in result["warnings"]]
    for c in result.get("changes", []):
        lines.append(f"{prefix}MET-07 {c['component']} D rose {c['previous']:.2f} -> {c['current']:.2f} "
                     f"since {c['since']}. Look for dependencies added since then.")
    if result.get("saved"):
        lines.append(f"Saved {result['saved']}")
    return "\n".join(lines)


def generic(result: Any, fmt: str) -> str:
    if fmt == "json":
        return json.dumps(result, indent=2, ensure_ascii=False)
    return json.dumps(result, indent=2, ensure_ascii=False)
