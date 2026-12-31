"""Render service results as text for people, one-line records for agents, or JSON."""
from __future__ import annotations

import json
from typing import Any


def _loc(v: dict) -> str:
    return f"{v['file']}:{v['line']}" if v.get("line") else v["file"]


def violation_line(v: dict) -> str:
    fix = f" {v['fix']}" if v.get("fix") else ""
    return f"{v['rule']} {_loc(v)} {v['message']}.{fix}"


def grouped_findings(findings):
    """Group repetitive layout diagnostics for presentation only. Keep baseline status separate."""
    groups = {}
    for v in findings:
        if v["rule"] != "STR-04" or v.get("subject") != "unclassified" or not v.get("component"):
            yield v
            continue
        groups.setdefault((v["component"], v.get("baseline"), v["severity"]), []).append(v)
    for (name, _, _), rows in groups.items():
        if len(rows) == 1:
            yield rows[0]
        else:
            yield {**rows[0], "message": f"{name} ({len(rows)} files) needs one layer review"}


def _architecture(data: dict) -> list[str]:
    facts = data.get("architecture")
    if not facts:
        return []
    lines = []
    standard = data.get("standard")
    if standard:
        coverage = facts["coverage"]
        state = "incomplete" if not coverage["complete"] else "covered"
        if not coverage["recognized"] and coverage["complete"]:
            state = "in scope"
        lines.append(f"scope: {data['files_checked']}/{coverage['recognized']} recognized sources {state}; "
                     f"project: {standard['blocking_total']} blocking ({standard['debt']} baseline), "
                     f"standard {'met' if standard['meets_standard'] else 'NOT met'}")

    for child in facts.get("submodules", []):
        policy = child.get("policy")
        if policy:
            lines.append(f"submodule {child['path']}: {policy['blocking_total']} blocking "
                         f"({policy['debt']} baseline), checkout rules")
        else:
            lines.append(f"submodule {child['path']}: " + child.get("reason", "no project policy; file dependencies only"))
    for item in [facts, *facts.get("submodules", [])]:
        lines.extend(_checkout_lines(item, standard, data.get("notes", [])))
    return lines


def _checkout_lines(item: dict, standard, notes) -> list[str]:
    lines = []
    prefix = ""
    if "path" in item:
        prefix = f"submodule {item['path']}: "
        if "reason" in item:
            return []
    elif not standard and item.get("policy"):
        policy = item["policy"]
        state = "confirmed" if policy["confirmed"] else "unconfirmed"
        lines.append(f"project rules: {policy['blocking_total']} blocking "
                     f"({policy['debt']} baseline), layout {state}")
    coverage = item["coverage"]
    if coverage.get("adapter_question"):
        lines.append(prefix + coverage["adapter_question"])
    if coverage["excluded_total"]:
        lines.append(prefix + f"{coverage['excluded_total']} recognized sources excluded by project policy")
    if not standard or prefix:
        lines.extend(prefix + f"{x['file']}: {x['reason']}" for x in coverage["skipped"])
    lines.extend(prefix + n for n in coverage["diagnostics"] if n not in notes)
    lines.extend(_edge_lines(item, prefix))
    return lines


def _edge_lines(item: dict, prefix: str) -> list[str]:
    lines = []
    for key, label in (("file_cycles", "file"), ("component_cycles", "component")):
        for members in item[key]:
            lines.append(prefix + f"observed {label} cycle group: " + ", ".join(members))
    for edge in item["cycle_edges"]:
        lines.append(prefix + f"{edge['kind']} {edge['file']}:{edge['line']} -> {edge['target']}")
    for row in item.get("layout_evidence", ()):
        if row["layer"] == "unclassified" or not (item.get("policy") or {}).get("confirmed"):
            lines.append(prefix + f"Review {row['component']} ({row['files']} files): "
                         f"{', '.join(row['examples'])}; imports {', '.join(row['imports']) or '-'}; "
                         f"used by {', '.join(row['imported_by']) or '-'}")
    if item["single_layer"]:
        lines.append(prefix + f"All observed component edges are within {item['single_layer']}. "
                     "Layer order constrains none of them. Review the boundaries.")
        for edge in item["component_edges"]:
            lines.append(prefix + f"{edge['from']} -> {edge['to']}: {edge['file']}:{edge['line']} "
                         f"-> {edge['target']} ({edge['kind']})")
    for edge in item["boundaries"]:
        lines.append(prefix + f"unverified boundary ({edge['reason']}, {edge['kind']}): "
                     f"{edge['file']}:{edge['line']} -> {edge['target']}")
    return lines


