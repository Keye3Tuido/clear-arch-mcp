"""Link document facts after all language adapters have supplied their declarations."""
from __future__ import annotations

from pathlib import Path

from cleararch.domain import doc_comparison, doc_plan, documents, knowledge
from cleararch.domain.model import Violation

from . import (additions, asset_notices, behavior, call_examples, deprecations, doc_relations, document_edits, navigation,
               error_contracts, input_policy, member_lists, option_lists, option_scope, ports, project_metadata, public_options, reference_review,
               python_methods, return_contracts, script_methods, site_navigation, source_copies, table_variants,
               test_operations, test_setup)
from .graph import Dep, Graph


def is_collection(root: Path) -> bool:
    """A standalone notebook needs no build file. Never inventory an arbitrary ancestor."""
    if root == Path.home() or root.parent == root:
        return False
    plugin = ports.plugins().discover(root=root).get("arch4docs")
    if not plugin:
        return False
    pending = [root]
    inspected = 0
    for folder in pending:
        try:
            for item in folder.iterdir():
                inspected += 1
                if inspected > 4096:
                    return False
                if item.name.startswith(".") or item.is_symlink():
                    continue
                if item.is_file() and plugin.handles(item.relative_to(root).as_posix()):
                    return True
                if (len(pending) < 128 and item.is_dir() and item.name not in
                        {"node_modules", "__pycache__", "venv", "build", "dist", "target", "vendor"}
                        and item.resolve() == item and not (item / ".git").exists()):
                    pending.append(item)
        except (OSError, RuntimeError):
            continue
    return False


def resolve(root, cfg, adapter, source, targets):
    """Preflight wiki titles and anchors with the same path and ambiguity rules as extraction."""
    paths = ports.inventory(root)
    # A plain link needs the inventory only. Never reinterpret a missing file as a library.
    facts = []
    if any(t.startswith(("[[", "![[")) or "#" in t for t in targets):
        assigned = [p for p in paths if adapter.handles(p) and not cfg.is_ignored(p)]
        facts = ports.plugins().extract(adapter, root, assigned).facts
    owners = ports.plugins().discover(root=root).values() if any("#" in t for t in targets) else ()
    index = documents.Index(facts, paths, is_document=adapter.handles,
                            is_source=lambda name: any(p.handles(name) for p in owners))
    endpoints = doc_relations.Endpoints(root, Graph(files=index.paths), code_only=True)
    results = {}
    for t in targets:
        wiki = t.startswith(("[[", "![["))
        raw = t.removeprefix("!").removeprefix("[[").removesuffix("]]").split("|", 1)[0].strip() if wiki else t
        d = {"raw": raw, "syntax": "wiki" if wiki else "inline", "role": "uses"}
        bind_link(index, {"file": source, "detail": d}, endpoints)
        if d["status"] == "ambiguous":
            results[t] = ports.Resolution(candidates=tuple(d["candidates"]))
        elif d["status"] == "resolved":
            results[t] = ports.Resolution(file=d["target"])
        else:
            results[t] = ports.Resolution(unverified="Arch4Docs " + d["status"])
    return results


def _valid_range(data, lines):
    first = data["target_line"]
    return 1 <= first <= data.get("target_end", first) <= lines


def _previous_names(root, base, paths):
    prior = reference_review.previous(root, base, paths)
    if prior is None:
        return None
    return {title for facts in prior.values() for title in documents.Index(facts, ()).titles}


def wiki_affected(root, graph, selected, base, notes):
    """Expand only title-based callers whose former target may no longer be in the graph."""
    callers, aliases = documents.wiki_callers(graph.facts, selected)
    if aliases:
        adapter = ports.plugins().discover(root=root).get("arch4docs")
        paths = {p for p in selected if adapter and adapter.handles(p)}
        if paths:
            old = _previous_names(root, base, paths)
            if old is None:
                notes.append("Arch4Docs could not narrow the prior Wiki titles within the history budget. "
                             "Rechecked all callers that depend on name lookup.")
            for title, sources in aliases.items():
                if old is None or title in old:
                    callers.update(sources)
    return callers


