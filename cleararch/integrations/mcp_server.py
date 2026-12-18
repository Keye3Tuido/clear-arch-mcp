"""Local stdio MCP server. A thin adapter over core.service; agent-neutral.

Requires the optional ``mcp`` extra. Every tool takes an explicit absolute
``project_root`` and keeps project records on disk.
"""
from __future__ import annotations

import threading
from typing import Annotated, Any, Literal

try:
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import CallToolResult, TextContent, ToolAnnotations
    from pydantic import BaseModel, Field
except ImportError as e:  # pragma: no cover - exercised only without the extra
    raise SystemExit("cleararch mcp needs the MCP SDK: pip install 'cleararch[mcp]'") from e

from cleararch.domain.version import __version__
from cleararch.core import service

from cleararch.adapters import output

from . import updates

_UPDATE: dict = {}


def _check_updates_in_background() -> None:
    """Run once at server start (the start of an agent session). Never blocks tool calls."""
    def run():
        try:
            _UPDATE.update(updates.check())
        except Exception as e:  # never let an update problem affect the server
            _UPDATE.update({"status": "error", "error": str(e)})
    threading.Thread(target=run, name="cleararch-update", daemon=True).start()


def _update_note() -> list[str]:
    line = updates.summary(_UPDATE) if _UPDATE else None
    return [line] if line else []

INSTRUCTIONS = (
    "Use cleararch in every project you change; no setup is needed, it creates and maintains arch.yml itself. "
    "Call arch_context before creating a file or entering an unfamiliar directory. "
    "Call arch_can_depend before adding an import or include. "
    "Call arch_check before finishing a task and fix every blocking item. "
    "Judge the 'review' items arch_check returns (they name files) and record the conclusions in one "
    "arch_record_decision call; answer 'checklist' questions in your summary without recording them; "
    "report warnings in your summary. "
    "If arch_context says the layout is not confirmed, check the inferred layers and fix or confirm them "
    "with arch_layout; mark test directories with arch_layout tests (test code is never guessed from names) "
    "and give every unclassified component a layer. Do not edit arch.yml or the baseline by hand; ask for waivers with arch_request_exception."
)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
# Tools that may create or refresh arch.yml and the baseline (never source files).
MAINTAIN = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
REQUEST = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)

ProjectRoot = Annotated[str, Field(description="Absolute path of the project (or any directory inside it). "
                                     "If the project has no arch.yml, cleararch creates one automatically.")]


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
    root: str | None = None
    notes: list[str] = []
    confirmed: bool | None = None
    layers: list[str] | None = None
    components: list[ComponentInfo] | None = None
    paths: list[PathContext] | None = None
    hint: str | None = None


class DependResult(BaseModel):
    target: str
    allowed: bool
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
    passed: bool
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

def _result(data: dict, text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text or "ok")], structured_content=data)


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except service.ServiceError as e:
        raise ToolError(str(e)) from e


