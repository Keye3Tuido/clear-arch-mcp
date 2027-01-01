"""Prioritize a reading and maintenance pass over the existing document graph."""
from collections import Counter, defaultdict
import posixpath


_PAGE = 12
_ORDER = (
    "repair_reference", "recheck_relation", "resolve_conflict", "compare",
    "disambiguate", "review_topics", "review_copy", "review_access", "outline",
)
_BROKEN = {"missing-file", "missing-anchor", "missing-definition", "unverified-anchor",
           "ambiguous-anchor", "ambiguous"}


_RELEASE_FILES = {"changelog", "change-log", "changes", "history", "release-notes", "更新日志", "变更记录"}
_PENDING = {"unreleased", "not yet released", "未发布", "尚未发布", "待发布"}


def is_archive(name):
    folder, leaf = posixpath.split(name)
    stem = posixpath.splitext(leaf)[0].casefold().replace("_", "-")
    if stem in _RELEASE_FILES:
        return True
    base, _, version = stem.rpartition("-")
    if base in {"changelog", "change-log", "changes", "release-notes"}:
        return all(part.isdecimal() for part in version.removeprefix("v").split("."))
    # A changelog directory may also contain current contributor guides.
    if not folder or posixpath.basename(folder).casefold().replace("_", "-") not in {
            "changelog", "change-log", "changelogs", "release-notes", "更新日志", "变更记录"}:
        return False
    if stem in {"index", "readme"}:
        return True
    version = stem.removeprefix("release-").removeprefix("v")
    return all(part.isdecimal() for part in version.split("."))


def _release_owner(page):
    folder, leaf = posixpath.split(page)
    stem = posixpath.splitext(leaf)[0].casefold().replace("_", "-")
    parent, directory = posixpath.split(folder)
    owner = ""
    if directory.casefold().replace("_", "-") in _RELEASE_FILES:
        folder = parent
        if stem not in _RELEASE_FILES and stem not in {"index", "readme"}:
            owner = stem
    elif stem not in _RELEASE_FILES:
        return None
    if posixpath.basename(folder).casefold() in {"docs", "doc"}:
        folder = posixpath.dirname(folder)
    return folder, owner


def _pending_title(title):
    text = title.strip().casefold()
    if text.startswith("[") and "]" in text:
        text, _, tail = text[1:].partition("]")
        if tail and not (tail.startswith("(") and tail.endswith(")")):
            return False
    return text in _PENDING


def _pending_sections(facts, public):
    # Keep one range per file even when a changelog has thousands of older headings.
    pages, pending = {}, {}
    for f in facts:
        page, d = f["file"], f["detail"]
        if f["kind"] == "doc.file" and (owner := _release_owner(page)) and public(page):
            pages[page] = owner, d["lines"]
            continue
        if page not in pages or f["kind"] != "doc.unit" or d["type"] != "heading" or d["level"] > 2:
            continue
        if _pending_title(d["title"]) and d.get("section_role") != "example":
            if page in pending:
                del pending[page]
                del pages[page]
            else:
                pending[page] = f["line"], d["level"], pages[page][1]
        elif page in pending:
            start, level, end = pending[page]
            if d["level"] <= level and f["line"] <= end:
                pending[page] = start, level, f["line"] - 1
    locations = defaultdict(list)
    for page, (start, _, end) in pending.items():
        locations[pages[page][0]].append((page, start, end))
    return locations


