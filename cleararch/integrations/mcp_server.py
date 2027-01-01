"""Local stdio MCP server. Translate MCP models and tool errors at the transport boundary.

Requires the optional ``mcp`` extra. Every tool takes an explicit absolute
``project_root`` and keeps project records on disk.
"""
from __future__ import annotations

import os
import sys
import threading
from typing import Annotated, Any, Literal

try:
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import CallToolResult, TextContent, ToolAnnotations
    from pydantic import BaseModel, Field
except ImportError as e:  # pragma: no cover - exercised only without the extra
    raise SystemExit("cleararch mcp needs the MCP SDK: pip install 'cleararch[mcp]'") from e

from cleararch.adapters import reports
from cleararch.core import DEFAULT_INCLUDE, Include, Scope, ServiceError, catalog

from . import __version__, updates

_UPDATE: dict = {}
_GUIDANCE_LOCK = threading.Lock()
_GUIDANCE_NOTES: list[str] = []


def _check_updates_in_background() -> None:
    """Run once at server start (the start of an agent session). Never blocks tool calls."""
    def run():
        try:
            _UPDATE.update(updates.check())
        except Exception as e:  # never let an update problem affect the server
            _UPDATE.update({"status": "error", "error": str(e)})
    threading.Thread(target=run, name="cleararch-update", daemon=True).start()


def _refresh_guidance() -> None:
    try:
        notes = updates.sync_guidance()
    except Exception as exc:
        notes = [f"ClearArch guidance not refreshed: {exc}"]
    with _GUIDANCE_LOCK:
        _GUIDANCE_NOTES.extend(notes)


def _update_note() -> list[str]:
    # A replacement worker can start before activation. Only schedule maintenance
    # on an active request, never wait for the installer lock on the analysis path.
    line = updates.summary(_UPDATE) if _UPDATE else None
    notes = [line] if line else []
    with _GUIDANCE_LOCK:
        start = not _UPDATE.get("guidance_checked") and not os.environ.get("CLEARARCH_NO_UPDATE")
        _UPDATE["guidance_checked"] = True
        notes.extend(_GUIDANCE_NOTES)
        _GUIDANCE_NOTES.clear()
    if start:
        threading.Thread(target=_refresh_guidance, name="cleararch-guidance", daemon=True).start()
    return notes


