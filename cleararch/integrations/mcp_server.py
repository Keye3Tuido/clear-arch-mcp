"""Local stdio MCP server. Translate MCP models and tool errors at the transport boundary.

Requires the optional ``mcp`` extra. Every tool takes an explicit absolute
``project_root`` and keeps project records on disk.
"""
from __future__ import annotations

import os
import sys
import threading
from typing import Annotated, Any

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
    "even on a pass. List each warning with a title, summary, location, impact and options while continuing work. Never give counts alone. "
    "For CMP-02 and DEC-03, report current paths and historical evidence. For BND-01, inspect each boundary file. Only after verifying every item "
    "and testing the fix, include its review_token and reason in decisions. Keep unresolved risks open. "
    "Answer checklist and batch reviews in arch_record_decision. "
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
    alert_list: list[str] = []
    components: dict[str, dict[str, Any]]
    summary: dict[str, Any]
    warnings: list[Violation]
    changes: list[dict[str, Any]] = []
    notes: list[str] = []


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


class DecisionIn(BaseModel):
    rule: str = Field(description="Rule id, for example CMP-01.")
    decision: str = Field(description="What you concluded, in one or two sentences.")
    reason: str = Field("", description="Evidence or reasoning.")
    review_token: str = Field("", description=(
        "Optional for CMP-02/DEC-03/BND-01 only. After verifying every reported item and testing the fix, "
        "supply the exact review_token from arch_check and a supporting reason. Never for unresolved risks."))


class DecisionResult(BaseModel):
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
        "Optional paths for layer rules."))
    def arch_context(project_root: ProjectRoot,
                     paths: Annotated[list[str], Field(description="Files or directories, relative to project_root.")] = [],
                     query: str = "") -> Annotated[CallToolResult, ContextResult]:
        return _report(reports.context, project_root, paths, query=query, notes=_update_note())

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
        "List each warning from user_report with a title and summary in the final reply. Use full_assessment for all details of large reports. "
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
                       fmt="mcp", compact=not full_assessment, refresh_adr=refresh_adr, notes=_update_note())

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
