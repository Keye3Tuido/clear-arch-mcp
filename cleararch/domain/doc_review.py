"""Interpret the existing rule catalogue against document evidence in the same evaluation."""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib

from .changes import intersects

# A shared check consumes the real component graph, project configuration or history.
_SHARED = {
    "DEP-01": "Required knowledge points inward",
    "DEP-02": "Cycles of required knowledge and embeds",
    "DEP-08": "Required knowledge uses public component entries",
    "DEP-09": "Adapter documents depending directly on implementation components",
    "CMP-02": "Joint changes of documents and consumers in Git",
    "CMP-05": "Topic boundaries and cross-component changes",
    "MET-01": "Instability from distinct dependent files",
    "STR-01": "Topic or technical names in the actual layout",
    "STR-02": "Published entries and bypasses",
    "STR-04": "Each document has a classified owner",
    "TST-01": "Production knowledge depending on test fixtures",
    "DEC-01": "Baseline debt and architectural exceptions",
    "DEC-03": "Change rates and paths to affected consumers",
}

# Conditions absent in prose. Do not turn headings into types or examples into executable code.
_CODE_ONLY = {
    "DEP-03": "No runtime control flow to invert",
    "DEP-04": "No object construction",
    "DEP-05": "No library imports in prose",
    "DEP-07": "No callable signatures or data transfer objects",
    "DEP-10": "No framework inheritance or injection",
    "DEP-11": "No executable type or platform dispatch",
    "MET-02": "Abstractness requires declared types",
    "MET-03": "Distance requires measured abstractness",
    "MET-04": "No distribution of type-based distances",
    "MET-05": "Pain zone requires measured abstractness",
    "MET-06": "Uselessness zone requires measured abstractness",
    "MET-07": "No type-based distance to compare across releases",
    "CLS-01": "No extension or implementation classes",
    "CLS-02": "No substitutable runtime subtypes",
    "CLS-04": "No program state mutations",
    "STR-03": "No compiler visibility or build targets",
    "BND-01": "No executable drivers or listeners",
    "BND-02": "No view model computation",
    "BND-03": "No database calls or gateway implementations",
    "BND-04": "No composition root or startup logic",
    "TST-02": "No executable business test calls",
    "TST-03": "No test API calls",
    "TST-04": "No test support API implementation",
    "TST-05": "No executable hardware-bound tests",
    "EMB-01": "No hardware access",
    "EMB-02": "No operating system calls",
    "EMB-03": "No conditional compilation",
    "EMB-04": "No chip-specific type declarations",
    "DEC-02": "No technology imports to commit to",
    "DEC-05": "No service deployment units",
    "DEC-06": "No deployment topology",
}

_QUESTIONS = {
    "DEP-06": ("Code as a knowledge dependency", "Is this line of code the contract for this fact and version?"),
    "CMP-01": ("Multiple top-level topics", "Do these sections serve different readers or one ordered procedure?"),
    "CMP-03": ("Whole-document embeds", "Does the reader need the whole document or just a stable section?"),
    "CMP-06": ("Repeated or conflicting statements",
               "Check scope, exceptions, time, attribution and authority per fact. Keep intentional copies and "
               "distinct meanings. Record verified relations with doc_relations."),
    "CLS-03": ("Ambiguous terms", "Which definition do the readers of this section mean?"),
    "BND-05": ("Stale semantic boundaries", "Recheck changed endpoints. Use replaces for a revised relation "
                "or retire_doc_relations for an obsolete one."),
    "DEC-04": ("Synchronized copies", "Does the reading benefit justify maintaining these copies?"),
}


def _leads(ctx):
    selected = ctx.i.changed
    touches = intersects(selected or set())
    included = set()
    leads, headings = defaultdict(list), Counter()
    for f in ctx.i.graph.facts:
        kind = f["kind"]
        if not kind.startswith("doc."):
            continue
        d, path, line = f["detail"], f["file"], f["line"]
        target = d.get("target")
        moves = [d[k]["file"] for k in ("source_candidate", "target_candidate") if k in d] if kind == "doc.relation" else []
        anchors = [p["file"] for p in d["stale_scopes"]] if d.get("stale_scopes") else ()
        if (selected is not None and path not in selected and target not in selected
                and not touches(d.get("candidates")) and not touches(moves) and not touches(anchors)):
            continue
        label = f"{path}:{line}"
        if kind == "doc.unit" and d.get("level") == 1:
            headings[path] += 1
        if kind == "doc.mention" and d.get("status") == "ambiguous" and d.get("origin") != "code":
            group = d["candidates"]
            files = [path]
            if id(group) not in included:
                files.extend(group)
                included.add(id(group))
            leads["CLS-03"].append((f"{label} {d['name']}", files))
        if not target:
            continue
        pair = [path, target, *anchors]
        label += f" -> {target}:{d.get('target_line', 1)}"
        if kind == "doc.link" and d["role"] == "embed" and target in ctx.docs and not d.get("fragment"):
            leads["CMP-03"].append((label, pair))
        if kind == "doc.candidate" or (kind == "doc.relation" and d["role"] == "conflict"
                                        and d["status"] == "confirmed"):
            leads["CMP-06"].append((f"{label} {d['status']} {d['role']}: {d['subject']}", pair))
        if kind == "doc.relation":
            if d["status"] == "stale":
                hint = " possible move: " + ", ".join(moves) if moves else ""
                if d["role"] == "scope":
                    hint += " scope: " + d["partition"]
                leads["BND-05"].append((f"{label} {d['subject']}{hint}", pair + moves))
            elif d["role"] == "sync":
                leads["DEC-04"].append((f"{label} {d['subject']}", pair))
    for path, count in headings.items():
        if count > 1:
            leads["CMP-01"].append((f"{path}: {count} top-level headings", [path]))
    for e in ctx.i.graph.deps:
        if (e.src in ctx.docs and e.dst not in ctx.docs and
                (selected is None or e.src in selected or e.dst in selected)):
            leads["DEP-06"].append((f"{e.src}:{e.line} -> {e.dst}", [e.src, e.dst]))
    return leads