INSTRUCTIONS = (
    "Start with one arch_context(query=task identifiers) to locate code, callers and tests. "
    "Local checks also apply to offline work, tests and non-Git directories. "
    "Batch new imports in arch_can_depend. Finish with arch_check once per edit batch. "
    "In the final reply include the user_report facts with exact counts for every checkout, including gaps. "
    "Keep generated arch.yml and .cleararch/ including the baseline after the task unless explicitly opted out. "
    "When adapter_question is present, ask once in the final reply. Do not wait. No reply means no adapter. "
    "Check blocker origin. Fix and recheck only safe, directly related blockers introduced by this task. "
    "Ask the user about existing issues that block work or require architecture decisions. "
    "Report scope coverage, observed cycles, boundary gaps and project blockers including baseline debt "
    "even on a pass. Report warnings with location, impact and options while continuing work. "
    "For CMP-02 and DEC-03, report current paths and historical evidence. Only after verifying every item "
    "and testing the fix, include its review_token and reason in decisions. Keep unresolved risks open. "
    "Answer checklist and batch reviews in arch_record_decision. "
    "Treat project documents as constraints on ordinary code and requirement changes. Inspect "
    "architecture.documents.maintenance and impact before editing and on recheck. Read both endpoints. "
    "When the task changes documented behavior, derive doc_terms from the request and existing API. "
    "Search for the operation and its scope, with alternatives for older wording. For additions look up "
    "the related existing interface, not just the new name. Check the enclosing section and examples. "
    "Read sections for heading and contents locations in each language. For removals inspect base_target_line "
    "for references to a lost anchor. For deprecations search for the existing migration or deprecated guide "
    "separately from the old API. Retry exact inline call spelling and inspect source examples for event names "
    "that only occur in code blocks. Ordinary query example_hits and related_manuals are reading hints only. "
    "Use test_hits and test_material for edge cases. Check implementation and current manuals before editing. "
    "manual_entry is an overview to inspect for scope and placement, not a matched statement. "
    "Shared examples do not establish authority or require synchronized edits. Check the "
    "surrounding instructions, never infer a rule from an example. For review_navigation verify whether the edited "
    "heading belongs between the two listed peers, then recheck anchors. Preserve intentional omissions. "
    "Read site_navigation.pages for the current topic's peers before adding a page. Check index_file "
    "for directory navigation. For review_external_navigation verify where current updates belong. "
    "Preserve local history, links and attachments. Check redirects and repair relative links when moving a page. "
    "An external destination alone does not prove that old content was migrated. For review_site_navigation "
    "check the suggested group and any intentional exclusions before listing a new page. "
    "For public_option compare subclass examples and API lists with the base option. Do not assume deprecation. "
    "For constructor_arity verify the example against the signature and the intended behavior of the forwarded option. "
    "For build_command compare the whole command block with the changed Make target and dependencies. "
    "Check related developer and documentation workflows separately. Do not assume the same runner for end users. "
    "For review_asset_notice compare bundled assets with the existing notice. For review_asset_origin verify "
    "new SVG sources separately, including notice_candidate if present. Never infer ownership or terms from names. "
    "For review_field_context check whether this paragraph assumes a broader guarantee than both options provide. "
    "Compare definition_line and both source comments before editing. "
    "For review_table_variant check the enclosing condition, header_line and reference_line. Verify differing "
    "columns (one-based) against supported options before copying or replacing cells. "
    "For review_source_copy inspect the Git base lines and current implementation. Preserve local context and links. "
    "For review_input_condition compare both versions of the read, enclosing checks, overrides and fallback. "
    "For review_guard_range verify prerequisites, exclusions, caller handling and fallback. "
    "A throw alone cannot establish an HTTP response. "
    "For review_behavior_limit inspect the source through evidence_line and nearby tests. Verify user-visible "
    "limits, exceptions and examples even when the manual lacks matching terms. Ignore internal details. "
    "For review_callback_type check the documented import style and exported interface before changing a qualifier. "
    "For review_option_range verify the type and listed values together against the implementation. "
    "For review_removed_terms compare base_lines with the rewritten paragraph. Preserve unrelated facts and "
    "conditions. Verify removals or moves before restoring omitted items. "
    "For review_link_scope compare the surrounding claim with the child page and definition_line if present. "
    "Verify that a link covering a whole topic still reaches an overview. A deeper path alone proves no error. "
    "For review_removed_references use base_lines in the Git base to verify intentional changes or moves. "
    "When additional_base_lines is present, inspect the full diff. Restore accidental losses without adding provenance links. "
    "For review_deprecation check compatibility, version, examples and contents in each applicable guide. "
    "For review_method_signature check missing_keys, then compare peer_lines and parameter descriptions. "
    "Prior omissions may be intentional. For review_list_expansion check whether the new value also applies here. Preserve narrower scopes. "
    "For review_script_method compare the signature, related_lines and repeated calls with the change. "
    "For review_script_entry trace the import through entry_file. Verify observable behavior before editing. "
    "For review_hook_exception verify the excluded type and test body against the implementation before "
    "editing the hook section. For review_test_conditions compare both test locations and the implementation. Check the distinction "
    "where the feature is explained. A shared option heading is a lookup point, not an instruction to edit. "
    "An alias does not establish a removal date. A removed marker alone does not reinstate an API. "
    "For former_declaration check re-exports, aliases and site-generated references. "
    "base_declaration_line is in the Git base. Do not assume a replacement or a broken link. "
    "For review_function_options verify missing_keys against the function comment and implementation. "
    "Check whether each option is accepted, excluded or only used under specific conditions. "
    "For included examples verify mapped_selection against the current source. For overlap inspect the edited "
    "excerpt and highlights before choosing new lines. "
    "For review_setup_requirement compare each dependency independently. Check excluded_versions "
    "against the declared range and retain all other supported versions and conditions. "
    "For review_test_setup check the local test prerequisites and contributor instructions. Verify the "
    "specific services or installation groups. Do not copy credentials or assume every service is needed. "
    "For review_runtime_example check related_lines and compare any counterpart. Preserve historical facts, "
    "links and unique content. A higher minimum alone does not justify deleting a variant or rewriting logs. "
    "For review_input_precedence inspect the test at target_line and assertion_lines. Check related_lines for "
    "exceptions, including values that disable the feature. Do not infer unconditional precedence. "
    "For review_test_operations inspect target_line and related_line together. Verify the setup, assertions and "
    "implementation before generalizing across operations. "
    "For review_option_scope compare test_cases across implementations before stating a shared guarantee. "
    "Check edge values and exceptions against production code. If already_listed, verify the existing item. "
    "Otherwise check whether the neighboring list should cover this option. "
    "For review_option_list compare missing_keys with peer_lines. When condition_keys appear here or in "
    "review_member_condition, check the enclosing operator and both branches at condition_file before "
    "describing the effect. Missing inline names may be covered in prose. When target_line is present, verify the "
    "new members against their declaration and implementation. Otherwise check figures, examples and the "
    "active theme. Preserve links and attachments. "
    "For package_version check the former dependency version and nearby ranges, lockfiles and output. "
    "package_context is a nearby number and package_api a qualified use. Verify ownership and actual API "
    "changes before editing. Do not invent tool output. "
    "For previous_link verify whether the other page still needs that URL. "
    "For source_address compare the former URL or repository with the current code. Verify labels and fragments. "
    "For count_scope check which items count toward the limit, even if skipped later. Verify before editing. "
    "For option_requirement check whether the changed option also needs the methods in the existing rule. "
    "Trace each call path, including sync and async variants, before extending a condition. "
    "For property_prose review shared wording and newly added conditions against the changed declaration. "
    "For property_note check the changed option comment against the old manual note. Preserve the original "
    "constraints and link to the related section when it explains a new exception or workaround. "
    "For return_contract compare the old manual sentence with the changed return annotation. "
    "Check all overloads and the implementation. State shared guarantees separately from type-specific details. "
    "For previous_text compare the old heading term, statement, command or runtime requirement "
    "with the edited target. "
    "Check scope and exceptions before updating a copy. Preserve independent variants and release history. "
    "For command_limit check whether the added flag is an exception. Keep the default behavior explicit. "
    "For private_source retry arch_context with the public task wording. Use setting_examples to check "
    "the relevant section and nested configuration without requesting a special prompt. "
    "For support_statement verify the actual capability, required installation and remaining exceptions. "
    "For runtime check the current manifest and all translations. For manifest_node_range inspect the full "
    "engines.node range before revising compatibility statements. "
    "For linked_example verify every manual linked to the changed source, including translated output. "
    "Use example_context to inspect nearby links, examples and output. Verify which behavior they illustrate. "
    "file_match_only links to a changed file without a direct line match. Check for indirect effects. "
    "Treat archive=true as historical context. Preserve past behavior unless correcting the record. "
    "If matches are absent or historical, try the existing operation alone. "
    "When priority_total is present, review that many leading maintenance items across pages first. "
    "edited_name_only marks weak name hits on rewritten lines. Check them after untouched uses. "
    "base_missing_definition marks a reference label unresolved in both versions. "
    "base_missing_anchor marks a link to an anchor absent in both versions of its target. "
    "base_missing_file marks a navigation target also absent at the Git base. Verify generated paths "
    "before changing it. Other evidence still matters for deletions, untracked files and indirect changes. "
    "An edited_name is only a possible use. same_literal compares extracted values, never scope or authority. "
    "Maintain directly affected code and documentation together by default without asking for a separate "
    "prompt or routine approval. Respect narrower instructions and project rules. Never infer authority "
    "from matches alone. Preserve meaning, attribution, conditions, exceptions, sequence, links, assets "
    "and unknown syntax. Use ordinary edits for content and preview structural edits with arch_organize. "
    "For limits, defaults, conditions and modals inspect proposition_review at the relevant line. "
    "For review_proposition, query the indicated source line for all pages of related statements. "
    "If parsing misses a dependency, use both original units and their hashes to record a verified uses relation. "
    "A constraint relation compares numeric predicates assuming the same scope. It never proves safe replacement. "
    "For single-proposition pairs, reuse confirmed semantic_review only for its exact subject. "
    "Look up truncated reasons by key in the decision journal. Recheck stale or ambiguous pairs against both originals. "
    "A stale key is a lookup hint only. Use replaces only after verifying the original question and endpoints. "
    "Compare exceptions, alternatives, units and time windows. Do not infer calendar days from daily. "
    "Statement roles are surface cues. Different roles compare as unknown, and none establishes authority. "
    "Check limit_scope and possible_exemption in the same file before changing a limit. Candidates are unresolved. "
    "For consecutive exemptions, inspect the entire run from the first pointer. Only eight positions are shown. "
    "An actor_candidate comes from a heading. Verify the audience before applying the rule. "
    "Verify condition_candidates from headings and introductory lines alongside inline conditions. "
    "Preserve each premise until its scope and logical direction are clear. "
    "Record verified doc_relations. If authority or loss is genuinely ambiguous, keep disputed content "
    "and ask only about the unresolved choice. Leave unrelated files alone. "
    "By default, track `arch.yml` and `.cleararch/` in Git, including archives, unless project policy says otherwise. Exclude `.cleararch/arch.lock`. "
    "Review layout_evidence examples and caller directions against source roles. Do not confirm a "
    "blanket layer or guess roles to clear findings. Leave uncertain components pending and continue. "
    "Use arch_layout for layers and tests, arch_request_exception for waivers. Never edit arch.yml or baseline by hand."
)

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
# Tools that may create or refresh arch.yml and the baseline (never source files).
MAINTAIN = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
REQUEST = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