def bind_link(index, fact, endpoints):
    """Use identical source ranges when checking a project and a proposed document edit."""
    data = fact["detail"]
    if data.get("syntax") == "include" and not navigation.public_document(data["raw"]):
        data.update(status="outside")
        return
    data.update(index.bind(fact["file"], data))
    if (data.get("target_line") is not None and data["target"] in endpoints.files
            and data["target"] not in index.docs):
        _, lines = endpoints.code_digest(data["target"])
        if not _valid_range(data, lines):
            data["status"] = "missing-anchor"


def link(root: Path, graph: Graph, inventory: list[str] | None = None, *, is_document=None) -> list[Violation]:
    """Rebind even cached fragments. A moved target can break an unchanged source."""
    facts = [f for f in graph.facts if f["kind"].startswith("doc.")]
    if not facts:
        return []
    paths = inventory if inventory is not None else ports.inventory(root)
    index = documents.Index(facts, paths, graph.symbols, graph.facts, is_document=is_document,
                            is_source=graph.files.__contains__)
    issues = []
    edges = set()
    endpoints = doc_relations.Endpoints(root, graph, code_only=True)
    for f in facts:
        data, src, line = f["detail"], f["file"], f["line"]
        if f["kind"] == "doc.mention":
            data.update(index.mentions(data))
        if f["kind"] != "doc.link":
            continue
        bind_link(index, f, endpoints)
        if issue := documents.problem(f):
            issues.append(issue)
        if data["status"] != "resolved" or data["role"] not in {"uses", "embed"}:
            continue
        dst = data["target"]
        if dst in graph.files and src != dst:
            edges.add(Dep(src, dst, line, "doc_" + data["role"]))
    graph.deps.extend(sorted(edges, key=lambda d: (d.src, d.line, d.dst, d.kind)))
    return issues


def _test_reviews(root, base, tests, uses, facts, defaults, fields, reviews, limits, excluded, methods, code=False):
    matches = test_operations.topics(tests, facts, navigation.current_manual) if code and tests else {}
    priorities = test_operations.input_topics(tests, facts, navigation.current_manual)
    suites = matches.keys() | priorities.keys()
    if suites or uses or fields or excluded or methods.tags:
        partial = len(tests) > 4 and bool(suites)
        unchanged = set()

        def compare(path, at, old, new):
            if path in priorities and test_operations.unchanged_case(old, new):
                unchanged.add((path, at))

        def changed(path, at, old, new):
            behavior.test_default(defaults, path, at, old, new, limits)

        selected = tests if uses or fields or excluded or methods.tags else sorted(suites)
        if partial:
            # Do not feed a partial suite to checks that require a unique result.
            limits.add("condition_budget")
            selected = [min(suites)]
        additions = project_metadata.test_additions(root, base, selected, limits, "condition",
                                                   replacements=changed if fields and not partial else None,
                                                   new_suites=suites, compare_cases=compare if priorities else None)
        if priorities:
            additions = test_operations.precedence(additions, priorities, reviews, unchanged)
        if matches:
            additions = test_operations.observe(additions, matches, reviews)
        if methods.tags and not partial:
            additions = methods.observe_tests(additions)
        if not partial and (uses or excluded):
            reviews.extend(behavior.condition_reviews(uses, facts, additions, navigation.current_manual, limits, excluded))
        if suites or fields or methods.tags:
            # Contrast checks can stop before reaching a later default change.
            for _ in additions:
                pass
    if defaults:
        reviews.extend(behavior.default_reviews(defaults, doc_comparison.default_fields(facts),
                                                navigation.current_manual))