def _rollover(facts, public, versions, replaced):
    """Infer a rolling heading only beside the previous release, never from its wording alone."""
    if len(versions) != 1:
        return {}, {}
    source, old, new = versions[0]
    pages, headings = {}, defaultdict(list)
    for f in facts:
        page, d = f["file"], f["detail"]
        if f["kind"] == "doc.file" and (owner := _release_owner(page)) and public(page):
            pages[page] = owner
        elif page in pages and f["kind"] == "doc.unit" and d["type"] == "heading" and d["level"] <= 2:
            title = d["title"].strip().casefold()
            group = headings[page]
            if d.get("section_role") == "example" or (d["level"] == 1 and group):
                del pages[page]
            elif d["level"] == 2:
                label = title.split(" (", 1)[0].removeprefix("v")
                if len(group) < 2:
                    group.append((f["line"], title, label))
                elif label in (old, new) or title == "latest changes" or _pending_title(title):
                    del pages[page]
    locations, hints = defaultdict(list), {}
    for page, owner in pages.items():
        if len(headings[page]) != 2:
            continue
        (start, title, label), (end, _, prior) = headings[page]
        restore = label == new and (page, start) in replaced
        if prior == old and (restore or title == "latest changes"):
            locations[owner].append((page, start, end - 1))
            hints[page] = dict(source=source, version=new, previous=old, restore=restore)
    return locations, hints


def release_notes(facts, sources, dirty, edited, public, limits, versions=(), replaced=()):
    """Find an optional current section, separate from the queue of affected references."""
    locations = _pending_sections(facts, public)
    extra, hints = _rollover(facts, public, versions, replaced)
    if not locations and not extra:
        return []
    chosen = set()
    for source in sources:
        def matching(owner):
            rows = locations.get(owner, ())
            if extra and source == versions[0][0]:
                return [*rows, *extra.get(owner, ())]
            return rows

        parts = source.split("/")
        # A package-specific section takes precedence over its repository's shared changelog.
        for depth in range(len(parts) - 1, -1, -1):
            folder = "/".join(parts[:depth])
            package = depth + 1 if parts[depth] in {"src", "packages", "libs"} else depth
            name = parts[package].casefold().replace("_", "-") if package < len(parts) - 1 else ""
            candidates = matching((folder, name)) or matching((folder, ""))
            if candidates:
                if len(candidates) == 1:
                    chosen.add(candidates[0])
                break
    if len(chosen) > 4:
        limits.add("release_notes_budget")
    result = []
    for page, start, end in sorted(chosen)[:4]:
        row = dict(file=page, line=start, end=end)
        if page in hints:
            row["rollover"] = hints[page]
        if page in dirty:
            row["file_changed"] = True
            at = min((n for p, n in edited if p == page and start <= n <= end), default=None)
            if at:
                row["revision_line"] = at
        result.append(row)
    return result


class _PageMatches:
    """Keep a bounded first pass across manuals without changing the evidence count."""

    _SLOTS = _PAGE // 2

    def __init__(self):
        self.first = {"heading": {}, "option": {}}
        self.count = 0

    def observe(self, group, name, line, row):
        self.count += 1
        if group == "option" and row["match"] != "source_path":
            return
        pages = self.first[group]
        if name not in pages and len(pages) < self._SLOTS:
            pages[name] = row, []
        if name in pages:
            first, other = pages[name]
            if len(other) < 3 and line != first["line"] and line not in other:
                other.append(line)

    def order(self, buckets):
        if self.count <= _PAGE:
            return
        # Reserve half of the window for the original order. A spelling hit alone
        # should never displace a heading or an explicit path on another page.
        selected = {}
        for group in ("heading", "option"):
            for name, (row, other) in self.first[group].items():
                if name not in selected and len(selected) < self._SLOTS:
                    selected[name] = row
                if name in selected:
                    lead = selected[name]
                    lines = lead.get("related_lines", [])
                    for at in (row["line"], *other):
                        if at != lead["line"] and at not in lines and len(lines) < 3:
                            lines.append(at)
                    if lines:
                        lead["related_lines"] = lines
        # Original tails remain in stable order at every offset, including non-page boundaries.
        for group in ("heading", "option"):
            buckets[group] = [r for r in buckets[group] if selected.get(r["file"]) is not r]
        buckets["heading"][:0] = selected.values()