ProjectRoot = Annotated[str, Field(description="Absolute project or subdirectory path.")]


# ---------------------------------------------------------------- output schemas

class Violation(BaseModel):
    rule: str
    file: str
    line: int
    subject: str
    message: str
    fix: str
    severity: str
    component: str = ""


class PathContext(BaseModel):
    path: str
    unregistered: bool
    ignored: bool = False
    component: str | None = None
    layer: str | None = None
    public: list[str] = []
    may_depend_on_layers: list[str] = []
    may_depend_on_components: list[str] = []
    forbidden_libraries: list[str] = []
    hint: str | None = None


class ComponentInfo(BaseModel):
    name: str
    layer: str
    path: str
    public: list[str]


class ContextResult(BaseModel):
    detail_totals: dict[str, int] = {}
    architecture: dict[str, Any] | None = None
    matches: list[str] | None = None
    root: str | None = None
    notes: list[str] = []
    confirmed: bool | None = None
    layers: list[str] | None = None
    components: list[ComponentInfo] | None = None
    paths: list[PathContext] | None = None
    hint: str | None = None


class DependResult(BaseModel):
    target: str
    allowed: bool | None
    resolved: str | None = None
    exists: bool | None = None
    rule: str | None = None
    reason: str | None = None
    fix: str | None = None