def context(data: dict) -> str:
    if "paths" in data:
        lines = [
            f"{p['path']}: {p['hint']}" if p.get("ignored") else
            f"{p['path']}: not registered. {p['hint']}" if p["unregistered"] else
            f"{p['path']}: {p['component']} ({p['layer']}); may depend on layers "
            f"{', '.join(p['may_depend_on_layers'])}" for p in data["paths"]]
    else:
        lines = [data["hint"]]
    return "\n".join([*_architecture(data), *lines, *data.get("matches", []), *data.get("notes", [])])


def rule(data: dict) -> str:
    return "\n".join(f"{r['id']}: {r['rule']} [{r.get('check', '')}]"
                     + (f"\n  example: {r['example']}\n  fix: {r['how_to_fix']}" if r.get("example") else "")
                     for r in data["rules"])


def dependency_line(r: dict) -> str:
    if r["allowed"] is None:
        return f"{r['target']}: {r['reason']} (non-blocking)"
    if r["allowed"]:
        return ". ".join([f"{r['target']}: allowed", *(r[k] for k in ("reason", "fix") if r.get(k))])
    status = f"denied by {r['rule']}" if r.get("rule") else "unresolved"
    return f"{r['target']}: {status}. {r['reason']}. {r['fix']}"


def dependencies(result: dict, fmt: str) -> str:
    if fmt == "json":
        return generic(result, fmt)
    lines = [dependency_line(row) for row in result["results"]]
    lines.extend(f"note: {note}" for note in result.get("notes", []))
    return "\n".join(lines)


def _project_findings(result: dict) -> list[dict]:
    """Suppress only findings already printed at the same location with the same advice."""
    def identity(v):
        return tuple(v.get(k) for k in ("rule", "file", "line", "subject", "message", "fix"))

    scoped = {identity(v) for v in result.get("blocking", []) + result.get("warnings", [])}
    return [v for v in (result.get("standard") or {}).get("findings", [])
            if identity(v) not in scoped]


def _alert_rules(assessment: dict):
    return (rule for rule in assessment.get("rules", []) if rule["status"] in ("fail", "warn")
            or rule.get("review_state") == "reviewed")


_TITLES = {
    "DEP-01": "Dependency direction",
    "DEP-02": "Dependency cycle",
    "DEP-03": "Dependency inversion",
    "DEP-04": "Concrete object creation",
    "DEP-05": "Inner layer isolation",
    "DEP-06": "Volatile implementation",
    "DEP-07": "Boundary data",
    "DEP-08": "Component encapsulation",
    "DEP-09": "Layer bypass",
    "DEP-10": "Framework isolation",
    "DEP-11": "Cross-cutting changes",
    "CMP-01": "Single responsibility",
    "CMP-02": "Cross-component co-changes",
    "CMP-03": "Interface segregation",
    "CMP-04": "Release and reuse",
    "CMP-05": "Component boundaries",
    "CMP-06": "Duplicate logic",
    "MET-01": "Dependency stability",
    "MET-02": "Stable abstractions",
    "MET-03": "Main sequence distance",
    "MET-04": "Distance distribution",
    "MET-05": "Zone of pain",
    "MET-06": "Zone of uselessness",
    "MET-07": "Distance regression",
    "CLS-01": "Open-closed principle",
    "CLS-02": "Substitutability",
    "CLS-03": "Caller interfaces",
    "CLS-04": "Mutable state",
    "STR-01": "Business structure",
    "STR-02": "Component exports",
    "STR-03": "Build boundaries",
    "STR-04": "Layer assignment",
    "BND-01": "Boundary complexity",
    "BND-02": "Presentation logic",
    "BND-03": "Database gateway",
    "BND-04": "Application startup",
    "BND-05": "Partial boundaries",
    "TST-01": "Test isolation",
    "TST-02": "Business test dependencies",
    "TST-03": "Test coupling",
    "TST-04": "Test API packaging",
    "TST-05": "Hardware-independent tests",
    "EMB-01": "Hardware isolation",
    "EMB-02": "OS isolation",
    "EMB-03": "Platform conditionals",
    "EMB-04": "Chip-specific types",
    "DEC-01": "Technical debt",
    "DEC-02": "Implementation choices",
    "DEC-03": "Refactoring candidates",
    "DEC-04": "Boundary cost",
    "DEC-05": "Service boundaries",
    "DEC-06": "Decoupling strategy",
    "EXC-01": "Exception expiry",
    "COVERAGE": "Source coverage",
    "ANALYSIS": "Analysis incomplete",
}