def maintenance(facts, focus, query, offset, *, cross_file=False, leads=(), edited=(), mentions=(),
                evidence=(), resources=(), gaps=(), unlisted=(), options=(), reviews=(), lost_anchors=None,
                base_missing=(), base_missing_anchors=(), incoming_anchors=(), base_unresolved=(),
                manual_edits=(), added_names=(), highlights=None, changed_targets=()):
    """Direct evidence for an ordinary change. Never promote spelling matches to edges."""
    terms = {word.strip("`").casefold() for word in query.split()[:8]
             if 2 <= len(word) <= 100 and word.strip("`").replace(".", "_").isidentifier()}
    if not focus and not terms:
        return None
    buckets = {k: [] for k in ("edited_risk", "remaining_copy", "review_navigation", "repair_reference", "recheck_relation",
                               "resolve_conflict", "disambiguate", "highlight", "include", "module_format", "call_form", "runtime", "direct", "review_resource",
                               "revised_contract", "review_addition", "related_name", "specific", "heading", "option", "behavior", "constraint",
                               "compare", "sync", "possible_use", "review_proposition", "other_mentions",
                               "edited_names", "archive", "base_missing")}
    include_pages = set()
    priority = deferred = deferred_anchors = deferred_labels = edited_names = 0
    seen = set()
    for f in facts:
        name, line, kind, data = f["file"], f["line"], f["kind"], f["detail"]
        target = data.get("target")
        related = name in focus or target in focus
        role, status = data.get("role"), data.get("status")
        action = None
        changed_name = kind == "doc.mention" and (name, line, data.get("name")) in mentions
        if related and kind == "doc.link":
            if status in _BROKEN:
                action = "disambiguate" if status == "ambiguous" else "repair_reference"
            elif status == "resolved" and role in ("uses", "embed"):
                action = "constraint"
            elif status == "resolved" and role in ("asset", "navigation") and target in resources:
                # A valid link can still have an outdated caption or download description.
                action = "review_resource"
        elif kind == "doc.relation" and (related or any(
                data.get(k, {}).get("file") in focus for k in ("source_candidate", "target_candidate"))):
            if status == "stale":
                action = "recheck_relation"
            elif status == "confirmed":
                action = {"uses": "constraint", "conflict": "resolve_conflict",
                          "sync": "sync", "equivalent": "compare"}.get(role)
        elif related and kind == "doc.candidate" and role == "compare":
            action = "compare"
        elif kind in ("doc.mention", "doc.definition") or (
                kind == "doc.unit" and (data["type"] == "heading" or "identifier" in data)):
            term = (data.get("name") or data.get("title") or data.get("identifier") or "").strip("`").casefold()
            if (terms and (related or cross_file) and (term in terms or term.rsplit(".", 1)[-1] in terms)
                    or not terms and kind == "doc.mention" and (target in focus or changed_name)):
                action = "possible_use"
        if (not action and terms and (related or cross_file) and kind == "doc.link"
                and role == "navigation" and status == "resolved"
                and data.get("fragment", "").casefold() in terms):
            action = "possible_use"
        if not action:
            continue
        identity = (name, line, action, target, data.get("target_line"),
                    data["name"] if changed_name else data.get("subject"))
        if status == "missing-anchor":
            # A line may link to both a previously missing and a newly removed heading.
            identity += (data.get("fragment"), role, data.get("syntax"))
        if identity in seen:
            continue
        seen.add(identity)
        former = (lost_anchors.get((name, line, target, data.get("fragment")))
                  if status == "missing-anchor" and lost_anchors else None)
        direct = bool(former) or (name, line) in edited or (target, data.get("target_line")) in edited
        include = action == "constraint" and data.get("syntax") == "include"
        if include and target in changed_targets and not terms:
            direct = (highlights or {}).get((name, line), {}).get("selection_change") != "outside"
        urgent = action in {"repair_reference", "recheck_relation", "resolve_conflict", "disambiguate"}
        archived = action == "possible_use" and not terms and name not in focus and is_archive(name)
        existing = (action == "repair_reference" and status == "missing-file" and target not in focus
                    and (name, line, target, role) in base_missing)
        key = name, line, target, data.get("fragment")
        old_anchor = (status == "missing-anchor" and not direct and role in ("navigation", "destination")
                      and data.get("syntax") != "wiki" and (
                          key in base_missing_anchors or name not in focus and key in incoming_anchors))
        old_label = status == "missing-definition" and not direct and (name, line) in base_unresolved
        priority += not (archived or existing or old_anchor or old_label) and (
            urgent or direct or changed_name or action == "review_resource")
        bucket = buckets[action]
        if existing or old_anchor or old_label:
            deferred_labels += old_label
            deferred += existing
            deferred_anchors += old_anchor
            bucket = buckets["base_missing"]
        elif urgent and direct:
            bucket = buckets["edited_risk"]
        elif include and direct:
            if highlights and (name, line) in highlights:
                bucket = buckets["highlight"]
            else:
                bucket = buckets["direct" if name in include_pages else "include"]
            include_pages.add(name)
        elif not urgent and (direct or changed_name):
            bucket = buckets["direct" if direct else "related_name"]
        if archived:
            bucket = buckets["archive"]
        if len(bucket) < offset + _PAGE:
            row = {"file": name, "line": line, "action": action}
            if include:
                row["match"] = "include"
                for part in ("selected_lines", "highlight"):
                    if data.get(part):
                        row[part] = data[part]
                row.update((highlights or {}).get((name, line), {}))
            if existing:
                row["base_missing_file"] = True
            if old_label:
                row["base_missing_definition"] = True
            if old_anchor:
                row["base_missing_anchor"] = True
            if archived:
                row["archive"] = True
            if direct:
                row["touches_edit"] = True
            if former:
                row["base_target_line"] = former
            if changed_name:
                row["edited_name"] = data["name"]
            if direct and "code_value" in data:
                row["same_literal"] = data["code_value"] == data["document_value"]
            for k in ("target", "target_line", "status", "role", "subject"):
                if k in data:
                    row[k] = data[k]
            bucket.append(row)
    for row in reviews:
        seen.add((row["file"], row["line"], row["action"], row.get("target"), row.get("target_line"),
                  row.get("edited_name")))
        priority += 1
        addition = row["action"] in ("review_script_entry", "review_script_method",
                                     "review_deprecation", "review_test_conditions", "review_option_scope", "review_command_option",
                                     "review_function_options", "review_callback_type", "review_behavior_limit",
                                     "review_policy_scope", "review_property_state", "review_git_revision")
        if row["action"] == "review_call_form":
            buckets["call_form"].append(row)
        elif row["action"] == "review_example_series":
            buckets["direct"].append(row)
        else:
            buckets["review_addition" if addition else "edited_risk"].append(row)
    for row in options:
        seen.add((row["file"], row["line"], row["action"], row["target"], None, None))
        priority += 1
        buckets["review_addition"].append(row)
    for name, group in unlisted:
        seen.add((name, 1, "review_site_navigation", None, None, None))
        priority += 1
        bucket = buckets["review_navigation"]
        if len(bucket) < offset + _PAGE:
            bucket.append({"file": name, "line": 1, "action": "review_site_navigation",
                           "site_group": group, "touches_edit": True})
    for name, heading, first, last in gaps:
        seen.add((name, heading, "review_navigation", name, last, None))
        priority += 1
        bucket = buckets["review_navigation"]
        if len(bucket) < offset + _PAGE:
            bucket.append({"file": name, "line": heading, "action": "review_navigation",
                           "toc_before": first, "toc_after": last, "touches_edit": True})
    for (name, line), (target, at) in leads:
        identity = (name, line, "review_proposition", target, at, None)
        if identity not in seen:
            seen.add(identity)
            direct = (name, line) in edited or (target, at) in edited
            priority += direct
            bucket = buckets["direct" if direct else "review_proposition"]
            if len(bucket) < offset + _PAGE:
                row = {"file": name, "line": line, "action": "review_proposition",
                       "target": target, "target_line": at, "status": "candidate"}
                if direct:
                    row["touches_edit"] = True
                bucket.append(row)
    # Keep every example address. Repeated inline mentions in one file can follow the first.
    inline_seen = set()
    pages = _PageMatches()
    for name, line, option, origin in evidence:
        if origin == "setup_requirement":
            key = (name, line, origin, option["edited_name"])
            if key not in seen:
                seen.add(key)
                priority += 1
                if len(buckets["edited_risk"]) < offset + _PAGE:
                    buckets["edited_risk"].append(dict(file=name, line=line, action="review_setup_requirement",
                                                       status="candidate", **option))
            continue
        if origin == "source_copy":
            seen.add((name, line, origin, option["target"], option["base_source_line"]))
            priority += 1
            if len(buckets["direct"]) < offset + _PAGE:
                buckets["direct"].append(option)
            continue
        if origin in ("guard_range", "input_condition", "table_variant", "field_context", "list_expansion", "method_signature"):
            seen.add((name, line, origin, option["target"], option["target_line"]))
            priority += 1
            bucket = buckets["edited_risk" if origin == "table_variant" else "direct"]
            if len(bucket) < offset + _PAGE:
                bucket.append(dict(file=name, line=line, action="review_" + origin, status="candidate", **option))
            continue
        if origin == "option_requirement":
            target, at, member = option
            seen.add((name, line, origin, target, member))
            priority += 1
            if len(buckets["direct"]) < offset + _PAGE:
                buckets["direct"].append({"file": name, "line": line, "action": "possible_use",
                                          "target": target, "target_line": at, "edited_name": member,
                                          "match": origin})
            continue
        if origin == "former_declaration":
            target, old_line, label = option
            seen.add((name, line, origin, target, label))
            priority += 1
            if len(buckets["direct"]) < offset + _PAGE:
                buckets["direct"].append({"file": name, "line": line, "action": "possible_use",
                                          "target": target, "base_declaration_line": old_line,
                                          "edited_name": label, "match": origin})
            continue
        if origin == "linked_example":
            target, context = option
            seen.add((name, line, origin, target))
            priority += 1
            if len(buckets["direct"]) < offset + _PAGE:
                buckets["direct"].append({"file": name, "line": line, "action": "possible_use",
                                          "target": target, "match": origin, "example_context": context})
            continue
        if origin in ("mode_output", "export_contract", "property_prose", "count_scope", "behavior", "return_contract", "property_note",
                      "previous_text", "previous_link",
                      "source_address", "public_option", "constructor_arity", "build_command",
                      "package_version", "package_context", "package_api"):
            key = (name, line, "possible_use", *option, origin)
            if not is_archive(name) and key not in seen:
                seen.add(key)
                priority += 1
                # A likely external move should not hide broken internal links or conflicts.
                group = {"count_scope": "direct", "public_option": "direct", "constructor_arity": "direct", "behavior": "behavior",
                         "source_address": "direct", "package_api": "behavior", "package_context": "option",
                         "return_contract": "direct", "property_note": "direct", "mode_output": "direct",
                         "property_prose": "direct", "export_contract": "direct"}.get(origin, "remaining_copy")
                if origin == "property_prose" and option[3]:
                    group = "revised_contract"
                bucket = buckets[group]
                if len(bucket) < offset + _PAGE:
                    row = {"file": name, "line": line, "action": "possible_use",
                           "target": option[0], "target_line": option[1], "match": origin}
                    if origin == "export_contract":
                        row.update(edited_name=option[2], status="candidate", nearby_api=option[3],
                                   compare_lines=list(option[4]))
                    elif origin == "property_prose":
                        row.update(edited_name=option[2], status="candidate")
                        if option[3]:
                            row["manual_revision_line"] = option[3]
                        if option[4]:
                            row["compare_lines"] = list(option[4])
                    elif origin == "mode_output":
                        row.update(edited_name=option[2], output_type=option[3], definition_file=option[4],
                                   definition_line=option[5], related_line=option[6], related_section=option[7],
                                   status="candidate")
                    elif origin == "count_scope":
                        row.update(edited_name=option[2], limit_line=option[3], status="candidate")
                    elif origin == "public_option":
                        row.update(edited_name=option[2], base_class=option[3], parameter=option[4], option_type=option[5])
                    elif origin == "constructor_arity":
                        row.update(signature_line=option[2], positional_limit=option[3],
                                   edited_name=option[4], positional_count=option[5])
                    elif origin in ("package_version", "package_context", "package_api"):
                        row.update(edited_name=option[2], unit_lines=list(option[3:5]))
                    if origin == "build_command":
                        row.update(command_block=list(option[2:4]), exact_command=option[4])
                    bucket.append(row)
            continue
        addition = origin in ("api_neighbor", "optional_group", "registry_peers",
                              "config_neighbor", "config_list", "config_example")
        action = "review_addition" if addition else "possible_use"
        identity = (name, line, action, None, None, option)
        if identity in seen:
            continue
        seen.add(identity)
        primary = ("heading", "predicate", "return_value", "option_behavior", "runtime", "removed_dependency",
                   "environment_read", "support_statement", "command_limit")
        group = action if addition else "heading" if origin in primary else "option"
        # A spelling hit on a rewritten line still needs verification. An untouched
        # occurrence of the same name should be the first place to check.
        if origin in ("inline", "example", "key") and option in added_names and (name, line) in manual_edits:
            group = "edited_names"
            edited_names += 1
        elif origin == "inline":
            if (name, option) in inline_seen:
                group = "other_mentions"
            inline_seen.add((name, option))
        if origin in ("module_format", "runtime"):
            group = origin
        if not addition and name not in focus and is_archive(name):
            group = "archive"
        if group == "heading" and origin not in ("heading", "predicate"):
            group = "specific"
        priority += group not in ("other_mentions", "edited_names", "archive")
        bucket = buckets[group]
        retain = len(bucket) < offset + _PAGE
        if retain or group in pages.first:
            row = {"file": name, "line": line, "action": action, "edited_name": option, "match": origin}
            if group in pages.first:
                pages.observe(group, name, line, row)
            if group == "edited_names":
                row["edited_name_only"] = True
            if group == "archive":
                row["archive"] = True
            if retain:
                bucket.append(row)
    if seen:
        pages.order(buckets)
        rows = [r for group in buckets.values() for r in group]
        result = {"total": len(seen), "items": rows[offset:offset + _PAGE]}
        cues = ("edited_risk", "remaining_copy", "review_navigation", "highlight", "include", "module_format", "runtime", "direct", "review_resource", "review_addition",
                "related_name", "specific", "heading", "option", "behavior", "revised_contract", "call_form")
        if deferred:
            result["base_missing_total"] = deferred
        if deferred_labels:
            result["base_missing_definition_total"] = deferred_labels
        if deferred_anchors:
            result["base_missing_anchor_total"] = deferred_anchors
        if edited_names:
            result["edited_name_only_total"] = edited_names
        if deferred or deferred_anchors or deferred_labels or edited_names or (priority and any(buckets[k] for k in cues)):
            result["priority_total"] = priority
            result["offset"] = offset
        return result


