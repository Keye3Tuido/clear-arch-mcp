"""Command-line entry point. Translates arguments into core.service calls and formats results.

Exit codes: 0 passed, 1 blocking violations found, 2 usage, configuration or tool error.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from typing import Callable, Protocol

from cleararch.core import configstore, service
from cleararch.domain import config
from cleararch.domain.version import __version__

from . import output

EXIT_OK, EXIT_BLOCKING, EXIT_ERROR = 0, 1, 2


class CommandSet(Protocol):
    """Extra commands plugged in by the main component (install, update, mcp, setup...).

    The CLI owns this interface so it never imports outer layers itself."""
    errors: tuple[type[BaseException], ...]

    def add(self, sub, cmd: Callable) -> None: ...

    def run(self, args: argparse.Namespace, root: Callable[[], Path]) -> int | None: ...


_extensions: list[CommandSet] = []


def register(commands: CommandSet) -> None:
    if commands not in _extensions:
        _extensions.append(commands)


def _root(arg: str | None) -> Path:
    if arg:
        return Path(arg).expanduser().resolve()
    # No arch.yml yet: use the current directory; the service finds the git top and
    # creates an auto-maintained arch.yml, exactly as the MCP tools do.
    return configstore.find_root(Path.cwd()) or Path.cwd().resolve()


def _abs(path: str) -> str:
    """Paths typed on the command line are relative to the current directory."""
    return str((Path.cwd() / path).resolve()) if not Path(path).is_absolute() else path


def _target(t: str) -> str:
    """A can-depend target is a project path when it exists on disk, otherwise a library name."""
    return _abs(t) if (Path.cwd() / t).exists() else t


def _csv(value: str) -> list[str]:
    return [x.strip() for x in value.split(",") if x.strip()]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cleararch", description="Check architecture rules for a project.")
    p.add_argument("--version", action="version", version=f"cleararch {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def cmd(name: str, help_: str, fmt: bool = True) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_, description=help_)
        sp.add_argument("--root", help=f"project root (default: nearest directory with {config.CONFIG_NAME})")
        if fmt:
            sp.add_argument("--format", choices=["text", "agent", "json"], default="text")
        return sp

    sp = cmd("context", "Show layer, component and allowed dependencies for paths.")
    sp.add_argument("paths", nargs="*")

    sp = cmd("can-depend", "Check whether a file may depend on targets (paths or library names).")
    sp.add_argument("source")
    sp.add_argument("targets", nargs="+")

    sp = cmd("check", "Check rules; report only problems not in the baseline.")
    sp.add_argument("--scope", choices=["changed", "staged", "files", "full"], default="changed")
    sp.add_argument("--base", default="HEAD", help="revision to compare with for --scope changed")
    sp.add_argument("--include", type=_csv, default=list(service.DEFAULT_INCLUDE),
                    help="comma list of deps, cycles, metrics (default: deps,cycles)")
    sp.add_argument("--no-baseline", action="store_true", help="report every violation")
    sp.add_argument("--require-standard", action="store_true",
                    help="exit 1 unless the whole project meets the standard (for CI)")
    sp.add_argument("files", nargs="*", help="files for --scope files")

    sp = cmd("metrics", "Compute component metrics (I, A, D) and compare with saved versions.")
    sp.add_argument("--components", type=_csv, default=[])
    sp.add_argument("--compare-to", metavar="VERSION")
    sp.add_argument("--save", metavar="VERSION")

    cmd("baseline", "Record all current violations as accepted (run by a person, not an agent).", fmt=False)

    sp = cmd("exception", "List, approve or reject exception requests (run by a person).", fmt=False)
    sp.add_argument("action", choices=["list", "approve", "reject"])
    sp.add_argument("request_id", nargs="?")
    sp.add_argument("--owner", help="person approving or rejecting (required for approve and reject)")

    for ext in _extensions:
        ext.add(sub, cmd)
    return p


def run(args: argparse.Namespace) -> int:
    for ext in _extensions:
        handled = ext.run(args, lambda: _root(getattr(args, "root", None)))
        if handled is not None:
            return handled
    root = _root(args.root)
    fmt = getattr(args, "format", "text")
    if args.command == "context":
        print(output.generic(service.context(root, [_abs(p) for p in args.paths]), fmt))
        return EXIT_OK
    if args.command == "can-depend":
        result = service.can_depend(root, _abs(args.source), [_target(t) for t in args.targets])
        if fmt == "json":
            print(output.generic(result, fmt))
        else:
            for r in result["results"]:
                print(f"{r['target']}: allowed" if r["allowed"]
                      else f"{r['target']}: denied by {r['rule']}. {r['reason']}. {r['fix']}")
        return EXIT_OK if all(r["allowed"] for r in result["results"]) else EXIT_BLOCKING
    if args.command == "check":
        if args.files and args.scope != "files":
            raise service.ServiceError("file arguments need --scope files")
        result = service.check(root, scope=args.scope, base=args.base, files=[_abs(f) for f in args.files],
                               include=args.include, use_baseline=not args.no_baseline)
        text = output.check(result, fmt)
        if text:
            print(text)
        if args.require_standard and not (result.get("standard") or {}).get("meets_standard"):
            return EXIT_BLOCKING
        return EXIT_BLOCKING if result["blocking"] else EXIT_OK
    if args.command == "metrics":
        result = service.metrics(root, args.components, args.compare_to, args.save)
        print(output.metrics(result, fmt))
        return EXIT_OK
    if args.command == "baseline":
        result = service.write_baseline(root)
        print(f"Wrote {result['entries']} entries to {result['path']}. Review and commit it.")
        return EXIT_OK
    if args.command == "exception":
        if args.action == "list":
            items = service.pending_exceptions(root)
            for r in items:
                print(f"{r['id']}  {r['rule']}  {r['path']}  until {r['expires']}\n    {r['reason']}")
            if not items:
                print("No pending exception requests.")
            return EXIT_OK
        if not args.request_id or not args.owner:
            raise service.ServiceError(f"exception {args.action} needs a request id and --owner")
        result = service.decide_exception(root, args.request_id, args.action == "approve", args.owner)
        print(f"{result['id']}: {result['status']}" + (f" and added to {result['config']}" if "config" in result else ""))
        return EXIT_OK
    raise service.ServiceError(f"unknown command {args.command}")


def main(argv: list[str] | None = None) -> int:
    """Core commands only. The full command set starts from ``cleararch.commands.main``."""
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except (service.ServiceError, *(e for ext in _extensions for e in ext.errors)) as e:
        print(f"cleararch: error: {e}", file=sys.stderr)
        return EXIT_ERROR