def _bullet(rid: str, summary: str, title: str = "") -> str:
    return f"- [{rid}] {title or _TITLES.get(rid, 'Custom rule')} — {summary}"


def alert_list(data: dict) -> list[str]:
    """Build from complete results before transport sampling. Merge only matching messages."""
    standard = data.get("standard") or {}
    assessment = standard.get("assessment") or {}
    lines = []
    for r in _alert_rules(assessment):
        if r.get("review_state") != "reviewed":
            summary = r["summary"]
            if r["status"] == "fail":
                summary = "Failed: " + summary
            lines.append(_bullet(r["id"], summary, r.get("title", "")))
    if assessment.get("error"):
        lines.append(_bullet("ANALYSIS", assessment["error"]))
    groups = {}
    project = [v for v in _project_findings(data) if v.get("severity") == "warning"]
    for v in grouped_findings([*data.get("warnings", []), *project]):
        key = (v["rule"], v.get("title", ""), v["message"])
        groups.setdefault(key, {})[_loc(v)] = None
    for (rid, title, message), locations in groups.items():
        count = f" (+{len(locations) - 1} other locations)" if len(locations) > 1 else ""
        lines.append(_bullet(rid, f"{next(iter(locations))}{count} — {message}", title))
    for c in data.get("changes", []):
        lines.append(_bullet("MET-07", f"{c['component']} D rose {c['previous']:.2f} -> "
                             f"{c['current']:.2f} since {c['since']}. Look for dependencies added since then."))
    for note in standard.get("analysis_notes", []):
        lines.append(_bullet("ANALYSIS", note))
    return list(dict.fromkeys(lines))