def _reachability(pages, links):
    entries = [p for p in pages if posixpath.splitext(posixpath.basename(p))[0].lower() in {"index", "readme"}]
    if not entries:
        return [], set()
    depth = min(p.count("/") for p in entries)
    roots = sorted(p for p in entries if p.count("/") == depth)
    reached, pending = set(roots), list(roots)
    while pending:
        for target in links.get(pending.pop(), ()):
            if target in pages and target not in reached:
                reached.add(target)
                pending.append(target)
    return roots, reached


def describe(facts, focus, offset):
    """Do not infer authority from link direction, location or the number of readers."""
    pages, protected, outlined = set(), set(), set()
    links, incoming = defaultdict(set), Counter()
    headings = defaultdict(list)
    totals, grouped = Counter(), defaultdict(list)
    for f in facts:
        kind, name, line, data = f["kind"][4:], f["file"], f["line"], f["detail"]
        totals[kind] += 1
        target = data.get("target")
        if kind == "file":
            pages.add(name)
        if kind == "unit":
            if data["type"] in {"step", "warning", "opaque", "mixed"}:
                protected.add(name)
            if data["type"] == "heading":
                headings[name].append((data["level"], line))
        if kind == "link" and data["status"] == "resolved":
            if target == name and data["raw"].startswith("#"):
                outlined.add(name)
            if target and target != name and data["role"] in {"navigation", "uses", "embed"}:
                links[name].add(target)
        if focus and name not in focus and target not in focus:
            continue
        action = None
        if kind == "link" and data["status"] in _BROKEN:
            action = "disambiguate" if data["status"] == "ambiguous" else "repair_reference"
        elif kind == "relation":
            if data["status"] == "stale":
                action = "recheck_relation"
            elif data["role"] == "conflict":
                action = "resolve_conflict"
        elif kind == "candidate":
            action = "review_copy" if data["role"] == "duplicate" else "compare"
        elif kind == "mention" and data.get("status") == "ambiguous" and data.get("origin") != "code":
            action = "disambiguate"
        if action:
            grouped[action].append((name, line, data))

    for children in links.values():
        incoming.update(children)
    roots, reached = _reachability(pages, links)
    selected = pages & focus if focus else pages
    for name in selected:
        titles = [n for level, n in headings.get(name, ()) if level == 1]
        sections = [n for level, n in headings.get(name, ()) if level == 2]
        if len(titles) > 1:
            grouped["review_topics"].append((name, titles[1], {"titles": len(titles)}))
        elif (len(titles) == 1 and 3 <= len(sections) <= 32 and titles[0] < sections[0]
              and name not in protected and name not in outlined and not name.lower().endswith(".txt")):
            grouped["outline"].append((name, titles[0], {"sections": len(sections)}))
        if (roots and name not in reached) or (not roots and len(pages) >= 3 and not incoming[name]):
            grouped["review_access"].append((name, 1, {}))

    counts = {k: len(grouped[k]) for k in _ORDER if grouped[k]}
    result = {"counts": counts, "total": sum(counts.values()), "items": [], "selected_files": len(selected),
              "entry_count": len(roots), "entries": roots[:_PAGE], "protected_files": len(selected & protected),
              "reachable": len(selected & reached) if roots else None,
              "consider_entry": not roots and len(pages) >= 3}
    skip = offset
    for action in counts:
        if skip >= counts[action]:
            skip -= counts[action]
            continue
        ordered = sorted(grouped[action], key=lambda x: (x[0], x[1], x[2].get("target", ""),
                                                         x[2].get("target_line", 0), x[2].get("subject", "")))
        for name, line, data in ordered[skip:skip + _PAGE - len(result["items"])]:
            item = {"action": action, "file": name, "line": line, "inbound_pages": incoming[name]}
            for key in ("target", "target_line", "role", "subject", "status", "titles", "sections", "name", "count",
                        "document_value", "target_value", "code_value", "source_candidate", "target_candidate"):
                if key in data:
                    item[key] = data[key]
            target = data.get("target")
            if target in pages:
                item["target_inbound_pages"] = incoming[target]
            if name in protected or target in protected:
                item["preserve_order"] = True
            result["items"].append(item)
        skip = 0
        if len(result["items"]) == _PAGE:
            break
    response = {"totals": dict(totals), "plan": result, "offset": offset}
    if result["total"] > offset + _PAGE:
        response["next_offset"] = offset + _PAGE
    return response
