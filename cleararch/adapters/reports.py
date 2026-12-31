"""Pair each project response with text derived from that same data, without CLI or MCP types."""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from cleararch.core import DEFAULT_INCLUDE, Include, Scope, catalog, doc_maintenance, navigation, service

from . import output


def context(root: str | Path, paths: Iterable[str], *, query: str = "", notes: Iterable[str] = (),
            fmt: str = "summary", doc_offset: int = 0, doc_terms: list[list[str]] | None = None,
            doc_plan: bool = False) -> tuple[dict, str]:
    data = service.context(root, paths, query=query, doc_offset=doc_offset, doc_terms=doc_terms, doc_plan=doc_plan)
    data["notes"] = [*data.get("notes", []), *notes]
    if query.strip():
        data["matches"] = navigation.locate(Path(data["root"]), query)
    return data, output.context(data) if fmt == "summary" else output.generic(data, fmt)


def dependencies(root: str | Path, source: str, targets: Iterable[str], *,
                 fmt: str = "agent") -> tuple[dict, str]:
    data = service.can_depend(root, source, targets)
    return data, output.dependencies(data, fmt)


def check(root: str | Path, *, scope: Scope = "changed", base: str = "HEAD",
          files: Iterable[str] = (), include: Iterable[str] = DEFAULT_INCLUDE,
          use_baseline: bool = True, require_standard: bool = False, compact: bool = False,
          refresh_adr: bool | None = None, fmt: str = "agent", notes: Iterable[str] = ()) -> tuple[dict, str]:
    """Choose the review mode once, then render the same payload the client receives."""
    routine = compact and scope in ("changed", "files")
    result = service.check(root, scope=scope, base=base, files=files, include=include,
                           use_baseline=use_baseline, routine=routine,
                           refresh_adr=not routine if refresh_adr is None else refresh_adr)
    payload = output.check_payload(result, compact=compact, require_standard=require_standard)
    payload["notes"] = [*result.get("notes", []), *notes]
    return payload, output.check(payload, fmt)


def organize(root: str | Path, path: str, **options) -> tuple[dict, str]:
    data = doc_maintenance.organize(root, path, **options)
    lines = [f"{data['status']} {data['file']} ({len(data['changes'])} edits)"]
    for edit in data["changes"]:
        lines.append(f"{edit['action']} at line {edit['line']}: {edit['before']!r} -> {edit['after']!r}")
    if data.get("apply_token"):
        lines.append("Inspect the proposed changes in context. Apply only within the user's edit authorization. "
                     "Repeat with the same arguments and apply_token=" + data["apply_token"])
    elif data["status"] in {"applied", "exported"}:
        lines.append("Recheck the resulting files with arch_check and verify the reading order.")
    return data, "\n".join(lines)


def metrics(root: str | Path, components: Iterable[str], compare_to: str | None, *,
            save_as: str | None = None, fmt: str = "agent") -> tuple[dict, str]:
    data = service.metrics(root, components, compare_to, save_as)
    return data, output.metrics(data, fmt)


def rule(rule_id: str, *, fmt: str = "agent") -> tuple[dict, str]:
    data = catalog.rule(rule_id)
    return data, output.rule(data) if fmt == "agent" else output.generic(data, fmt)


def layout(root: str | Path, updates: Iterable[dict], confirm: bool, tests: Iterable[str]) -> tuple[dict, str]:
    data = service.layout(root, updates, confirm, tests)
    return data, "\n".join(data["changed"] + data["notes"]) or "no change"


def request_exception(root: str | Path, rule: str, path: str, reason: str, expires: str) -> tuple[dict, str]:
    data = service.request_exception(root, rule, path, reason, expires)
    return data, f"Request {data['id']} recorded. {data['next_step']}"


def record_decisions(root: str | Path, items: Iterable[dict], *, full_project: bool = False) -> tuple[dict, str]:
    data = service.record_decisions(root, items, "agent", full_project=full_project)
    rules = ", ".join(e["rule"] for e in data["recorded_all"])
    action = "recorded" if data["written"] else "already recorded"
    return data, f"{action} {rules}. {data['next_step']}"


def for_mcp(fn, data: dict, text: str, *, compact: bool) -> tuple[dict, str]:
    """Put actionable facts before long evidence lists for conversational clients."""
    if fn in (context, check):
        summary = output.delivery_summary(data)
        if fn is context or compact:
            data, text = output.bounded_report(data, text)
        keep = ("Keep arch.yml and .cleararch/ (including new baseline and state) in the workspace. "
                "These are persistent project records, not temporary output. Respect explicit opt-outs.")
        if data.get("architecture") and data["architecture"].get("policy") is None:
            keep = "No supported sources. Continue the development task without waiting."
        if fn is check:
            data["user_report"] = summary
            lines = text.splitlines()
            index = (1 + sum(1 for _ in output.grouped_findings(data["blocking"]))
                     if lines and lines[0].startswith("FAILED:") else 0)
            lines.insert(index, "Include these facts in your final answer, translated for the user. Preserve exact "
                         "counts, rule IDs, coverage limits and submodule results even on pass:\n" + summary + "\n" + keep)
            text = "\n".join(lines)
        else:
            text = keep + "\n" + summary + "\n" + text
    elif fn is layout:
        text += "\nRun arch_check again after changing the layout. Keep the updated project records."
    return data, text
