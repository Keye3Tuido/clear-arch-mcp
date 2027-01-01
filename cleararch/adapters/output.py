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


def _context_hints(claim):
    for condition in claim.get("condition_candidates", ()):
        yield (f"Possible condition {condition['text']!r} from {condition['source']} "
               f"at {claim['file']}:{condition['line']}.")
    if actor := claim.get("actor_candidate"):
        yield f"Possible actor {actor['text']!r} from heading at {claim['file']}:{actor['line']}."


def _semantic_hint(review):
    if review["status"] == "stale":
        return "Previous judgement at these positions is stale. Read both units again."
    if review["status"] == "ambiguous":
        return "Review competing judgements: " + ", ".join(review["roles"]) + "."
    reason = review.get("reason", "") + ("…" if review.get("truncated") else "")
    return f"Recorded judgement ({review['direction']}): {review['role']}. {reason}".rstrip()


def _exemption_hint(claim):
    if ref := claim.get("possible_exemption"):
        if "targets" in ref:
            positions = ", ".join(f"{t['line']} [{t['ordinal']}]" for t in ref["targets"])
            return f"Check {ref['count']} possible exemptions in {claim['file']}. First positions: {positions}."
        return f"Check possible exemption at {claim['file']}:{ref['line']} [{ref['ordinal']}]."
    return None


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
        prefix = ""
        if "path" in item:
            prefix = f"submodule {item['path']}: "
            if "reason" in item:
                continue
        elif not standard and item.get("policy"):
            policy = item["policy"]
            state = "confirmed" if policy["confirmed"] else "unconfirmed"
            lines.append(f"project rules: {policy['blocking_total']} blocking "
                         f"({policy['debt']} baseline), layout {state}")
        coverage = item["coverage"]
        if docs := item.get("documents"):
            n = docs["totals"]
            lines.append(prefix + f"Arch4Docs: {n.get('file', 0)} documents, {n.get('definition', 0)} definitions, "
                         f"{n.get('link', 0)} references, {n.get('candidate', 0)} comparison candidates.")
            if limits := docs.get("discovery_limits"):
                if "test_setup_unverified" in limits:
                    lines.append("Test setup comparison incomplete. Check contributor guides.")
                if "runtime_example_budget" in limits:
                    lines.append("Partial Python example coverage. Check remaining versions and examples.")
                if "signature_budget" in limits or "signature_unverified" in limits:
                    lines.append("Partial signature comparison. Check other changed method declarations.")
                if "method_budget" in limits:
                    lines.append("Partial script API comparison. Check remaining entry points and methods.")
                if "member_list_budget" in limits or "member_list_unverified" in limits:
                    lines.append("Partial member comparison. Check remaining public declarations and manual lists.")
                if "embedded_diff_budget" in limits:
                    lines.append("Large change. Partial source diff, with extra signature checks. Verify embedded examples.")
                if "call_form_budget" in limits or "call_form_unverified" in limits:
                    lines.append("Partial call comparison. Check other signatures and manuals.")
                if any(v.startswith("condition_") for v in limits):
                    lines.append("Partial test comparison. Verify remaining conditions separately.")
                if "private_source" in limits:
                    lines.append("Option discovery skipped protected source paths (private_source). "
                                 "Use known public option names to check the manual.")
                if any(v.startswith("addition_") for v in limits):
                    lines.append("Some new interfaces or changed docstrings could not be checked for documentation locations.")
                if any(v.startswith("callback_type_") for v in limits):
                    lines.append("Partial callback comparison. Check remaining type declarations and manual sections.")
                if any(v.startswith("function_options_") for v in limits):
                    lines.append("Partial comparison of function options. Check remaining declarations and sections.")
                if any(v.startswith("option_requirement_") for v in limits):
                    lines.append("Some cross-option requirements could not be checked.")
                if any(v.startswith("property_note_") for v in limits):
                    lines.append("Some option notes could not be checked against the manual.")
                if any(v.startswith("property_prose_") for v in limits):
                    lines.append("Partial comparison of declaration comments and manual wording.")
                if any(v.startswith("export_") for v in limits):
                    lines.append("Some new exports could not be compared with API sections.")
                if any(v.startswith("return_contract_") for v in limits):
                    lines.append("Some return contracts could not be verified. Check declarations and overloads.")
                if any(v.startswith("option_case_") for v in limits):
                    lines.append("Partial coverage of command option tests. Check other changed cases.")
                if any(v.startswith("command_option_") for v in limits):
                    lines.append("Partial coverage of shared command options. Check additional commands.")
                if any(v.startswith("public_option_") for v in limits):
                    lines.append("Partial comparison of public options. Check other base classes, exports and examples.")
                if any(v.startswith("constructor_") for v in limits):
                    lines.append("Partial constructor comparison. Check remaining signatures and examples.")
                if "source_copy_budget" in limits:
                    lines.append("Partial comparison of removed source text with manual paragraphs and examples.")
                if "source_diff_budget" in limits:
                    lines.append("Source changes exceed the file or path budget. Check remaining sources in smaller groups.")
                if "behavior_budget" in limits or "behavior_tests_unverified" in limits:
                    lines.append("Partial comparison of behavior limits, comments and manual paragraphs. Check remaining scope.")
                if "highlight_budget" in limits or "highlight_unverified" in limits:
                    lines.append("Some included examples could not be checked. Verify their highlighted lines.")
                if "example_series_budget" in limits:
                    lines.append("Too many numbered files changed to infer example series. Check their guides.")
                if "document_edit_budget" in limits:
                    lines.append("Partial comparison of replaced lines. Check other pages for remaining copies.")
                if "reference_unverified" in limits:
                    lines.append("Resource comparison incomplete. Check removed links and attachments in the diff.")
                if "site_navigation_unverified" in limits:
                    lines.append("Site navigation could not be verified. Check the active navigation manually.")
                if any(v.startswith("declaration_") for v in limits):
                    lines.append("Only some removed declarations could be checked against reference labels.")
                if "withdrawn_budget" in limits:
                    lines.append("Review removed docstring sentences manually. Comparison budget reached.")
                if any(v.startswith("manifest_") for v in limits):
                    lines.append("Project metadata comparison incomplete. Check the changed manifest directly.")
                examples = [v for v in limits if v.startswith("example_")]
                if examples:
                    lines.append("Partial example search (" + ", ".join(examples) + "). Check relevant examples and matching prose manually.")
            if "release_notes_budget" in docs.get("discovery_limits", ()):
                lines.append("Showing the first four pending release sections.")
            if notes := docs.get("release_notes"):
                lines.append("Optional release notes for user-visible changes. Check project conventions and "
                             "existing entries. Preserve published history. Skip internal-only edits.")
                for note in notes:
                    state = " (file changed)" if note.get("file_changed") else ""
                    if note.get("revision_line"):
                        state = f" (section edited at line {note['revision_line']}, verify scope)"
                    lines.append(f"{note['file']}:{note['line']}-{note['end']}{state}")
                    if change := note.get("rollover"):
                        action = ("Restore '## Latest Changes' above the new version" if change["restore"] else
                                  "Keep '## Latest Changes' and insert a sibling version heading below it")
                        lines.append(f"{change['source']} {change['previous']} -> {change['version']}. "
                                     f"{action}. Preserve entries and verify the release date.")
            if any(k.startswith("fragment_") for k in docs.get("discovery_limits", ())):
                lines.append("Partial release fragment discovery. Check repository conventions and changed tests.")
            if fragments := docs.get("release_fragments"):
                lines.append(f"Optional release fragments for user-visible changes: {fragments['directory']}/ "
                             f"({fragments['config']}, tool.towncrier). Check affected commands, triggers and "
                             "platform differences. Skip internal-only edits.")
                if fragments["types"]:
                    lines.append("Configured types: " + ", ".join(fragments["types"]))
                if guide := fragments.get("guide"):
                    lines.append(f"Check naming and format at {guide['file']}:{guide['line']}.")
                if fragments.get("changed_paths"):
                    lines.append("Review fragment changes: " + ", ".join(fragments["changed_paths"]))
                for field, label in (("conditions", "Check conditions"), ("tests", "Check changed cases")):
                    if field in fragments:
                        lines.append(label + ": " + ", ".join(f"{r['file']}:{r['line']}" for r in fragments[field]))
            if site := docs.get("site_navigation"):
                lines.append(f"Site navigation: {site['file']}:{site['line']}-{site['end']}. "
                             "Check where related guides and reference pages belong.")
                for page, loc in site.get("pages", {}).items():
                    where = (f"{loc['index_file']}:{loc['index_line']}" if "index_line" in loc
                             else f"{site['file']}:{loc['site_line']}")
                    lines.append(f"{page} listed at {where}")
            if work := docs.get("maintenance"):
                lines.append(f"Related document evidence ({work['total']}). Verify scope before editing. "
                             "Possible uses alone do not establish dependencies.")
                if work.get("base_missing_total"):
                    lines.append(f"Link locations with targets also absent at Git base: {work['base_missing_total']}. "
                                 "Check generated paths before editing.")
                if work.get("base_missing_definition_total"):
                    lines.append(f"Reference labels unresolved in both versions: {work['base_missing_definition_total']}. "
                                 "Verify site-generated references.")
                if work.get("base_missing_anchor_total"):
                    lines.append(f"Links to anchors also absent at Git base: {work['base_missing_anchor_total']}. "
                                 "Check generated anchors before editing.")
                if work.get("edited_name_only_total"):
                    lines.append(f"Name matches on rewritten lines: {work['edited_name_only_total']}. "
                                 "Verify these after untouched uses. An edit does not prove correctness.")
                first = work.get("priority_total", 0)
                rows = work["items"]
                prior_gaps = any(work.get(k) for k in ("base_missing_total", "base_missing_anchor_total",
                                                       "base_missing_definition_total"))
                if prior_gaps and not work["offset"] and not first:
                    lines.append("No priority items. See maintenance.items for paged evidence.")
                    rows = [row for row in rows if not row.get("base_missing_file")
                            and not row.get("base_missing_anchor") and not row.get("base_missing_definition")
                            and not (row["action"] == "possible_use" and row.get("status") == "candidate")]
                if first and not work["offset"]:
                    lines.append(f"Priority items: {first} (risks and edit matches).")
                    if first < len(rows):
                        lines.append(f"Other references: {work['total'] - first}. "
                                     f"See maintenance.items or request arch_context with doc_offset={first}.")
                        rows = rows[:first]
                background = {}
                for row in rows:
                    if row.get("file_match_only"):
                        key = row["file"], row["target"], row.get("archive", False)
                        background.setdefault(key, []).append(row["line"])
                if background:
                    lines.append("File matches only. Verify indirect effects before editing.")
                    for (page, path, archive), numbers in background.items():
                        label = " [historical]" if archive else ""
                        lines.append(f"{page}:{', '.join(map(str, dict.fromkeys(numbers)))} -> {path}{label}")
                    rows = [row for row in rows if not row.get("file_match_only")]
                visible = {(r["file"], r["line"]) for r in rows}
                for row in rows:
                    target = " -> " + row["target"] if row.get("target") else ""
                    if target and row.get("target_line"):
                        target += f":{row['target_line']}"
                    marker = " [touches edit]" if row.get("touches_edit") else ""
                    if row.get("edited_name_only"):
                        marker += " [rewritten line]"
                    if row.get("base_missing_definition"):
                        marker += " [label also unresolved at Git base]"
                    if row.get("base_missing_anchor"):
                        marker += " [anchor also absent at Git base]"
                    if row.get("base_missing_file"):
                        marker += " [also absent at Git base]"
                    if row.get("archive"):
                        marker += " [historical reference]"
                    if "base_target_line" in row:
                        marker += f" [lost anchor at Git base target line {row['base_target_line']}]"
                    if "index_file" in row:
                        marker += f" [local index {row['index_file']}:{row['index_start']}-{row['index_end']}]"
                    if "site_line" in row:
                        marker += f" [site entry {row['site_line']}, group {row['site_group']}]"
                    if row["action"] == "review_example_series":
                        marker += " [compare this numbered example with the series on this page before including it]"
                    elif row.get("match") == "include":
                        marker += " [included example]"
                        if "selected_lines" in row:
                            marker += f" [ln[{row['selected_lines']}]]"
                        if "highlight" in row:
                            marker += f" [highlight {row['highlight']}]"
                        if mapped := row.get("mapped_selection"):
                            marker += f" [verify shifted ln[{mapped['selected_lines']}]"
                            if "highlight" in mapped:
                                marker += f" hl[{mapped['highlight']}]"
                            marker += "]"
                        elif row.get("selection_change") == "overlap":
                            marker += " [source edit intersects selection. Check excerpt and highlights]"
                        elif row.get("selection_change") == "outside":
                            marker += " [source edit outside selection]"
                        if "example_lines" in row:
                            marker += f" [invalid range in {row['example_lines']}-line example]"
                        if "parameter_lines" in row:
                            marker += f" [compare parameter lines {', '.join(map(str, row['parameter_lines']))}]"
                    elif row["action"] == "review_removed_terms":
                        marker += f" [check {row['removed_count']} omitted list terms at Git base line {row['base_lines'][0]}]"
                    elif row["action"] == "review_link_scope":
                        marker += (f" [link now points one level deeper. Compare Git base line {row['base_line']}"
                                   " with the scope of the surrounding text")
                        if "definition_line" in row:
                            marker += f" and definition at line {row['definition_line']}"
                        marker += "]"
                    elif row["action"] == "review_removed_references":
                        if row.get("removed", {}).get("selected_lines"):
                            marker += " [included example lost its source line selection]"
                        if row.get("removed", {}).get("highlight"):
                            marker += " [included example lost its highlight selection]"
                        marker += f" [compare Git base lines {', '.join(map(str, row['base_lines']))}]"
                        if extra := row.get("additional_base_lines"):
                            marker += f" [{extra} more lines in diff]"
                    elif row["action"] == "review_call_form":
                        if old := row["previous_parameter"]:
                            marker += (f" [check {row['edited_name']} keyword {old} against {row['parameter']}. "
                                       "Preserve compatibility notes]")
                        else:
                            marker += (f" [check {row['edited_name']} type argument vs optional runtime parameter "
                                       f"{row['parameter']}. Keep both forms if supported]")
                    elif row["action"] == "review_error_catalog":
                        mode = row["catalog_match"]
                        if mode == "existing":
                            marker += (f" [check {row['edited_name']} against the condition at line "
                                       f"{row['condition_line']} and verify the remedy]")
                        elif mode == "index":
                            marker += f" [check for a missing contents link to {row['edited_name']}]"
                        else:
                            marker += (f" [check whether {row['edited_name']} belongs in this {mode},"
                                       f" declared at {row['declaration_file']}:{row['declaration_line']}]")
                        if "catalog_index_line" in row:
                            marker += f" [related contents entry at line {row['catalog_index_line']}]"
                    elif row["action"] == "review_default":
                        evidence = {"test_title": "test title only", "signature": "signature",
                                    "fallback": "lookup fallback only"}[row["default_source"]]
                        marker += (f" [check {row['edited_name']} default {row['previous_default']} to "
                                   f"{row['new_default']} against {evidence}]")
                    elif row["action"] == "review_grouped_condition":
                        left, right = row["alternative_keys"]
                        marker += (f" [verify {row['required_key']} AND ({left} OR {right})"
                                   f" against fields at {', '.join(map(str, row['field_lines']))}]")
                    elif row["action"] == "review_script_entry":
                        marker += f" [import via {row['entry_file']}:{row['entry_line']}, verify public effect]"
                    elif row["action"] == "review_script_method":
                        marker += f" [check .{row['edited_name']}()"
                        if "member" in row:
                            marker += f" and {row['member']}"
                        if "test_file" in row:
                            marker += f" repeated in {row['test_file']}:{row['test_line']}"
                        marker += "]"
                    elif row["action"] == "review_hook_exception":
                        marker += (f" [verify whether {row['excluded_type']} skips {row['edited_name']}"
                                   f" in {row['test_file']}:{row['negative_line']}]")
                    elif row["action"] == "review_test_setup":
                        if row["setup_change"] == "new_services":
                            marker += f" [compare {row['test_file']} and local services before updating test instructions]"
                        elif row["setup_change"] == "removed_requirements":
                            marker += " [check installation command against removed requirements.txt]"
                        else:
                            marker += " [verify where the test dependencies are maintained]"
                    elif row["action"] == "review_runtime_example":
                        marker += (f" [Python floor {row['previous_floor']} to {row['current_floor']}, "
                                   f"check {row['example_kind'].replace('_', ' ')}")
                        if "counterpart" in row:
                            marker += f" against {row['counterpart']}"
                            marker += ", same content, verify links" if row["same_content"] else ", different content"
                        marker += "]"
                    elif row["action"] == "review_input_precedence":
                        marker += (f" [compare {row['edited_name']} and {', '.join(row['flags'])} in assertions "
                                   f"{', '.join(map(str, row['assertion_lines']))}. Verify exceptions before claiming precedence]")
                    elif row["action"] == "review_test_operations":
                        marker += (f" [compare {row['operations'][0]} and {row['operations'][1]} under "
                                   f"{row['edited_name']} in {row['target']}:{row['target_line']} and "
                                   f"{row['related_line']}. Verify the setup and both assertions]")
                    elif row["action"] == "review_test_conditions":
                        marker += (f" [compare {row['edited_name']} in {row['test_file']}:"
                                   f"{row['positive_line']} and {row['negative_line']}. "
                                   "Verify both cases before generalizing. Test titles only]")
                    elif row["action"] == "review_deprecation":
                        status = "marker removed" if row["signal"] == "marker_removed" else "deprecation"
                        marker += f" [verify {status} for {row['edited_name']}"
                        if row["signal"] == "incoming":
                            marker += (f", links to {row['definition']}:{row['definition_line']}. "
                                       "Check migration advice and preserve intentional legacy references")
                        if row.get("alias_of"):
                            marker += f", alias of {row['alias_of']}"
                        if row.get("since"):
                            marker += f" since {row['since']}"
                        marker += "]"
                    elif row["action"] == "review_policy_scope":
                        marker += (f" [manual cue only: check {row['policy_name']} with and without "
                                   f"{row['scope_option']} at line {row['option_line']}. Compare unknown inputs "
                                   f"inside and outside {row['scope_parameter']}, empty vs absent values and "
                                   f"exceptions at line {row['warning_line']}. Verify former behavior. "
                                   "Only cite versions supported by release evidence]")
                    elif row["action"] == "review_git_revision":
                        marker += (" [check abbreviated Git revision for uniqueness and reachability;"
                                   " use a verified full commit ID for an exact pin]")
                    elif row["action"] == "review_asset_notice":
                        marker += (f" [compare notice with {row['asset_count']} changed minified assets."
                                   " Verify source, version and attribution]")
                    elif row["action"] == "review_asset_origin":
                        marker += (f" [verify origin and attribution of {row['asset_count']} added SVGs."
                                   " Shared classes do not prove ownership]")
                        if "notice_candidate" in row:
                            marker += f" [check edited notice {row['notice_candidate']}]"
                    elif row["action"] == "review_field_context":
                        marker += (f" [check assumptions against {row['edited_name']} and {row['related_name']}"
                                   f" at {row['definition']}:{row['definition_line']}"
                                   f" and source lines {row['target_line']}, {row['related_line']}]")
                    elif row["action"] == "review_method_signature":
                        marker += f" [check {row['edited_name']}"
                        for key, label in (("missing_keys", "new"), ("absent_parameters", "absent from heading"),
                                           ("prior_omissions", "previously omitted"),
                                           ("peer_lines", "compare parameter declarations at")):
                            if row.get(key):
                                marker += f", {label}: {', '.join(map(str, row[key]))}"
                        marker += "]"
                    elif row["action"] == "review_list_expansion":
                        marker += f" [compare scope after list expansion, shared values: {row['shared_values']}]"
                    elif row["action"] == "review_table_variant":
                        marker += (f" [compare header line {row['header_line']}, key column {row['key_column']}"
                                   f" and reference row {row['reference_line']}. Verify conditional variant")
                        if row.get("changed_columns"):
                            marker += f" and differing columns {row['changed_columns']}"
                        marker += "]"
                    elif row["action"] == "review_source_copy":
                        marker += (f" [{row['copy_kind']} matches removed source at Git base line {row['base_source_line']}."
                                   " Verify the current contract before editing]")
                    elif row["action"] == "review_setup_requirement":
                        stated = ", ".join(row.get("excluded_versions", ())) or row["stated_range"]
                        marker += (f" [verify {row['edited_name']} {stated}"
                                   f" against {row['required_range']}]")
                    elif row["action"] == "review_input_condition":
                        marker += (f" [{row['input_kind']} {row['edited_name']}: condition {row['condition_change']}"
                                   f" through line {row['evidence_line']}. Verify when the value is used or ignored]")
                        if "test_line" in row:
                            marker += f" [possible override, compare {row['test_file']}:{row['test_line']}]"
                    elif row["action"] == "review_guard_range":
                        flag = f" when {row['prerequisite']}" if row["prerequisite"] else ""
                        marker += (f" [check {row['edited_name']} in {row['interval']} except {row['excluded']}"
                                   f"{flag} throws {row['exception']}. Verify surrounding conditions and fallback]")
                    elif row["action"] == "review_behavior_limit":
                        marker += f" [verify {row['signal']} through line {row['evidence_line']} against public usage]"
                    elif row["action"] == "review_function_options":
                        marker += f" [check {row['edited_name']} scope for {', '.join(row['missing_keys'])}]"
                    elif row["action"] == "review_callback_type":
                        marker += (f" [verify {row['edited_name']} callback qualification against imports"
                                   f" and the exported interface at line {row['interface_line']}]")
                    elif row["action"] == "review_option_range":
                        marker += " [listed values exceed the declared type, verify both against the implementation]"
                    elif row["action"] == "review_property_state":
                        marker += (f" [verify when {row['edited_name']} triggers {row['state']},"
                                   f" including exceptions and the role of {row['new_option']}]")
                    elif row["action"] == "review_command_option":
                        marker += f" [check {row['command']} {row['edited_name']} in the command's option list]"
                        if "inheritance_file" in row:
                            marker += f" [shared via {row['inheritance_file']}:{row['inheritance_line']}]"
                        if "return_line" in row:
                            marker += f" [check which options are bypassed by the return at line {row['return_line']}]"
                        if "check_conflicts" in row:
                            marker += (f" [verify conflicts with {', '.join(row['check_conflicts'])} "
                                       f"at source lines {', '.join(map(str, row['guard_lines']))}]")
                    elif row["action"] == "review_option_scope":
                        cases = ", ".join(f"{c['file']}:{c['line']}" for c in row["test_cases"])
                        marker += f" [verify {row['edited_name']} across cases at {cases}]"
                    elif row["action"] == "review_member_condition":
                        marker += f" [verify {row['edited_name']} for {', '.join(row['unmentioned_keys'])}]"
                    elif row["action"] == "review_option_list":
                        subject = f"members of {row['edited_name']}" if row.get("edited_name") else "defaults"
                        marker += f" [check {subject} for {', '.join(row['missing_keys'])}]"
                        for field in ("peer_lines", "asset_lines", "example_lines"):
                            if field in row:
                                marker += f" [{field}: {', '.join(map(str, row[field]))}]"
                        if "site_theme_line" in row:
                            marker += f" [active theme at mkdocs.yml:{row['site_theme_line']}]"
                    elif row["action"] == "review_tutorial_page":
                        marker += f" [verify generated page or missing tutorial {row['candidate_page']} before adding]"
                    elif row["action"] == "review_external_navigation":
                        marker += " [site entry now external, verify archive coverage and relative links before moving]"
                    elif row["action"] == "review_site_navigation":
                        marker += f" [new page unlisted, check navigation at line {row['site_group']}]"
                    elif row["action"] == "review_navigation":
                        marker += f" [check contents entries at lines {row['toc_before']}-{row['toc_after']}]"
                    elif row["action"] == "review_addition":
                        marker += f" [possible section for {row['edited_name']} via {row['match']}, verify before adding]"
                    elif row.get("match") == "former_declaration":
                        marker += (f" [verify {row['edited_name']} from Git base line "
                                   f"{row['base_declaration_line']}, check aliases and site configuration]")
                    elif row.get("match") == "source_address":
                        marker += " [former source URL or repository, check label, version and fragment]"
                    elif row.get("match") == "previous_link":
                        marker += " [same former URL, check whether this page also needs the change]"
                    elif row.get("match") in ("package_version", "package_context", "package_api"):
                        start, end = row["unit_lines"]
                        basis = {"package_version": "former package version", "package_context": "nearby version",
                                 "package_api": "qualified API use"}[row["match"]]
                        marker += f" [{basis}, check {row['edited_name']} at lines {start}-{end}]"
                    elif row.get("match") == "build_command":
                        start, end = row["command_block"]
                        basis = "former command" if row["exact_command"] else "related command"
                        marker += f" [{basis}, compare lines {start}-{end} with the changed build recipe]"
                    elif row.get("match") == "previous_text":
                        marker += " [matches earlier wording, compare scope and exceptions before editing]"
                    elif row.get("match") == "linked_example":
                        context = row["example_context"]
                        if "caption_links" in context:
                            marker += f" [shared caption with {context['caption_links']} links]"
                        marker += f" [verify linked example and output at lines {context['line']}-{context['end']}]"
                    elif row.get("match") == "public_option":
                        marker += (f" [compare {row['edited_name']} with {row['base_class']}"
                                   f"({row['parameter']}={row['option_type']}(...)), check both entry points]")
                    elif row.get("match") == "constructor_arity":
                        marker += (f" [verify {row['edited_name']}: {row['positional_count']} positional arguments, "
                                   f"limit {row['positional_limit']} at line {row['signature_line']}]")
                    elif row.get("match") == "mode_output":
                        marker += (f" [check whether {row['output_type']} output also reaches this adapter with "
                                   f"{row['edited_name']}. Compare {row['definition_file']}:{row['definition_line']}"
                                   f" and {row['related_section']} at line {row['related_line']}]")
                    elif row.get("match") == "count_scope":
                        marker += (f" [check whether skipped items count toward {row['edited_name']} "
                                   f"at manual line {row['limit_line']}. Target is the declaration]")
                    elif row.get("match") == "option_requirement":
                        marker += f" [check whether {row['edited_name']} also needs these existing methods]"
                    elif row.get("match") == "export_contract":
                        location = "nearby API" if row["nearby_api"] else "existing section"
                        marker += (f" [{location}: compare {row['edited_name']} return values and exceptions "
                                   f"at source lines {', '.join(map(str, row['compare_lines']))}]")
                    elif row.get("match") == "property_prose":
                        marker += " [compare the shared wording with the changed declaration, including exceptions]"
                        if row.get("compare_lines"):
                            marker += f" [check wording at source lines {', '.join(map(str, row['compare_lines']))}]"
                        if row.get("manual_revision_line"):
                            marker += f" [manual edited at line {row['manual_revision_line']}, verify coverage]"
                    elif row.get("match") == "property_note":
                        marker += " [compare the option note with its declaration and check related sections]"
                    elif row.get("match") == "return_contract":
                        marker += " [verify the return guarantee across overloads and the shared implementation]"
                    elif row.get("match") == "behavior":
                        marker += " [shared terms in code and comment, verify the behavior and exceptions]"
                    elif row.get("match") == "module_format":
                        marker += f" [changed module entry: {row['edited_name']}, check CommonJS compatibility]"
                    elif row.get("match") == "command_limit":
                        marker += f" [check whether {row['edited_name']} changes this limitation]"
                    elif row.get("match") == "support_statement":
                        marker += f" [verify stated limitation against new optional group {row['edited_name']}]"
                    elif row.get("match") == "environment_read":
                        marker += f" [check other readers before revising {row['edited_name']}]"
                    elif row.get("match") == "removed_dependency":
                        marker += f" [removed direct dependency: {row['edited_name']}, review nested entries]"
                    elif row.get("match") == "runtime":
                        marker += f" [previous runtime requirement: {row['edited_name']}]"
                    elif row.get("match") == "option_behavior":
                        marker += f" [possible reference to section option: {row['edited_name']}]"
                    elif row.get("match") == "source_path":
                        marker += f" [references changed source path: {row['edited_name']}]"
                    elif row.get("edited_name"):
                        marker += f" [name match only: {row['edited_name']}]"
                    if "same_literal" in row:
                        marker += " [same literal]" if row["same_literal"] else " [different literals]"
                    other = [str(n) for n in row.get("related_lines", ()) if (row["file"], n) not in visible]
                    if other:
                        marker += f" [other matches on this page: {', '.join(other)}]"
                    if "condition_keys" in row:
                        condition = (" " + row["operator"] + " ").join(row["condition_keys"])
                        marker += (f" [check {condition} at {row['condition_file']}:{row['condition_line']}"
                                   f" before line {row['member_line']}]")
                    lines.append(f"{row['action']} {row['file']}:{row['line']}{target}{marker}")
            if plan := docs.get("plan"):
                lines.append(f"Review {plan['total']} items across {plan['selected_files']} selected documents. "
                             "Read both sides before choosing an authority.")
                if plan["consider_entry"]:
                    lines.append("No README or index found. Identify the reader's entry page before adding links.")
                for item_row in plan["items"]:
                    pair = " -> " + item_row["target"] if item_row.get("target") else ""
                    detail = item_row.get("name") or item_row.get("subject") or item_row.get("status", "")
                    lines.append(f"{item_row['action']} {item_row['file']}:{item_row['line']}{pair} {detail}".rstrip())
            for row in docs.get("units", [])[:8]:
                lines.append(f"{row['file']}:{row['line']}-{row['end']} {row['type']} "
                             f"{row['hash']} {row.get('title', '')}".rstrip())
            for row in docs.get("code", []):
                lines.append(f"{row['file']} ({row['lines']} lines) {row['hash']}")
            if "lookup" in docs:
                for row in docs.get("definitions", [])[:4]:
                    lines.append(f"{row['file']}:{row['line']} {row['aspect']} {row['name']}"
                                 + (f" = {row['value']}" if "value" in row else ""))
                for row in docs.get("links", [])[:4]:
                    lines.append(f"{row['file']}:{row['line']} {row['role']} {row['status']} "
                                 f"{row.get('target') or row['raw']}")
                if docs.get("search", {}).get("kind") == "possible_usage":
                    lookup = docs["search"]
                    lines.append(f"Possible uses of {lookup['term']} ({lookup['definitions']} definitions). "
                                 "Read the matched units to verify scope and meaning.")
                elif docs.get("search", {}).get("kind") == "possible_code_usage":
                    search = docs["search"]
                    names = ", ".join(f"{term} ({count})" for term, count in search["declarations"].items())
                    lines.append(f"Possible document uses, with declaration counts: {names}. "
                                 "Check scope before recording a dependency.")
                    if search["truncated"]:
                        lines.append("Only eight names searched. Check remaining declarations separately.")
                elif docs.get("search", {}).get("kind") == "grouped_terms":
                    search = docs["search"]
                    if search.get("scope") == "project_documents":
                        lines.append("Source-only paths. Searched project documents for the task terms.")
                    if any(row.get("archive") for row in docs["occurrences"]):
                        lines.append("Includes historical records. Check current guidance before editing.")
                    lines.append(f"Matching all {search['groups']} phrase groups within each unit. "
                                 f"{search['scanned']} files searched, {search['skipped']} skipped. "
                                 "Read each match to verify conditions and negation.")
            if clauses := docs.get("proposition_review"):
                lines.append("Proposition candidates only. Verify the surrounding scope and all exceptions.")
                if clauses["limited"]:
                    lines.append("Some evidence unavailable. Recheck the original files.")
                for claim in clauses.get("selected", ()):
                    measure = (f"{claim['operator']} {claim['value']} ({claim['period_kind']}) "
                               if "operator" in claim else "")
                    lines.append(f"{claim['file']}:{claim['sentence_line']} [{claim['ordinal']}] {claim['kind']} "
                                 + f"role={claim['role']} " + measure
                                 + " ".join(f"{k}={v!r}" for k, v in claim["evidence"].items()))
                    lines.extend(_context_hints(claim))
                    if scope := claim.get("limit_scope"):
                        targets = ", ".join(str(t["sentence_line"]) for t in scope["targets"])
                        lines.append(f"Limit scope {scope['status']}: {scope['count']} candidates. "
                                     f"Nearest lines: {targets or 'none'}. Verify the scope.")
                    if hint := _exemption_hint(claim):
                        lines.append(hint)
                    if claim["unparsed"]:
                        lines.append("Read unparsed text in this unit before drawing conclusions.")
                for item_row in clauses.get("items", ()):
                    other = item_row["other"]
                    constraint = item_row["constraint"]
                    reason = " / " + constraint["reason"] if "reason" in constraint else ""
                    lines.append("Numeric constraint assuming shared scope (source to other): "
                                 + constraint["relation"] + reason)
                    lines.append(f"Compare [{item_row['source_ordinal']}] to {other['file']}:{other['sentence_line']} "
                                 f"role={other['role']} "
                                 f"[{other['ordinal']}]: " + (", ".join(item_row["differences"]) or
                                                             "no detected field differences; verify scope"))
                    if review := item_row.get("semantic_review"):
                        lines.append(_semantic_hint(review))
                    lines.extend(_context_hints(other))
                    if hint := _exemption_hint(other):
                        lines.append(hint)
            if (review := docs.get("quantity_review")) and review["count"]:
                lines.append(f"{review['count']} possible parallels for {review['literal']} {review['measure']} "
                             f"({review['window']}). Check action, audience and exact time window.")
                if review["broad"]:
                    lines.append("Common quantity. Narrow with doc_terms before reviewing more results.")
                for row in review["items"][:6]:
                    lines.append(f"{row['file']}:{row['line']} {row['literal']} {row['measure']} ({row['window']})")
            for hit in docs.get("occurrences", ()):
                if settings := hit.get("setting_examples"):
                    spans = ", ".join(f"{s['start']}-{s['end']}" for s in settings)
                    lines.append(f"{hit['file']}:{hit['line']} setting examples at lines {spans}.")
            for peer in docs.get("related_manuals", ()):
                lines.append(f"{peer['file']}:{peer['line']} shares {peer['shared']} examples with "
                             f"{peer['source']}:{peer['source_line']}. Review applicability separately.")
            if entry := docs.get("manual_entry"):
                lines.append(f"Tests match more closely than current prose. Check {entry} for scope and placement.")
            for hit in docs.get("test_hits", ()):
                lines.append(f"{hit['file']}:{hit['line']} test material, check boundary cases against the implementation.")
            for hit in docs.get("example_hits", ()):
                lines.append(f"{hit['file']}:{hit['line']} example only, check lines {hit['start']}-{hit['end']}.")
            if docs.get("search", {}).get("examples_limited"):
                lines.append("Example results incomplete. Narrow the query or document scope.")
            for section in docs.get("sections", []):
                if "toc_line" in section:
                    lines.append(f"{section['file']}:{section['heading_line']} section for lines "
                                 f"{','.join(map(str, section['hits']))}, contents at {section['toc_line']}.")
            for row in docs.get("occurrences", [])[:6]:
                marker = " [test material]" if row.get("test_material") else ""
                lines.append(f"{row['file']}:{row['match_line']} text match in unit {row['line']} {row['hash']}{marker}")
            for row in docs.get("occurrences", []):
                if context := row.get("example_context"):
                    first = context.get("caption_line", context["line"])
                    last = context.get("example_end", context["end"])
                    note = f"{row['file']}:{first}-{last} adjacent example for line {row['line']}."
                    if transcript := context.get("transcript_line"):
                        note += f" Check output at {transcript}-{context['end']} if affected."
                    lines.append(note)
            for row in [*docs.get("relations", []), *docs.get("candidates", [])][:6]:
                lines.append(f"{row['file']}:{row['line']} {row['status']} {row['role']} "
                             f"{row['target']}:{row['target_line']} ({row['subject']})")
            if impact := docs.get("impact"):
                lines.append(f"Arch4Docs impact: {impact['dependencies']} dependent files, "
                             f"{impact['edges']} distinct references or review leads.")
            if local := docs.get("unit_impact"):
                lines.append(f"Selected unit: {local['local_units']} other local units, "
                             f"{local['dependencies']} dependent files "
                             f"including {local['documents']} documents.")
            for scope, view in (("File", impact), ("Unit", local)):
                if view and (review := view.get("review")):
                    lines.append(f"{scope} review: {review['files']} files to inspect, "
                                 f"{review['additional']} beyond confirmed dependencies.")
                    for row in review["examples"][:4]:
                        place = "former path" if row.get("source_unavailable") else row["status"]
                        lines.append(f"  {_loc(row)} {row['role']} {row['target']} ({place}, "
                                     f"review step {row['depth']})")
            if docs.get("next_offset"):
                lines.append(f"More Arch4Docs results: repeat arch_context with doc_offset={docs['next_offset']}.")
        if coverage.get("adapter_question"):
            lines.append(prefix + coverage["adapter_question"])
        if coverage["excluded_total"]:
            lines.append(prefix + f"{coverage['excluded_total']} recognized sources excluded by project policy")
        if not standard or prefix:
            lines.extend(prefix + f"{x['file']}: {x['reason']}" for x in coverage["skipped"])
        lines.extend(prefix + n for n in coverage["diagnostics"] if n not in data.get("notes", []))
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

    scoped = {identity(v) for v in result["blocking"] + result["warnings"]}
    return [v for v in (result.get("standard") or {}).get("findings", [])
            if identity(v) not in scoped]


