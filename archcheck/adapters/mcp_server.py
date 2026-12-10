"""Local stdio MCP server. A thin adapter over core.service; agent-neutral.

Requires the optional ``mcp`` extra. Every tool takes an explicit absolute
``project_root`` and keeps no state between calls. Only ``arch_request_exception``
writes anything, and only a request file under ``.archcheck/requests/``.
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
    raise SystemExit("archcheck mcp needs the MCP SDK: pip install 'clear-archcheck[mcp]'") from e

from archcheck import __version__
from archcheck.core import service

from . import output, updates

_UPDATE: dict = {}


def _check_updates_in_background() -> None:
    """Run once at server start (the start of an agent session). Never blocks tool calls."""
    def run():
        try:
            _UPDATE.update(updates.check())
        except Exception as e:  # never let an update problem affect the server
            _UPDATE.update({"status": "error", "error": str(e)})
    threading.Thread(target=run, name="archcheck-update", daemon=True).start()


def _update_note() -> list[str]:
    line = updates.summary(_UPDATE) if _UPDATE else None
    return [line] if line else []

INSTRUCTIONS = (
    "Call arch_context before creating a file or entering an unfamiliar directory. "
    "Call arch_can_depend before adding an import or include. "
    "Call arch_check before finishing a task and fix every blocking item. "
    "Report warnings and self-review answers in your summary. "
    "Never edit arch.yml or the baseline; use arch_request_exception to ask a person for a waiver."
)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
REQUEST = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)

ProjectRoot = Annotated[str, Field(description="Absolute path of the project directory that holds arch.yml.")]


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
    layers: list[str] | None = None
    components: list[ComponentInfo] | None = None
    paths: list[PathContext] | None = None
    hint: str | None = None


class DependResult(BaseModel):
    target: str
    allowed: bool
    rule: str | None = None
    reason: str | None = None
    fix: str | None = None


class CanDependResult(BaseModel):
    source: str = Field(alias="from")
    results: list[DependResult]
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


class MetricsResult(BaseModel):
    components: dict[str, dict[str, Any]]
    summary: dict[str, Any]
    warnings: list[Violation]
    changes: list[dict[str, Any]] = []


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
    srv = MCPServer("archcheck", instructions=INSTRUCTIONS, version=__version__)

    @srv.tool(annotations=READ_ONLY, description=(
        "Show the layer, component, allowed dependencies, public entry and forbidden libraries for "
        "project paths. With no paths, return the layer order and all components."))
    def arch_context(project_root: ProjectRoot,
                     paths: Annotated[list[str], Field(description="Files or directories, relative to project_root.")] = []
                     ) -> Annotated[CallToolResult, ContextResult]:
        data = _call(service.context, project_root, paths)
        notes = _update_note()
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

    @srv.tool(annotations=READ_ONLY, description=(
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

    @srv.tool(annotations=READ_ONLY, description=(
        "Check architecture rules and report only problems that are not in the baseline. The task "
        "is done only when `blocking` is empty. Dependency rules and cycles are checked by default; "
        "`metrics` analyses the whole project and is slower."))
    def arch_check(project_root: ProjectRoot,
                   scope: Literal["changed", "staged", "files", "full"] = "changed",
                   base: Annotated[str, Field(description="Revision compared with for scope 'changed'.")] = "HEAD",
                   files: Annotated[list[str], Field(description="Files for scope 'files'.")] = [],
                   include: list[Literal["deps", "cycles", "metrics"]] = ["deps", "cycles"],
                   ) -> Annotated[CallToolResult, CheckResult]:
        data = _call(service.check, project_root, scope=scope, base=base, files=files, include=include)
        data["passed"] = not data["blocking"]
        data["notes"] = [*data.get("notes", []), *_update_note()]
        text = output.check(data, "agent") or (
            f"passed: {data['files_checked']} files checked, no new problems")
        return _result(data, text)

    @srv.tool(annotations=READ_ONLY, description=(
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
        "Ask a person to waive one rule for one path until a date. Writes a request file only; "
        "it has no effect until a person approves it with the archcheck CLI."))
    def arch_request_exception(project_root: ProjectRoot,
                               rule: Annotated[str, Field(description="Rule id, for example DEP-01.")],
                               path: Annotated[str, Field(description="File or directory the waiver covers.")],
                               reason: Annotated[str, Field(description="Why the rule cannot be followed now.")],
                               expires: Annotated[str, Field(description="End date, YYYY-MM-DD, in the future.")],
                               ) -> Annotated[CallToolResult, ExceptionRequestResult]:
        data = _call(service.request_exception, project_root, rule, path, reason, expires)
        return _result(data, f"Request {data['id']} recorded. {data['next_step']}")

    @srv.resource("archcheck://rules", mime_type="text/markdown",
                  description="Full architecture rules document.")
    def rules_resource() -> str:
        return _call(service.rules_document)

    @srv.resource("archcheck://rules/{rule_id}", mime_type="application/json",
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