def _edited_units(root, graph, facts, scope, base, hints, returns, candidates, changes, reviews, limits, replacements):
    """Rank only. Keep file-level evidence on missing history, deletion or large changes."""
    pages = {f["file"] for f in facts if f["kind"] == "doc.file" and f["file"] in scope}
    public_pages = {name for name in pages if navigation.public_document(name)}
    manuals = {name for name in public_pages if not doc_plan.is_archive(name)}

    def incomplete():
        changes.version_edits.clear()
        if manuals:
            limits.add("reference_unverified")
            limits.add("document_edit_budget")
        return set()

    # Include already bound endpoints even for languages outside symbol search.
    pages.update(f["detail"]["target"] for f in facts
                 if f["kind"] in ("doc.candidate", "doc.relation", "doc.mention")
                 and f["detail"].get("target") in scope)
    code = navigation.code_paths(scope)
    signatures_only = set()
    if len(pages | code) > 32:
        embedded = {f["detail"].get("target") for f in facts if f["kind"] == "doc.link"
                    and f["detail"].get("syntax") == "include" and f["detail"].get("status") == "resolved"}
        # Large batches of embedded examples already have direct references.
        # Keep spare diff capacity for signature changes, not speculative name hits.
        extra = code - pages - embedded
        if embedded & (code - pages) and extra and len(pages | extra) <= 32 and sum(map(len, pages | extra)) <= 4096:
            signatures_only = extra
            pages.update(extra)
            limits.add("embedded_diff_budget")
    tests = navigation.script_tests(scope)
    defaults = []
    test_fields = bool(tests) and any(
        path[0] and value and (value.lower() in ("false", "true") or value.isdecimal())
        and navigation.current_manual(page)
        for (page, _), _, path, value in doc_comparison.default_fields(facts))
    uses = {}
    methods = script_methods.Methods()
    # Optional discovery must not displace existing document endpoints in large edits.
    if len(pages | code) <= 32 and sum(map(len, pages | code)) <= 4096:
        pages.update(code)
    elif code and changes.changed_sources:
        limits.add("source_diff_budget")
        # Keep existing endpoints first. Compare declaration files only if the whole group fits.
        stubs = {p for p in code - pages if p.endswith((".pyi", ".d.ts"))}
        if len(pages | stubs) <= 32 and sum(map(len, pages | stubs)) <= 4096:
            pages.update(stubs)
    if not pages and tests:
        _test_reviews(root, base, tests, {}, facts, defaults, test_fields, reviews, limits, {}, methods)
        return set()
    if not pages or len(pages) > 32 or sum(map(len, pages)) > 4096 or base.startswith("-"):
        return incomplete()
    try:
        patch = ports.vcs().run(root, "-c", "core.quotePath=false", "--literal-pathspecs", "diff",
                                "--relative", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
                                "--diff-filter=M", "--full-index", "--dst-prefix=b/", "--ignore-cr-at-eol",
                                "-U0", base, "--", *sorted(pages))
    except (ports.VcsError, OSError):
        return incomplete()
    lines = set()
    references, hunks, example_hunks = set(), {}, {}
    selected_examples = {f["detail"].get("target") for f in facts if f["kind"] == "doc.link"
                         and f["detail"].get("syntax") == "include" and f["detail"].get("selected_lines")}
    notices, contracts, forwarded = [], [], {}
    errors = {}
    variants = {}
    python_files = {}
    copies = source_copies.Copies(limits) if changes.changed_sources and code else None
    property_rows = []
    members = []
    grouped = []
    forms = []
    exports = {}
    page = None
    in_hunk = False
    if len(patch) > 2_000_000:
        return incomplete()
    env_sources, removed_read, removed_api = {}, False, {}
    previous = old_id = ""
    number = 0
    for row in patch.split("\n"):
        if row.startswith("\\ "):  # Git's no-final-newline annotation is not a changed line.
            continue
        if (in_hunk and page in code and row.startswith("+") and len(row) <= 513
                and ("function" in row or "instead of" in row.lower())):
            call_examples.signature_change(forms, page, number, previous[1:] if single else "", row[1:], limits)
        if row.startswith("diff --git "):
            changes.flush()
            page = None
            old_id = ""
            in_hunk = False
        elif page is None and row.startswith("index "):
            old_id = row[6:].partition("..")[0]
        elif row.startswith("+++ b/") and page is None:
            page = row[6:].rstrip("\t")
        elif page in pages and row.startswith("@@ -"):
            start, _, count = row.split(" ", 3)[2][1:].partition(",")
            changes.flush()
            first, size = int(start), int(count or 1)
            number = first
            removed_one = row.split(" ", 3)[1].partition(",")[2] in ("", "1")
            if copies and page in code:
                copies.start(int(row.split(" ", 3)[1][1:].partition(",")[0]))
            single = size == 1 and removed_one
            inserted = row.split(" ", 3)[1].endswith(",0")
            old_return = None
            if page in manuals:
                old, _, deleted = row.split(" ", 3)[1][1:].partition(",")
                hunks.setdefault(page, []).append((int(old), int(deleted or 1), first, size))
            elif page in selected_examples and page in code:
                old, _, deleted = row.split(" ", 3)[1][1:].partition(",")
                spans = example_hunks.setdefault(page, [])
                if len(spans) <= 128:
                    spans.append((int(old), int(deleted or 1), size))
            if page in signatures_only:
                in_hunk = True
                previous = row
                continue
            if len(lines) + size > 8192:
                hints.clear()
                returns.clear()
                candidates.clear()
                changes.sources.clear()
                changes.events.clear()
                return incomplete()
            lines.update((page, n) for n in range(first, first + size))
            in_hunk = True
        elif in_hunk and page in signatures_only:
            if row.startswith("+"):
                number += 1
        elif in_hunk and page in manuals:
            replacements.named.observe(page, hunks[page][-1], row, limits)
            if row.startswith("-") and row[1:].lstrip(" >\t").startswith(("#", "---", "===", "<")):
                replacements.anchor_pages.add(page)
            if reference_review.relevant(row):
                references.add(page)
            if row.startswith("+") and previous.startswith("-") and single:
                replacements.add(page, first, previous[1:], row[1:], limits, hunks[page][-1][0])
        elif in_hunk and page in public_pages:
            if single and previous.casefold().rstrip() == "-## latest changes" and row.startswith("+## "):
                changes.replaced_headings.add((page, first))
        elif in_hunk and page in code and row.startswith(("+", "-")):
            if copies:
                copies.observe(page, row)
            if row.startswith("-") and page.endswith(".py") and len(changes.previous_rows) <= 128:
                changes.previous_rows.append(row[1:] if len(row) <= 513 else "")
            error_contracts.observe(errors, page, number, row, limits, previous)
            if page.endswith(".d.ts"):
                member_lists.observe(members, page, number, row, limits, deletion=not size)
            if "true" in row and "=>" in row and page.endswith((".js", ".ts", ".mjs", ".cjs")):
                changes.mode_change(page, number, row)
            if row[1:8] == "export " and page.endswith(".d.ts"):
                return_contracts.observe_export(exports, page, number, row, limits)
            if row.startswith("-") and removed_one and 1 < size <= 128 and len(row) <= 1025 and "@return" in row:
                old_return = row[1:]
            if row.startswith("+"):
                if (removed_one and previous.startswith("-") and size <= 16) or (inserted and row[1:].strip(" *\t")):
                    return_contracts.property_change(property_rows, page, number, previous[1:] if removed_one else "",
                                                     row[1:], limits, first + size - number)
                    inserted = False
                if single and previous.startswith("-"):
                    if page.endswith(".py") and (".get(" in row or
                                                  row[1:].startswith(("def ", "async def ")) and "=" in row):
                        call_examples.default_change(defaults, page, number, previous[1:], row[1:], limits)
                    if page.endswith(".py") and row.startswith("+__version__"):
                        if pair := project_metadata.version_edit(previous[1:], row[1:]):
                            changes.version_edits.append((page, *pair))
                    replacements.source_address(page, number, previous[1:], row[1:], limits)
                    return_contracts.observe(contracts, page, number, previous[1:], row[1:], limits)
                elif old_return and "@return" in row:
                    # Inserted comments can share the old opener. Only the final line
                    # borders the preserved suffix, and a second tag is ambiguous.
                    if number == first + size - 1:
                        return_contracts.observe(contracts, page, number, old_return, row[1:], limits)
                    old_return = None
                if "deprecat" in row.lower() or single and "deprecat" in previous.lower():
                    deprecations.observe(notices, page, number, row[1:], previous[1:] if single else "", limits)
                return_contracts.requirement(contracts, page, number, row[1:], limits)
                return_contracts.grouped_condition(grouped, page, number, row[1:], limits)
                return_contracts.function_options(contracts, page, number, row[1:], limits)
                if page.endswith(".py"):
                    python_methods.observe(python_files, page, old_id, row[1:],
                                           previous[1:] if single and previous.startswith("-") else "")
                    if (len(row) <= 513 and row[1:].lstrip().startswith("if ") and ".get(" in row
                            and " == " in row and "." in row.partition(" == ")[2]
                            and row.endswith(":") and number + 1 < first + size
                            and page not in tests):
                        if (page in variants or len(variants) < 4) and sum(map(len, variants.values())) < 16:
                            variants.setdefault(page, set()).add(number)
                        else:
                            limits.add("variant_budget")
                    call_examples.observe(forwarded, page, number, row[1:], limits)
                changes.add(page, number, row[1:])
                methods.observe(page, number, row[1:], limits)
                if tests:
                    behavior.option_uses(uses, page, number, row[1:], limits)
                number += 1
            navigation.option_names(row[1:], hints, removed=row.startswith("-"))
            if page.endswith(".py"):
                if row.startswith("+") and additions.interesting(row[1:]):
                    candidates[page] = old_id, True
                elif row.startswith("-") and len(row) <= 2049 and row.count("\x60") >= 2:
                    candidates.setdefault(page, (old_id, False))
                if row.startswith(("-class ", "-def ", "-async def ")) and len(row) <= 2049:
                    additions.remember_declaration(removed_api, page, old_id, row[1:], limits)
                if len(row) <= 2049 and additions.environment_read(row):
                    env_sources[page] = old_id
                    removed_read |= row.startswith("-")
            if (row.startswith("+") and previous.startswith("-") and page.endswith((".py", ".pyi"))
                    and len(returns) < 64):
                navigation.return_change(previous[1:], row[1:], returns)
        previous = row
    changes.flush()
    if copies:
        changes.copy_blocks = copies.locate(facts, navigation.current_manual, reviews)
        changes.source_copies = copies
    if any(changes.inputs.values()) and changes.changed_sources:
        changed_tests = sorted(navigation.test_paths(scope))
        changes.input_assertions = input_policy.asserted_fields(
            project_metadata.test_additions(root, base, changed_tests, limits, "behavior"), limits)
    _test_reviews(root, base, tests, uses, facts, defaults, test_fields, reviews, limits, changes.excluded_hooks, methods,
                  bool(code))
    reviews.extend(methods.reviews(facts, navigation.current_manual, limits))
    reviews.extend(behavior.revision_reviews(changes.revision_guards, facts, navigation.current_manual, limits))
    reviews.extend(error_contracts.reviews(errors, facts, lines, navigation.current_manual, limits))
    if changes.boundaries and any(f["kind"] == "doc.file" and navigation.current_manual(f["file"]) for f in facts):
        reviews.extend(changes.boundaries)
    reviews.extend(deprecations.review(notices, facts, navigation.public_manual,
                                        lambda p: ports.storage().source(root, Path(p), 262144), hints, limits))

    def read_contract(path):
        return ports.storage().source(root, Path(path), 262144)

    changes.table_variants = table_variants.changes(variants, read_contract, limits)
    files = {}
    changes.contracts = return_contracts.bind(contracts, facts, read_contract, navigation.public_manual,
                                              limits, changes.requirements, reviews, files)
    if lines:
        reviews.extend(return_contracts.callback_types(graph, facts, code, lines, navigation.current_manual,
                                                       read_contract, files, limits))
    if forwarded and any(f["kind"] == "doc.unit" and f["detail"]["type"] == "literal" for f in facts):
        changes.constructors = call_examples.bind(forwarded, files, read_contract, limits)
    if any(p.endswith("/__init__.py") for p in code):
        changes.public_options = public_options.bind(graph, lines, code, files, read_contract, limits)
    changes.property_locations = return_contracts.property_locations(
        property_rows, facts, read_contract, files, navigation.current_manual, limits, reviews)
    changes.export_locations = return_contracts.export_locations(
        exports, facts, read_contract, files, navigation.current_manual, limits)
    reviews.extend(deprecations.linked_reviews(notices, facts, navigation.current_manual,
                                                read_contract, files, limits, return_contracts.deprecated_member))

    def read_signature(path):
        raw = read_contract(path)
        if path in candidates:
            changes.signature_sources[path] = raw
        return raw

    reviews.extend(call_examples.form_reviews(forms, facts, navigation.current_manual, read_signature, files, limits))
    reviews.extend(return_contracts.grouped_reviews(grouped, facts, read_contract, files,
                                                    navigation.current_manual, limits))
    reviews.extend(member_lists.reviews(members, facts, read_contract, files, navigation.current_manual, limits,
                                       code, lines))
    replacements.bind(facts, reviews, limits, navigation.current_manual)
    reviews.extend(reference_review.review(root, base, facts, references, hunks, limits, replacements))
    replacements.pairs.clear()
    replacements.named = None
    if removed_read:
        for path, oid in env_sources.items():
            candidates.setdefault(path, (oid, False))
    additions.include_references(candidates, removed_api, facts, navigation.public_manual, limits)
    python_methods.include(python_files, candidates, facts, navigation.current_manual, limits)
    changes.example_hunks = example_hunks
    if not lines:
        return set()
    # Keep exact added lines separate from unit starts inferred for semantic ranking.
    if public_pages:
        changes.manual_edits = {(p, n) for p, n in lines if p in public_pages}
    if changes.manual_edits:
        reviews.extend(python_methods.edited_headings(
            facts, manuals, lines, graph.symbols, navigation.current_manual,
            lambda p: p not in code and navigation.code_paths([p]), read_signature, files, limits))
    for f in facts:
        if f["kind"] != "doc.unit" or f["file"] not in pages:
            continue
        name, start, d = f["file"], f["line"], f["detail"]
        if name in manuals and (pair := d.get("range_mismatch")):
            at, other = start + pair[0], start + pair[1]
            if (name, at) in lines or (name, other) in lines:
                reviews.append(dict(file=name, line=at, action="review_option_range",
                                    target=name, target_line=other, touches_edit=True))
        if (any((name, n) in lines for n in range(start, d["end"] + 1))
                or any((name, p[1]) in lines for p in d.get("premises", ()))
                or any(("lead" in part and (name, part["lead"][1]) in lines)
                       or ("actor_heading" in part and (name, part["actor_heading"][0]) in lines)
                       for part in d.get("propositions", ()))):
            lines.add((name, start))
    return lines