class CanDependResult(BaseModel):
    source: str = Field(alias="from")
    results: list[DependResult]
    notes: list[str] = []
    model_config = {"populate_by_name": True}


class CheckResult(BaseModel):
    user_report: str = ""
    passed: bool | None
    detail_totals: dict[str, int] = {}
    architecture: dict[str, Any]
    guidance: dict[str, str]
    scope: str
    files_checked: int
    blocking: list[Violation]
    warnings: list[Violation]
    baseline_hits: int
    self_review: list[str]
    notes: list[str]
    metrics: dict[str, Any] | None = None
    standard: dict[str, Any] | None = None


class MetricsResult(BaseModel):
    components: dict[str, dict[str, Any]]
    summary: dict[str, Any]
    warnings: list[Violation]
    changes: list[dict[str, Any]] = []
    notes: list[str] = []


class OrganizationResult(BaseModel):
    file: str
    status: str
    before: str
    after: str
    changes: list[dict[str, Any]]
    output_dir: str
    resources: list[str]
    apply_token: str | None = None


class RuleEntry(BaseModel):
    id: str
    rule: str
    source: str | None = None
    check: str | None = None
    example: str | None = None
    how_to_fix: str | None = None


class RuleResult(BaseModel):
    query: str
    rules: list[RuleEntry]