def _alert_rules(assessment: dict):
    return (rule for rule in assessment.get("rules", []) if rule["status"] in ("fail", "warn")
            or rule.get("review_state") == "reviewed")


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
            "Non-blocking findings: Explicitly report each risk to the user with its location or component, "
            "possible impact and a suggestion, even on a pass. Group duplicates within this task. "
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
        keys = ("id", "kind", "status", "summary", "evidence", "evidence_total", "observed_status",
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
        return json.dumps(result, indent=2, ensure_ascii=False)
    if result["passed"] is None:
        return "NOT CHECKED (non-blocking). " + result["guidance"]["adapter"]
    standard = result.get("standard") or {}
    alerts = _alerts(result)
    lines = []
    if (standard.get("assessment") or {}).get("adr_stale"):
        lines.append("Saved architecture assessment differs from this check. Refresh with a full check (refresh_adr=true).")
    if result["passed"] and standard.get("meets_standard") is False:
        lines.append("Selected scope passed. Whole project standard NOT met.")
    if fmt == "agent":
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
        return ""
    lines = []
    for item in [facts, *facts.get("submodules", [])]:
        name = item.get("path", "project")
        if "reason" in item:
            lines.append(f"{name}: unchecked ({item['reason']})")
            continue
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
        lines.append("; ".join(parts))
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
    alerts = [r["id"] for r in _alert_rules(standard.get("assessment") or {}) if r.get("review_state") != "reviewed"]
    if alerts:
        lines.append("Active risks: " + ", ".join(alerts))
    return "\n".join(lines)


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
            if path.endswith((".rules", ".submodules", ".paths", ".matches")) or (
                    ".documents." in path and not path.endswith("].candidates")):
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