def _alerts(result: dict) -> list[str]:
    """Show every finding even when the consumer only reads plain text."""
    standard = result.get("standard") or {}
    assessment = standard.get("assessment") or {}
    lines = []
    for v in grouped_findings(_project_findings(result)):
        label = "baseline" if v["baseline"] else "project"
        if v.get("severity") == "warning":
            label += " warning"
        lines.append(f"{label}: {violation_line(v)}")
    if assessment.get("error"):
        lines.append("warning: " + assessment["error"])
    for rule in _alert_rules(assessment):
        rid = rule["id"]
        label = f"rule {rid} failed:" if rule["status"] == "fail" else f"warning: {rid}"
        if rule.get("review_state") == "reviewed":
            label = f"reviewed: {rid}"
        lines.append(f"{label} {rule['summary']}")
        if rule.get("review_state") == "reviewed":
            lines.append(f"  {rid} {rule['review_decision']} {rule['review_reason']}")
        lines.extend(f"  {rid} {item}" for item in rule.get("evidence", ()))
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
    advisory = any(r["status"] == "warn" or (r["status"] == "fail" and
                   (r["id"] not in blocking_rules or r.get("ask")))
                   for r in assessment.get("rules", []))
    configuration_risk = any(standard.get(k) for k in (
        "weakened_settings", "edited_outside_cleararch", "unlogged_config_changes", "unclassified_components",
        "waived", "suspicious_debt")) or standard.get("layout_confirmed") is False
    facts = result.get("architecture") or {}
    risk = any(facts.get(k) for k in ("single_layer", "boundaries", "file_cycles", "component_cycles", "submodules"))
    if facts.get("coverage", {}).get("adapter_question"):
        guidance["adapter"] = facts["coverage"]["adapter_question"]
    if (risk or result["warnings"] or advisory or assessment.get("error") or standard.get("analysis_notes")
            or configuration_risk or _project_findings(result) or (not blocking_rules and standard.get("problems"))):
        guidance["report"] = (
            "Non-blocking findings: Explicitly report each risk to the user as a list item with a title, "
            "summary, location or component, "
            "possible impact and a suggestion, even on a pass. "
            "Never give counts alone. Group duplicates within this task. "
            "Continue without waiting for approval. Let the user decide whether to refactor.")
        if facts:
            guidance["report"] += (" Report coverage gaps, observed cycles and child project results. "
                                   f"Project blockers: {standard.get('blocking_total', 0)} "
                                   f"({standard.get('debt', 0)} baseline).")
    return guidance


def check_payload(result: dict, *, compact: bool = False, require_standard: bool = False) -> dict:
    """Share alert selection and guidance across structured and text clients."""
    standard = result.get("standard") or {}
    passed = not result["blocking"] and (not require_standard or bool(standard.get("meets_standard")))
    facts = result.get("architecture") or {}
    if facts.get("policy") is None and facts.get("coverage", {}).get("unsupported"):
        passed = None
    payload = {**result, "passed": passed, "guidance": check_guidance(result)}
    assessment = standard.get("assessment") or {}
    if compact and "rules" in assessment:
        # Omit non-alert rules and the redundant review index, never individual findings.
        brief = {k: v for k, v in assessment.items() if k not in ("rules", "evidence_files")}
        keys = ("id", "title", "kind", "status", "summary", "evidence", "evidence_total", "observed_status",
                "review_state", "review_token", "review_decision", "review_reason")
        brief["rules"] = [{k: rule[k] for k in keys if k in rule} for rule in _alert_rules(assessment)]
        brief["detail"] = "All alerts and reviewed history. full_assessment=true for other rules and metrics."
        payload["standard"] = {**standard, "assessment": brief}
    return payload


def _review_lines(assessment: dict) -> list[str]:
    alerts = {r["id"] for r in _alert_rules(assessment)}
    lines = []
    for item in assessment.get("review", []):
        lines.append(f"review {item['rule']}: {item['ask']}")
        if item["rule"] not in alerts:  # alert evidence was already displayed
            lines.extend(f"  {item['rule']} {entry}" for entry in item.get("evidence", []))
    return lines


def check(result: dict, fmt: str) -> str:
    if "guidance" not in result or "passed" not in result:
        result = check_payload(result)
    guidance = result["guidance"]
    if fmt == "json":
        return json.dumps({**result, "alert_list": alert_list(result)}, indent=2, ensure_ascii=False)
    if result["passed"] is None:
        return "NOT CHECKED (non-blocking). " + result["guidance"]["adapter"]
    standard = result.get("standard") or {}
    alerts = _alerts(result)
    lines = []
    if (standard.get("assessment") or {}).get("adr_stale"):
        lines.append("Saved architecture assessment differs from this check. Refresh with a full check (refresh_adr=true).")
    if result["passed"] and standard.get("meets_standard") is False:
        lines.append("Selected scope passed. Whole project standard NOT met.")
    if fmt != "mcp":
        alerts = alert_list(result) + alerts
    if fmt in ("agent", "mcp"):
        return _agent_check(result, lines, standard, alerts, guidance)
    return _text_check(result, lines, standard, alerts, guidance)


