"""Pair each project response with text derived from that same data, without CLI or MCP types."""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from cleararch.core import DEFAULT_INCLUDE, Include, Scope, catalog, navigation, service

from . import output


def context(root: str | Path, paths: Iterable[str], *, query: str = "", notes: Iterable[str] = (),
            fmt: str = "summary") -> tuple[dict, str]:
    data = service.context(root, paths)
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


def record_decisions(root: str | Path, items: Iterable[dict]) -> tuple[dict, str]:
    data = service.record_decisions(root, items, "agent")
    rules = ", ".join(e["rule"] for e in data["recorded_all"])
    return data, f"recorded {rules}; {data['next_step']}"