def _review(ctx, row, leads, pure):
    rid = row["id"]
    title, ask = _QUESTIONS[rid]
    if not leads:
        if pure:
            row = ctx.rule(rid, "measure", "info", f"{title}: no candidates in scope")
        return row, {"basis": "unavailable", "detail": title, "count": 0}
    old = ctx.evidence[rid]
    files = {p for _, endpoints in leads for p in endpoints if p in ctx.i.graph.files}
    evidence = [text for text, _ in leads]
    # A journal edit can turn a comparison candidate into an explicit conflict while
    # all the referenced files remain byte-identical. Bind reviews to the actual leads.
    signature = hashlib.sha256(repr(sorted(evidence)).encode()).hexdigest()
    summary = f"{title}: {len(leads)} for review"
    status = "review"
    if not pure:
        if row["status"] in ("fail", "warn"):
            status = row["status"]
        if row.get("ask"):
            ask = row["ask"] + " " + ask
        evidence = old.lines + evidence
        files.update(old.files)
        summary = row["summary"] + ". " + summary
    row = ctx.rule(rid, "semantic", status, summary, evidence, ask, row.get("metrics") if not pure else None,
                   files=files, components=old.components, pairs=old.pairs)
    return row, {"basis": "review", "detail": title, "count": len(leads), "signature": signature}


def apply(ctx, rows):
    """Keep code verdicts in mixed projects. Missing prerequisites are never a documentation pass."""
    pure = ctx.docs == ctx.i.graph.files
    leads = _leads(ctx)
    if not ctx.docs:
        # An orphaned judgement needs review without turning a code repository
        # into a documentation-only project or replacing other code verdicts.
        for n, row in enumerate(rows):
            if row["id"] == "BND-05" and leads["BND-05"]:
                row, basis = _review(ctx, row, leads["BND-05"], False)
                rows[n] = {**row, "arch4docs": basis}
        return
    public = any(c.public for c in ctx.cfg.components)
    edges = [d for d in ctx.i.graph.deps if d.src in ctx.docs or d.dst in ctx.docs]
    owners = {ctx.comp_name(f) for f in ctx.docs if ctx.comp_name(f)}
    connectors = sum(ctx.comp_name(e.src) != ctx.comp_name(e.dst) for e in edges)
    pairs = sum(a in ctx.docs or b in ctx.docs for a, b, _, _ in ctx.coupling.pairs)
    observed = {"documents": len(ctx.docs), "components": len(owners)}
    dependencies = {"edges": len(edges), "cross_component": connectors}
    history = {"co_changing_pairs": pairs, "components_with_commits": len(owners.intersection(ctx.i.change_rate))}
    unknown = {
        "CMP-04": "External reuse and release obligations require a publication contract",
    }
    if not public:
        unknown.update({r: "No public entry declared" for r in ("DEP-08", "STR-02")})
    if not ctx.i.history_available:
        unknown.update({r: "Git history unavailable" for r in ("CMP-02", "DEC-03")})
    if not connectors:
        unknown["MET-01"] = "No measured cross-component instability"
    if not edges:
        unknown.update({r: "No established document dependencies" for r in ("DEP-01", "DEP-09")})
    elif not all(ctx.layer(e.src) not in (None, "unclassified") and ctx.layer(e.dst) not in (None, "unclassified")
                 for e in edges):
        unknown["DEP-01"] = "Document dependency endpoints need layer review"
    for n, row in enumerate(rows):
        rid = row["id"]
        if rid in _CODE_ONLY:
            rule = {"basis": "n/a", "detail": _CODE_ONLY[rid]}
            if pure:
                row = ctx.rule(rid, row["kind"], "n/a", _CODE_ONLY[rid])
        elif rid in unknown:
            rule = {"basis": "unavailable", "detail": unknown[rid]}
            if pure and (rid == "CMP-04" or row["status"] == "pass"):
                row = ctx.rule(rid, "measure", "info", unknown[rid], metrics=row.get("metrics"))
        elif rid in _QUESTIONS:
            row, rule = _review(ctx, row, leads[rid], pure)
        else:
            rule = {"basis": "shared", "detail": _SHARED[rid]}
            if rid in ("CMP-02", "DEC-03"):
                rule["counts"] = history
            elif rid.startswith("DEP-") or rid in ("MET-01", "STR-02", "TST-01"):
                rule["counts"] = dependencies
            else:
                rule["counts"] = observed
        row["arch4docs"] = rule
        rows[n] = row