def _agent_check(result, lines, standard, alerts, guidance) -> str:
    if result["blocking"]:
        lines.append(f"FAILED: {len(result['blocking'])} blocking, {len(result['warnings'])} warnings")
    elif not result["passed"]:
        lines.append("FAILED: project does not meet the required standard")
    lines += [violation_line(v) for v in grouped_findings(result["blocking"])]
    lines += ["warning: " + violation_line(v) for v in result["warnings"] if v["rule"] == "COVERAGE"]
    lines += _architecture(result)
    lines += ["warning: " + violation_line(v) for v in grouped_findings(result["warnings"]) if v["rule"] != "COVERAGE"]
    lines += [f"note: {n}" for n in result.get("notes", [])]
    a = (result.get("standard") or {}).get("assessment") or {}
    lines.extend(v for k, v in guidance.items() if k != "adapter")
    if standard:
        lines.append(standard["summary"])
    lines += alerts
    if a.get("overview"):
        ov = a["overview"]
        lines.append("rules: " + ", ".join(f"{k} {v}" for k, v in ov["by_status"].items())
                     + (f"; failed: {', '.join(ov['failed'])}" if ov["failed"] else ""))
        lines.extend(_review_lines(a))
        if a.get("review"):
            lines.append("record the review conclusions in one arch_record_decision call (decisions list); "
                         "each stays valid until a file in its evidence changes (ADR"
                         + (f" {a['adr']}" if a.get("adr") else "") + ")")
        if a.get("checklist"):
            lines.append("checklist (answer briefly in your summary, no need to record): "
                         + " ".join(f"{c['rule']}: {c['ask']}" for c in a["checklist"]))
    return "\n".join(lines)


def _text_check(result, lines, standard, alerts, guidance) -> str:
    lines += _architecture(result)
    for title, key in (("Blocking", "blocking"), ("Warnings", "warnings")):
        if result[key]:
            lines.append(f"{title} ({len(result[key])}):")
            lines += ["  " + violation_line(v) for v in grouped_findings(result[key])]
    lines += alerts
    lines.extend(_review_lines(standard.get("assessment") or {}))
    for n in result.get("notes", []):
        lines.append(f"Note: {n}")
    m = result.get("metrics")
    if m:
        lines.append(metrics_table(m["components"]))
    if result.get("standard"):
        lines.append(result["standard"]["summary"])
    status = "passed" if result["passed"] else "FAILED"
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
    alerts = result["alert_list"] if "alert_list" in result else alert_list(result)
    if fmt == "json":
        return json.dumps({**result, "alert_list": alerts}, indent=2, ensure_ascii=False)
    lines = [*alerts, metrics_table(result["components"])]
    s = result["summary"]
    if s["mean"] is not None:
        lines.append(f"D mean {s['mean']:.3f}, variance {s['variance']:.3f}"
                     + (f", outliers: {', '.join(s['outliers'])}" if s["outliers"] else ""))
    prefix = "warning: " if fmt == "agent" else "  "
    if result["warnings"]:
        if fmt != "agent":
            lines.append(f"Warnings ({len(result['warnings'])}):")
        lines += [prefix + violation_line(v) for v in result["warnings"]]
    if result.get("saved"):
        lines.append(f"Saved {result['saved']}")
    lines.extend(f"note: {note}" for note in result.get("notes", []))
    return "\n".join(lines)


def generic(result: Any, fmt: str) -> str:
    if fmt == "json":
        return json.dumps(result, indent=2, ensure_ascii=False)
    return json.dumps(result, indent=2, ensure_ascii=False)