def describe(root, graph, selected, lookup=None, doc_base=None):
    facts = [f for f in graph.facts if f["kind"].startswith("doc.")]
    if not facts:
        return {}
    paths, query, offset = lookup[:3] if lookup else ([], "", 0)
    groups = lookup[3] if lookup and len(lookup) > 3 else ()
    focus = set(paths if lookup is not None else selected or ())
    if paths:
        prefixes = tuple(p.rstrip("/") + "/" for p in paths)
        focus.update(p for p in graph.files if p.startswith(prefixes) or "." in paths)
    if lookup and len(lookup) > 4 and lookup[4]:
        return {"documents": doc_plan.describe(facts, focus, offset)}
    # Only verified public source files can stand for a code task. Keep document,
    # directory, private and unknown selections confined to the requested paths.
    from_code = bool(groups and paths and set(paths) <= graph.files and navigation.code_paths(paths) == set(paths))
    matches = (navigation.document_matches(root, facts, set() if from_code else focus, query, offset=offset,
                                           groups=groups, graph=graph)
               if query or groups else {})
    if from_code:
        matches["search"]["scope"] = "project_documents"
    points = dict.fromkeys((r["file"], r["line"]) for r in matches["occurrences"]) if groups else None
    result = knowledge.describe(facts, focus, query, context=lookup is not None, deps=graph.deps, offset=offset,
                                matched=points)

    def site_for(dirty, limits, reviews=None, option_pages=(), examples=()):
        public = (f["file"] for f in facts if f["kind"] == "doc.file"
                  and navigation.public_manual(f["file"]))
        return site_navigation.inspect(root, public, dirty, doc_base, limits, facts,
                                       reviews=reviews, visible=navigation.public_document, option_pages=option_pages,
                                       examples=examples)

    if groups and points and (not paths or from_code):
        limits = set()
        site, listed, _ = site_for(set(), limits)
        site_navigation.attach(result, site, listed, matches["occurrences"], search=True)
        if limits:
            result["discovery_limits"] = sorted(limits)
    if not groups and not query.strip().startswith(":"):
        # Explicit paths take precedence. Do not mix unrelated worktree edits into a search.
        scope = focus if paths or query.strip() else set(selected or ())
        cross_file = not paths
        if paths and query.strip():
            pages = {f["file"] for f in facts if f["kind"] == "doc.file"}
            cross_file = any(p in graph.files and p not in pages for p in focus)
        ordinary = scope and not query.strip()
        all_dirty = lookup[5] if lookup and len(lookup) > 5 else scope
        dirty = scope & all_dirty
        hints, returns, candidates = {}, {}, {}
        changes = behavior.Changes()
        reviews, limits = [], set()
        if ordinary and cross_file:
            changes.changed_sources = dirty
            reviews.extend(test_setup.reviews(root, doc_base, dirty, facts, navigation.current_manual, limits))
            reviews.extend(asset_notices.reviews(root, facts, dirty, doc_base, navigation.current_manual, limits))
            reviews.extend(navigation.policy_reviews(facts, dirty & graph.files, limits))
            reviews.extend(call_examples.series_reviews(facts, dirty & graph.files, navigation.current_manual, limits))
        replacements = document_edits.Replacements()
        edited = (_edited_units(root, graph, facts, dirty & graph.files, doc_base, hints, returns, candidates, changes,
                                reviews, limits, replacements) if ordinary and dirty and doc_base else set())
        paths_changed = navigation.code_paths(dirty, limits) if ordinary else ()
        if paths_changed and cross_file:
            reviews.extend(script_methods.entry_reviews(graph.deps, paths_changed, facts,
                                                       navigation.current_manual, limits))
        if ordinary and cross_file and doc_base and not offset:
            sources = navigation.release_sources(paths_changed, dirty, graph.deps)
            notes = sources and doc_plan.release_notes(facts, sources, dirty, changes.manual_edits,
                                                       navigation.public_document, limits, changes.version_edits,
                                                       changes.replaced_headings)
            if notes:
                result["release_notes"] = notes
            fragments = project_metadata.release_fragments(root, sources, dirty, navigation.public_document, limits)
            if fragments:
                tests = navigation.test_paths((dirty & graph.files) - sources)
                cases = project_metadata.fragment_tests(root, doc_base, tests, graph.facts, limits)
                if cases:
                    fragments["tests"] = cases
                conditions = sorted((p, at) for p, at in changes.release_conditions.items()
                                    if p in sources and p.removeprefix("src/").partition("/")[0] == fragments["package"])
                if conditions:
                    fragments["conditions"] = [{"file": p, "line": n} for p, n in conditions[:3]]
                    if len(conditions) > 3:
                        limits.add("fragment_budget")
                result["release_fragments"] = fragments
        extras, bounds = {}, {}
        floors, removed, raised = {}, set(), None
        if ordinary and dirty.intersection({"pyproject.toml", "setup.py"}):
            floors, removed, raised = project_metadata.changes(root, doc_base, limits, extras, dirty, bounds)
        metadata = floors, removed
        if raised:
            reviews.extend(project_metadata.runtime_examples(facts, raised, dirty, graph.files,
                                                             navigation.current_manual, limits))
        module = (project_metadata.package_changes(root, doc_base, limits, metadata[0])
                  if ordinary and "package.json" in dirty else None)
        recipes = project_metadata.recipe_changes(root, doc_base, dirty, limits) if ordinary else {}
        *growth, scopes, commands = additions.compare(root, doc_base, candidates, limits, changes.signature_sources)
        mentions = navigation.edited_mentions(facts, edited) if edited else set()
        leads = navigation.proposition_leads(facts, scope, edited) if ordinary else ()
        site, listed, unlisted = None, {}, ()
        published = set()
        if ordinary and dirty:
            if commands:
                reviews.extend(option_scope.command_reviews(
                    commands, graph, facts, lambda p: ports.storage().source(root, Path(p), 65536),
                    navigation.current_manual, limits))
            indexes = navigation.option_indexes(facts) if scopes or changes.inputs else set()
            site, listed, unlisted = site_for(dirty, limits, reviews, indexes,
                                               paths_changed & graph.files if cross_file and "mkdocs.yml" in dirty else ())
            published = {p for p in indexes if listed.get(p)}
            if scopes:
                reviews.extend(option_scope.review(scopes, facts, navigation.test_paths(dirty & graph.files),
                                                   lambda p: ports.storage().source(root, Path(p), 131072),
                                                   lambda p: navigation.public_manual(p) or p in published,
                                                   limits))
        evidence = navigation.option_evidence(root, facts, hints, returns, limits, paths_changed, metadata, growth,
                                              extras, module, changes, replacements if cross_file else None, recipes,
                                              published, edited, bounds)
        highlights = call_examples.highlight_checks(
            facts, dirty, edited, navigation.current_manual,
            lambda p, size: ports.storage().source(root, Path(p), size) if navigation.code_paths([p]) else b"",
            limits, changes.example_hunks, all_dirty) if ordinary and dirty else {}
        if work := doc_plan.maintenance(facts, scope, query, offset, cross_file=cross_file, leads=leads,
                                        highlights=highlights, changed_targets=dirty,
                                        edited=edited, mentions=mentions, evidence=evidence, reviews=reviews,
                                        manual_edits=changes.manual_edits,
                                        base_missing_anchors=replacements.base_missing_anchors,
                                        incoming_anchors=replacements.incoming_anchors if cross_file else (),
                                        base_unresolved=replacements.base_unresolved,
                                        added_names={k for k, v in hints.items() if v <= {"argument", "key"}},
                                        lost_anchors=replacements.lost_anchors, base_missing=replacements.base_missing,
                                        gaps=navigation.navigation_gaps(facts, edited), unlisted=unlisted,
                                        options=option_lists.additions(root, doc_base, dirty, facts, limits)
                                        if ordinary else (),
                                        resources=dirty - graph.files if ordinary else ()):
            site_navigation.attach(result, site, listed, work["items"])
            if ordinary and cross_file and paths_changed and not work.get("priority_total"):
                for row in work["items"]:
                    if (row["action"] == "possible_use" and row.get("status") == "candidate"
                            and row.get("target") in paths_changed and not row.get("touches_edit")
                            and not row.get("match") and not row.get("edited_name")):
                        row["file_match_only"] = True
            result["maintenance"] = work
            if work["total"] > offset + len(work["items"]):
                result["next_offset"] = offset + len(work["items"])
        if limits:
            result["discovery_limits"] = sorted(limits)
    if matches:
        result.update(matches)
        if result.get("search", {}).get("more"):
            result["next_offset"] = offset + len(result["occurrences"])
    if paths and not groups:
        if clauses := navigation.proposition_review(root, facts, focus, query, offset):
            for pair in clauses.get("items", ()):
                source = clauses["selected"][pair["source_ordinal"]]
                pair["constraint"] = knowledge.compare_constraints(source, pair["other"])
            result["proposition_review"] = clauses
        if review := navigation.quantity_review(facts, focus, query, offset):
            result["quantity_review"] = review
            if review["more"] and not review["broad"]:
                result["next_offset"] = review["next_offset"]
        endpoints = doc_relations.Endpoints(root, graph)
        code = []
        for p in paths:
            digest, count = endpoints.code_digest(p)
            if digest:
                code.append({"file": p, "hash": digest, "lines": count})
                if len(code) == 12:
                    break
        if code:
            result["code"] = code
    return {"documents": result}


def compare(graph):
    facts = [f for f in graph.facts if f["kind"].startswith("doc.")]
    if facts:
        declarations = [f for f in graph.facts if f["kind"] == "declaration" and isinstance(f["detail"], dict)]
        graph.facts.extend(knowledge.candidates(facts, declarations))