def build() -> MCPServer:
    srv = MCPServer("cleararch", instructions=INSTRUCTIONS, version=__version__)

    @srv.tool(annotations=MAINTAIN, description=(
        "Show the layer, component, allowed dependencies, public entry and forbidden libraries for "
        "project paths. With no paths, return the layer order and all components."))
    def arch_context(project_root: ProjectRoot,
                     paths: Annotated[list[str], Field(description="Files or directories, relative to project_root.")] = []
                     ) -> Annotated[CallToolResult, ContextResult]:
        data = _call(service.context, project_root, paths)
        notes = [*data.get("notes", []), *_update_note()]
        if "paths" in data:
            text = "\n".join(
                f"{p['path']}: not registered. {p['hint']}" if p["unregistered"] else
                f"{p['path']}: {p['component']} ({p['layer']}); may depend on layers "
                f"{', '.join(p['may_depend_on_layers'])}" for p in data["paths"])
        else:
            text = data["hint"]
        if notes:
            text += "\n" + "\n".join(notes)
        return _result(data, text)

    @srv.tool(annotations=MAINTAIN, description=(
        "Before adding imports or includes, check whether `source` may depend on each target. "
        "A target containing '/' is a project path; anything else is an external library name."))
    def arch_can_depend(project_root: ProjectRoot,
                        source: Annotated[str, Field(description="File that would gain the dependency.")],
                        targets: Annotated[list[str], Field(min_length=1, description="Project paths or library names.")]
                        ) -> Annotated[CallToolResult, CanDependResult]:
        data = _call(service.can_depend, project_root, source, targets)
        text = "\n".join(f"{r['target']}: allowed" if r["allowed"] else
                         f"{r['target']}: denied by {r['rule']}. {r['fix']}" for r in data["results"])
        return _result(data, text)

    @srv.tool(annotations=MAINTAIN, description=(
        "Check architecture rules and report only problems that are not in the baseline. The task "
        "is done only when `blocking` is empty. `standard` independently checks the whole project, ignoring "
        "the baseline, and says whether it meets every rule now (also after commits that skipped cleararch). Dependency rules and cycles are checked by default. "
        "Set full_assessment=true for detailed rule metrics and evidence. "
        "`metrics` analyses the whole project and is slower."))
    def arch_check(project_root: ProjectRoot,
                   scope: Literal["changed", "staged", "files", "full"] = "changed",
                   base: Annotated[str, Field(description="Revision compared with for scope 'changed'.")] = "HEAD",
                   files: Annotated[list[str], Field(description="Files for scope 'files'.")] = [],
                   include: list[Literal["deps", "cycles", "metrics"]] = ["deps", "cycles"],
                   full_assessment: bool = False,
                   ) -> Annotated[CallToolResult, CheckResult]:
        data = _call(service.check, project_root, scope=scope, base=base, files=files, include=include)
        assessment = (data.get("standard") or {}).get("assessment") or {}
        if not full_assessment and "rules" in assessment:
            # Keep actionable findings and every review file. The evidence index
            # duplicates the review list and is only needed for recording decisions.
            assessment.pop("evidence_files", None)
            assessment["rules"] = [
                {k: r[k] for k in ("id", "kind", "status", "summary")}
                for r in assessment["rules"] if r["status"] in ("warn", "fail")]
            assessment["detail"] = "Warnings and failures only. Use full_assessment=true for all rules."
        data["passed"] = not data["blocking"]
        data["notes"] = [*data.get("notes", []), *_update_note()]
        text = output.check(data, "agent") or (
            f"passed: {data['files_checked']} files checked, no new problems")
        if data.get("standard"):
            text += "\n" + data["standard"]["summary"]
        return _result(data, text)

    @srv.tool(annotations=MAINTAIN, description=(
        "Compute Fan-in, Fan-out, instability I, abstractness A and distance D for components, flag "
        "the zones of pain and uselessness, and optionally compare D with a saved version."))
    def arch_metrics(project_root: ProjectRoot,
                     components: list[str] = [],
                     compare_to: Annotated[str | None, Field(description="Saved version to compare with.")] = None,
                     ) -> Annotated[CallToolResult, MetricsResult]:
        data = _call(service.metrics, project_root, components, compare_to)
        return _result(data, output.metrics(data, "agent"))

    @srv.tool(annotations=READ_ONLY, description=(
        "Look up a rule by id (DEP-07) or a whole group (DEP, CMP, MET, CLS, STR, BND, TST, EMB, DEC)."))
    def arch_rule(rule_id: Annotated[str, Field(description="Rule id or group prefix.")]
                  ) -> Annotated[CallToolResult, RuleResult]:
        data = _call(service.rule, rule_id)
        text = "\n".join(f"{r['id']}: {r['rule']} [{r.get('check', '')}]"
                         + (f"\n  example: {r['example']}\n  fix: {r['how_to_fix']}" if r.get("example") else "")
                         for r in data["rules"])
        return _result(data, text)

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
        data = _call(service.layout, project_root, [u.model_dump(exclude_unset=True) for u in updates], confirm,
                     tests)
        return _result(data, "\n".join(data["changed"] + data["notes"]) or "no change")

    @srv.tool(annotations=REQUEST, description=(
        "Ask a person to waive one rule for one path until a date. Writes a request file only; "
        "it has no effect until a person approves it with the cleararch CLI."))
    def arch_request_exception(project_root: ProjectRoot,
                               rule: Annotated[str, Field(description="Rule id, for example DEP-01.")],
                               path: Annotated[str, Field(description="File or directory the waiver covers.")],
                               reason: Annotated[str, Field(description="Why the rule cannot be followed now.")],
                               expires: Annotated[str, Field(description="End date, YYYY-MM-DD, in the future.")],
                               ) -> Annotated[CallToolResult, ExceptionRequestResult]:
        data = _call(service.request_exception, project_root, rule, path, reason, expires)
        return _result(data, f"Request {data['id']} recorded. {data['next_step']}")

    @srv.tool(annotations=REQUEST, description=(
        "Record your conclusions for the 'review' items of arch_check, all in one call via `decisions` "
        "(or one via rule/decision). A decision stays valid until a file in its evidence changes, so "
        "arch_check stops asking. Decisions go to .cleararch/decisions.jsonl and the project's ADR."))
    def arch_record_decision(project_root: ProjectRoot,
                             decisions: Annotated[list[DecisionIn], Field(description="Conclusions to record.")] = [],
                             rule: Annotated[str, Field(description="Single rule id (when not using decisions).")] = "",
                             decision: Annotated[str, Field(description="Single conclusion.")] = "",
                             reason: Annotated[str, Field(description="Evidence or reasoning.")] = "",
                             ) -> Annotated[CallToolResult, DecisionResult]:
        items = [d.model_dump() for d in decisions] or [{"rule": rule, "decision": decision, "reason": reason}]
        if not decisions and not rule.strip():
            raise ToolError("pass decisions (a list of {rule, decision, reason}) or rule and decision")
        data = _call(service.record_decisions, project_root, items, "agent")
        return _result(data, f"recorded {', '.join(e['rule'] for e in data['recorded_all'])}; {data['next_step']}")

    @srv.resource("cleararch://rules", mime_type="text/markdown",
                  description="Full architecture rules document.")
    def rules_resource() -> str:
        return _call(service.rules_document)

    @srv.resource("cleararch://rules/{rule_id}", mime_type="application/json",
                  description="One rule or rule group, same content as arch_rule.")
    def rule_resource(rule_id: str) -> str:
        return output.generic(_call(service.rule, rule_id), "json")

    @srv.prompt(description="Questions to answer before handing over a change.")
    def arch_self_review() -> str:
        data = service.self_review()
        return ("Before handing over, answer each question in your summary:\n"
                + "\n".join(f"- {q}" for q in data["questions"]))

    return srv


def main() -> int:
    _check_updates_in_background()
    build().run("stdio")
    return 0