def delivery_summary(data: dict) -> str:
    """Compute counts before any transport sampling, including child checkouts."""
    facts = data.get("architecture")
    if not facts:
        return "\n".join(alert_list(data))
    lines = []
    for item in [facts, *facts.get("submodules", [])]:
        lines.append(_coverage_summary(item))
    standard = data.get("standard") or {}
    groups = {}
    for finding in standard.get("findings", []):
        key = finding["rule"]
        groups[key] = groups.get(key, 0) + 1
    unclassified = {}
    for v in standard.get("findings", []):
        if v["rule"] == "STR-04" and v.get("subject") == "unclassified" and v.get("component"):
            name = v["component"]
            unclassified[name] = unclassified.get(name, 0) + 1
    if unclassified:
        top = sorted(unclassified.items(), key=lambda x: (-x[1], x[0]))[:5]
        lines.append(f"STR-04: {sum(unclassified.values())} files need {len(unclassified)} component layer reviews "
                     f"({', '.join(f'{k} ({n} files)' for k, n in top)}). Count each owner once.")
    if groups:
        lines.append("Project findings by rule: " + ", ".join(f"{k} × {v}" for k, v in sorted(groups.items())))
    lines.extend(alert_list(data))
    return "\n".join(lines)


def _coverage_summary(item: dict) -> str:
    name = item.get("path", "project")
    if "reason" in item:
        return f"{name}: unchecked ({item['reason']})"
    policy = item.get("policy")
    coverage = item["coverage"]
    checked = coverage["recognized"] - len(coverage["skipped"])
    parts = [f"{name}: {checked}/{coverage['recognized']} sources checked",
             "coverage complete" if coverage["complete"] else "coverage INCOMPLETE"]
    if policy:
        parts.append(f"{policy['blocking_total']} blocking ({policy['debt']} baseline, "
                     f"{policy['blocking_total'] - policy['debt']} outside baseline)")
        if not policy["confirmed"]:
            parts.append("layout unconfirmed")
    else:
        parts.append("no policy")
    parts.extend(_coverage_details(item, coverage))
    return "; ".join(parts)


def _coverage_details(item: dict, coverage: dict) -> list[str]:
    parts = []
    for key, label in (("skipped", "skipped"), ("unowned", "no component"), ("included", "auto-filter overridden")):
        if coverage.get(key):
            first = coverage[key][0]
            parts.append(f"{len(coverage[key])} {label}: {first}")
    if item["boundaries"]:
        edge = item["boundaries"][0]
        parts.append(f"{len(item['boundaries'])} unverified boundaries (e.g. {edge['file']} -> {edge['target']})")
    if item["single_layer"]:
        parts.append(f"all component edges in {item['single_layer']} so layer order checks none")
    for key, kind in (("component_cycles", "component"), ("file_cycles", "file")):
        if item[key]:
            parts.append(f"{len(item[key])} {kind} cycle groups (e.g. {', '.join(item[key][0][:2])})")
    if coverage["diagnostics"]:
        parts.append(f"{len(coverage['diagnostics'])} diagnostics: {coverage['diagnostics'][0]}")
    if coverage.get("adapter_question"):
        parts.append(coverage["adapter_question"])
    return parts


def bounded_report(data: dict, text: str) -> tuple[dict, str]:
    """Keep oversized routine MCP responses usable. Full results remain available on demand."""
    if len(text.encode()) + len(json.dumps(data, ensure_ascii=False).encode()) <= 64000:
        return data, text
    totals = {}

    def sample(value, path):
        if isinstance(value, dict):
            return {k: sample(v, f"{path}.{k}") for k, v in value.items()}
        if isinstance(value, list):
            limit = 3 if path.endswith((".evidence", ".diagnostics", ".cycle_edges", ".boundaries")) else 8
            if path.endswith((".rules", ".submodules", ".paths", ".matches")):
                limit = len(value)
            if len(value) > limit:
                totals[path] = len(value)
            return [sample(v, f"{path}[{i}]") for i, v in enumerate(value[:limit])]
        return value

    brief = sample(data, "$")
    brief["detail_totals"] = totals
    note = ("Large result: examples only. See detail_totals for original list sizes. "
            "Request full_assessment=true for all check details." if "standard" in data else
            "Large context: examples only. See detail_totals for original list sizes.")
    return brief, note + "\n" + text[:6000]
