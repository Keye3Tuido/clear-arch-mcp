"""Local stdio MCP server. A thin adapter over core.service; agent-neutral.

Requires the optional ``mcp`` extra. Every tool takes an explicit absolute
``project_root`` and keeps project records on disk.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Annotated, Any, Literal

try:
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import CallToolResult, TextContent, ToolAnnotations
    from pydantic import BaseModel, Field
except ImportError as e:  # pragma: no cover - exercised only without the extra
    raise SystemExit("cleararch mcp needs the MCP SDK: pip install 'cleararch[mcp]'") from e

from cleararch.domain.version import __version__
from cleararch.core import navigation, service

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
    "Start with one arch_context(query=task identifiers) to locate code, callers and tests. "
    "Batch new imports in arch_can_depend. Finish with arch_check once per edit batch. "
    "Fix blockers, report relevant warnings briefly, answer checklist and batch reviews in arch_record_decision. "
    "Use arch_layout for layers and tests, arch_request_exception for waivers. Never edit arch.yml or baseline by hand."
)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
# Tools that may create or refresh arch.yml and the baseline (never source files).
MAINTAIN = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
REQUEST = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)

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
        "Start here. Pass query with symbols or command names for definition, caller, test and doc locations. "
        "Optional paths for layer rules."))
    def arch_context(project_root: ProjectRoot,
                     paths: Annotated[list[str], Field(description="Files or directories, relative to project_root.")] = [],
                     query: str = "") -> Annotated[CallToolResult, ContextResult]:
        data = _call(service.context, project_root, paths)
        notes = [*data.get("notes", []), *_update_note()]
        if "paths" in data:
            text = "\n".join(
                f"{p['path']}: not registered. {p['hint']}" if p["unregistered"] else
                f"{p['path']}: {p['component']} ({p['layer']}); may depend on layers "
                f"{', '.join(p['may_depend_on_layers'])}" for p in data["paths"])
        else:
            text = data["hint"]
        if query.strip():
            data["matches"] = navigation.locate(Path(data["root"]), query)
            if data["matches"]:
                text += "\n" + "\n".join(data["matches"])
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
        "Fix new blockers before finishing. Checks dependencies, cycles and whole-project risk. "
        "Use full_assessment for all evidence, include metrics for the component table. "
        "Routine checks leave the ADR untouched. Use refresh_adr to publish a snapshot."))
    def arch_check(project_root: ProjectRoot,
                   scope: Literal["changed", "staged", "files", "full"] = "changed",
                   base: Annotated[str, Field(description="Revision compared with for scope 'changed'.")] = "HEAD",
                   files: Annotated[list[str], Field(description="Files for scope 'files'.")] = [],
                   include: list[Literal["deps", "cycles", "metrics"]] = ["deps", "cycles"],
                   full_assessment: bool = False,
                   refresh_adr: bool | None = None,
                   ) -> Annotated[CallToolResult, CheckResult]:
        routine = not full_assessment and scope in ("changed", "files")
        data = _call(service.check, project_root, scope=scope, base=base, files=files, include=include,
                     routine=routine, refresh_adr=not routine if refresh_adr is None else refresh_adr)
        assessment = (data.get("standard") or {}).get("assessment") or {}
        if not full_assessment and "rules" in assessment:
            # Keep actionable findings and every review file. The evidence index
            # duplicates the review list and is only needed for recording decisions.
            assessment.pop("evidence_files", None)
            alerts = []
            for rule in assessment["rules"]:
                if rule["status"] not in ("warn", "fail"):
                    continue
                brief = {k: rule[k] for k in ("id", "kind", "status", "summary")}
                if rule["id"] in assessment.get("unchanged", []):
                    brief["summary"] = "unchanged"
                elif rule.get("evidence") and rule["id"] in ("MET-01", "MET-03", "MET-05", "MET-06",
                                                            "MET-07", "DEC-03", "CMP-02"):
                    brief["evidence"] = [str(rule["evidence"][0])[:240]]
                alerts.append(brief)
            assessment["rules"] = alerts
            assessment["detail"] = "Alerts only. full_assessment=true for evidence."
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