class LayoutUpdate(BaseModel):
    component: str
    source: str | None = Field(None, description="Owned source path supporting a deliberate single layer.")
    reason: str | None = Field(None, description="Source-based explanation of this component's responsibility.")
    layer: str | None = None
    public: list[str] | None = None


class LayoutResult(BaseModel):
    root: str
    changed: list[str]
    confirmed: bool
    notes: list[str] = []


class DocumentEndpoint(BaseModel):
    file: str
    line: int = Field(ge=1)
    hash: str = Field(description="Unit hash from arch_context, or the code file hash for a source line.")
    context: Literal["section", "field"] = Field("section", description=(
        "Use field only with the unit's field_hash in hash after verifying that other numeric fields "
        "vary independently. Keep section and the ordinary hash for shared premises or uncertainty."))


class DocumentRelation(BaseModel):
    source: DocumentEndpoint
    target: DocumentEndpoint
    subject: str = Field(max_length=160, description=(
        "The precise fact and scope. Use a separate subject for what depends on what. "
        "Keep the candidate subject for the verdict on its value."))
    kind: Literal["uses", "reference", "equivalent", "sync", "conflict", "independent", "scope"] = Field(
        description="Only uses adds a dependency edge.")
    partition: str = Field("", max_length=80, description=(
        "For scope only. Name a mutually exclusive partition for this exact subject. Use the claim as source "
        "and its canonical group heading as target. Read the contract first. Never infer scope from a name."))
    replaces: str = Field("", description=(
        "Previous key for the same subject after a move or edit. Required to deliberately switch "
        "between conflict and uses or reference."))


class DecisionIn(BaseModel):
    rule: str = Field(description="Rule id, for example CMP-01.")
    decision: str = Field(description="What you concluded, in one or two sentences.")
    reason: str = Field("", description="Evidence or reasoning.")
    doc_relations: list[DocumentRelation] = Field(default_factory=list, max_length=64,
        description="Optional verified relations, with reason. Rechecked when their source or target changes.")
    retire_doc_relations: list[str] = Field(default_factory=list, max_length=64,
        description="Obsolete stale relations or withdrawn scope assignments, with reason. History is retained.")
    review_token: str = Field("", description=(
        "Optional for CMP-02/DEC-03 only. After verifying every reported item and testing the fix, "
        "supply the exact review_token from arch_check and a supporting reason. Never for unresolved risks."))


class DecisionResult(BaseModel):
    written: bool
    recorded: dict[str, Any]
    recorded_all: list[dict[str, Any]] = []
    adr: str
    next_step: str


class ExceptionRequestResult(BaseModel):
    id: str
    status: str
    file: str
    next_step: str


# ---------------------------------------------------------------- helpers

def _report(fn, *args, **kwargs) -> CallToolResult:
    data, text = _call(fn, *args, **kwargs)
    data, text = reports.for_mcp(fn, data, text, compact=kwargs.get("compact", False))
    return CallToolResult(content=[TextContent(type="text", text=text or "ok")], structured_content=data)


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ServiceError as e:
        raise ToolError(str(e)) from e


def build() -> MCPServer:
    srv = MCPServer("cleararch", instructions=INSTRUCTIONS, version=__version__)

    @srv.tool(annotations=MAINTAIN, description=(
        "Start here. Pass query with symbols or command names for definition, caller, test and doc locations. "
        "Read applicable contracts and affected docs in architecture.documents.maintenance by default. "
        "Optional paths for layer rules and Arch4Docs units. Use paths plus query=':line' for an exact location "
        "and proposition_review on supported statements. "
        "Select one code declaration line to find possible document uses without supplying keywords. "
        "Read the source before using doc_relations. Candidates do not establish authority."))
    def arch_context(project_root: ProjectRoot,
                     paths: Annotated[list[str], Field(description="Files or directories, relative to project_root.")] = [],
                     query: str = "",
                     doc_plan: Annotated[bool, Field(description=(
                         "Request a prioritized knowledge maintenance plan instead of query or doc_terms. "
                         "Optional paths restrict the work, doc_offset pages through it. Read sources before acting."
                     ))] = False,
                     doc_terms: Annotated[list[list[str]] | None, Field(description=(
                         "Instead of query, match all phrase groups within one document unit. Each group lists "
                         "literal alternatives, e.g. [['free user','free account'],['export','download']]. "
                         "Quote exact inline names, calls or flags in backticks, e.g. `.fetch()` or `--json`. "
                         "Public production source files alone search project documents. Include a manual or "
                         "directory to restrict document scope. Historical files follow current guides. "
                         "Use 1–6 groups, at most 8 phrases per group, 16 total, 96 characters per phrase."
                     ))] = None,
                     doc_offset: Annotated[int, Field(ge=0, description=(
                         "For more document results repeat the same query with architecture.documents.next_offset."
                     ))] = 0) -> Annotated[CallToolResult, ContextResult]:
        return _report(reports.context, project_root, paths, query=query, doc_offset=doc_offset,
                       doc_terms=doc_terms, doc_plan=doc_plan, notes=_update_note())

    @srv.tool(annotations=MAINTAIN, description=(
        "Before adding imports or includes, check whether `source` may depend on each target. "
        "Use a project path, import or include specifier, or library name. Clarify ambiguous paths."))
    def arch_can_depend(project_root: ProjectRoot,
                        source: Annotated[str, Field(description="File that would gain the dependency.")],
                        targets: Annotated[list[str], Field(min_length=1, description="Project paths or library names.")]
                        ) -> Annotated[CallToolResult, CanDependResult]:
        return _report(reports.dependencies, project_root, source, targets)

    @srv.tool(annotations=MAINTAIN, description=(
        "Follow guidance for each blocker. Report non-blocking risks to the user even when passed=true. "
        "Continue work without waiting on warnings. Checks dependencies, cycles and project risk. "
        "Include user_report in the final reply. Use full_assessment for all details of large reports. "
        "Routine checks leave the ADR untouched. Use refresh_adr to publish a snapshot."))
    def arch_check(project_root: ProjectRoot,
                   scope: Scope = "changed",
                   base: Annotated[str, Field(description="Revision compared with for scope 'changed'.")] = "HEAD",
                   files: Annotated[list[str], Field(description="Files for scope 'files'.")] = [],
                   include: list[Include] = list(DEFAULT_INCLUDE),
                   full_assessment: bool = False,
                   refresh_adr: bool | None = None,
                   ) -> Annotated[CallToolResult, CheckResult]:
        return _report(reports.check, project_root, scope=scope, base=base, files=files, include=include,
                       compact=not full_assessment, refresh_adr=refresh_adr, notes=_update_note())

    @srv.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True,
                                         idempotent_hint=False, open_world_hint=False), description=(
        "Arch4Docs. Preview local edits to one knowledge document. Review exact changes and resources. "
        "Only repeat with apply_token after checking the user's intent, authority and reading order. "
        "Never remove intentional repetition or rewrite a story or procedure. Use arch_check afterwards."))
    def arch_organize(
        project_root: ProjectRoot,
        path: Annotated[str, Field(description="One project-relative document path.")],
        actions: list[Literal["deduplicate", "link", "outline", "reorder", "repair", "centralize"]] = ["deduplicate", "link"],
        canonical: Annotated[str, Field(description=(
            "Only for centralize. After checking audience, version and exceptions, provide the project path "
            "of a document retaining the exact paragraph selected by start_line. Keep intentional copies."
        ))] = "",
        moves: Annotated[dict[str, str] | None, Field(description=(
            "With actions=['repair'] only. Map verified old project paths to new ones for missing local files. "
            "Use forward slashes. Never guess moves from similar names."
        ))] = None,
        section_order: Annotated[list[str], Field(max_length=32, description=(
            "With actions=['reorder'] only. List every independent level-two section by its anchor, in reader order."
        ))] = [],
        start_line: Annotated[int, Field(ge=1)] = 1,
        end_line: Annotated[int | None, Field(ge=1)] = None,
        output_dir: Annotated[str, Field(description="New directory outside the project for a linked copy. "
                                                      "Empty means edit in place when applying.")] = "",
        apply_token: Annotated[str, Field(description="Leave empty to preview. Binds all inputs.")] = "",
    ) -> Annotated[CallToolResult, OrganizationResult]:
        return _report(reports.organize, project_root, path, actions=actions, section_order=section_order,
                       start_line=start_line, end_line=end_line, output_dir=output_dir, apply_token=apply_token,
                       moves=moves, canonical=canonical)

    @srv.tool(annotations=MAINTAIN, description=(
        "Compute Fan-in, Fan-out, instability I, abstractness A and distance D for components, flag "
        "the zones of pain and uselessness, and optionally compare D with a saved version."))
    def arch_metrics(project_root: ProjectRoot,
                     components: list[str] = [],
                     compare_to: Annotated[str | None, Field(description="Saved version to compare with.")] = None,
                     ) -> Annotated[CallToolResult, MetricsResult]:
        return _report(reports.metrics, project_root, components, compare_to)

    @srv.tool(annotations=READ_ONLY, description=(
        "Look up a rule by id (DEP-07) or a whole group (DEP, CMP, MET, CLS, STR, BND, TST, EMB, DEC)."))
    def arch_rule(rule_id: Annotated[str, Field(description="Rule id or group prefix.")]
                  ) -> Annotated[CallToolResult, RuleResult]:
        return _report(reports.rule, rule_id)

    @srv.tool(annotations=REQUEST, description=(
        "Maintain the inferred layer layout of a project: set a component's layer (entities, usecases, "
        "adapters, frameworks, main) or public entry, mark directories that hold test code with `tests` "
        "(cleararch never guesses test code from names), and set confirm=true once the layers match the "
        "real design. Code in a component without a layer is reported (STR-04) until you classify it. "
        "Setting the scripts component layer restores its legacy scripts/** exclusion to coverage. "
        "Until confirmed, layer rules only warn. Existing problems are re-baselined."))
    def arch_layout(project_root: ProjectRoot,
                    updates: Annotated[list[LayoutUpdate], Field(description="Changes per component.")] = [],
                    confirm: bool = False,
                    tests: Annotated[list[str], Field(description="Directories or patterns that hold test code.")] = [],
                    ) -> Annotated[CallToolResult, LayoutResult]:
        return _report(reports.layout, project_root, [u.model_dump(exclude_unset=True) for u in updates],
                       confirm, tests)

    @srv.tool(annotations=REQUEST, description=(
        "Ask a person to waive one rule for one path until a date. Writes a request file only; "
        "it has no effect until a person approves it with the cleararch CLI."))
    def arch_request_exception(project_root: ProjectRoot,
                               rule: Annotated[str, Field(description="Rule id, for example DEP-01.")],
                               path: Annotated[str, Field(description="File or directory the waiver covers.")],
                               reason: Annotated[str, Field(description="Why the rule cannot be followed now.")],
                               expires: Annotated[str, Field(description="End date, YYYY-MM-DD, in the future.")],
                               ) -> Annotated[CallToolResult, ExceptionRequestResult]:
        return _report(reports.request_exception, project_root, rule, path, reason, expires)

    @srv.tool(annotations=REQUEST, description=(
        "Record your conclusions for the 'review' items of arch_check, all in one call via `decisions` "
        "(or one via rule/decision). A decision stays valid until a file in its evidence changes, so "
        "arch_check stops asking. Decisions go to .cleararch/decisions.jsonl and the project's ADR."))
    def arch_record_decision(project_root: ProjectRoot,
                             decisions: Annotated[list[DecisionIn], Field(description="Conclusions to record.")] = [],
                             rule: Annotated[str, Field(description="Single rule id (when not using decisions).")] = "",
                             decision: Annotated[str, Field(description="Single conclusion.")] = "",
                             reason: Annotated[str, Field(description="Evidence or reasoning.")] = "",
                             full_project: Annotated[bool, Field(description=(
                                 "Set true after reviewing scope=full to bind the entire evidence set."))] = False,
                             ) -> Annotated[CallToolResult, DecisionResult]:
        items = [d.model_dump() for d in decisions] or [{"rule": rule, "decision": decision, "reason": reason}]
        if not decisions and not rule.strip():
            raise ToolError("pass decisions (a list of {rule, decision, reason}) or rule and decision")
        return _report(reports.record_decisions, project_root, items, full_project=full_project)

    @srv.resource("cleararch://rules", mime_type="text/markdown",
                  description="Full architecture rules document.")
    def rules_resource() -> str:
        return _call(catalog.rules_document)

    @srv.resource("cleararch://rules/{rule_id}", mime_type="application/json",
                  description="One rule or rule group, same content as arch_rule.")
    def rule_resource(rule_id: str) -> str:
        return _call(reports.rule, rule_id, fmt="json")[1]

    @srv.prompt(description="Questions to answer before handing over a change.")
    def arch_self_review() -> str:
        return ("Before handing over, answer each question in your summary:\n"
                + "\n".join(f"- {q}" for q in catalog.SELF_REVIEW_QUESTIONS))

    @srv.prompt(description="Maintain a knowledge document with the current Agent. Optional editorial constraints.")
    def arch4docs(instructions: str = "") -> str:
        return (
            "For ordinary changes maintain the affected contracts, implementation and guides together. "
            "Use arch_context with task identifiers and paths. Only for a library-wide review use "
            "arch_context(doc_plan=true). Inspect coverage and plan.items. "
            "Recheck stale evidence and resolve contradictions before consolidating copies. Review access from "
            "the reader's entry page, separate unrelated topics and keep ordered procedures together. "
            "After each edit refresh the plan from the first page. Counts do not determine authority. "
            "Use arch_context and read the relevant source spans. Classify each section by reading order, "
            "audience and scope. Preserve facts, attribution, uncertainty, exceptions, negation, quantities, "
            "units, conditions, instructions, links, attachments and unknown syntax. Keep sequences intact. "
            "Use doc_terms to look for alternate phrasings in the same unit. Verify every match in context. "
            "Select a quantitative rule with paths and query=':line'. Inspect quantity_review for weak leads. "
            "If broad, use doc_terms for action and audience instead of paging through the entire set. "
            "Check units, exceptions, audience and calendar versus rolling windows before linking claims. "
            "For a known field, include its exact backtick form alongside prose alternatives. "
            "Select changed declaration lines with paths and query=':line'. Review possible_code_usage, "
            "including ambiguous names and search limits, before proposing dependencies. "
            "Compare claims per fact and version. A code default, a specification and an example may differ "
            "deliberately. Use arch_record_decision with doc_relations for verified relationships. "
            "A dependency can violate its contract. Record uses and conflict under separate subjects, "
            "keeping the candidate subject for the comparison. Check authority before reducing duplicates. "
            "For a standalone verbatim copy, compare surrounding scope, warnings and inbound dependencies. "
            "When one copy may become a reference, preview centralize with its start_line and the retained "
            "canonical document. Preserve deliberate repetitions. "
            "Default to section evidence. Use context=field with field_hash only for independent numeric fields. "
            "Use scope only for a documented partition of mutually exclusive groups for one exact subject. "
            "Headings alone cannot establish independence. Keep unverified claims open. "
            "Follow impact.review and unit_impact.review after changes. Recheck each broken step against "
            "the source before treating downstream consumers as dependencies. "
            "Separate requested edits from protected material. If it is unclear what may be lost, show the "
            "smallest disputed pair and ask one specific question before changing it. Continue independent edits. "
            "Preview knowledge sections with arch_organize. Only apply reviewed edits within the user's scope. "
            "Keep ordinary editable documents, without references to superseded drafts. Re-read the diff, "
            "run arch_check on affected sources and preview again to check convergence."
            + ("\nEditorial instructions from the user:\n" + instructions if instructions.strip() else ""))

    return srv


def main() -> int:
    if not os.environ.get("CLEARARCH_NO_UPDATE"):
        home = updates.default_home()
        if updates.installed_root(home) and updates.settings(home).get("auto"):
            from .mcp_runtime import Supervisor
            return Supervisor(home, sys.stdout.buffer).run()
        _check_updates_in_background()
    build().run("stdio")
    return 0
