"""Command-line entry point. Translates arguments into core.service calls and formats results.

Exit codes: 0 passed, 1 blocking violations found, 2 usage, configuration or tool error.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from cleararch import __version__
from cleararch.core import config, service

from . import output, setup

EXIT_OK, EXIT_BLOCKING, EXIT_ERROR = 0, 1, 2


def _root(arg: str | None) -> Path:
    if arg:
        return Path(arg).expanduser().resolve()
    # No arch.yml yet: use the current directory; the service finds the git top and
    # creates an auto-maintained arch.yml, exactly as the MCP tools do.
    return config.find_root(Path.cwd()) or Path.cwd().resolve()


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

    sub.add_parser("mcp", help="Run the local stdio MCP server (needs the 'mcp' extra).",
                   description="Run the local stdio MCP server (needs the 'mcp' extra).")

    sp = sub.add_parser("install", help="Install for this user and register the MCP server in detected agents.",
                        description="Copy cleararch to its user home, write a launcher and register the MCP "
                                    "server in the config of detected agent clients (backups are kept).")
    sp.add_argument("--client", action="append", dest="clients", metavar="KEY",
                    help="register only this client (repeatable); default: all detected")
    sp.add_argument("--config", action="append", default=[], metavar="FILE",
                    help="also register in this MCP config file (JSON mcpServers or .toml)")
    sp.add_argument("--python", help="interpreter that already has the MCP SDK (default: a private venv)")
    sp.add_argument("--no-clients", action="store_true", help="install only, do not touch agent configs")
    sp.add_argument("--list-clients", action="store_true", help="list known and detected clients")
    sp = sub.add_parser("uninstall", help="Remove cleararch from agent configs (and with --purge, its home).")
    sp.add_argument("--purge", action="store_true")
    sp = sub.add_parser("update", help="Check GitHub Releases now and install a newer version.")
    sp.add_argument("--check-only", action="store_true")
    sub.add_parser("status", help="Show installed version, update state and client registrations.")

    sp = cmd("exception", "List, approve or reject exception requests (run by a person).", fmt=False)
    sp.add_argument("action", choices=["list", "approve", "reject"])
    sp.add_argument("request_id", nargs="?")
    sp.add_argument("--owner", help="person approving or rejecting (required for approve and reject)")

    sp = cmd("setup", "Install the git pre-commit hook and the AGENTS.md section.", fmt=False)
    sp.add_argument("--no-hook", action="store_true")
    sp.add_argument("--no-agents-md", action="store_true")
    sp.add_argument("--print-hook-command", action="store_true",
                    help="print the command for hook managers instead of installing")
    return p


def run(args: argparse.Namespace) -> int:
    if args.command == "mcp":
        from . import mcp_server  # imported lazily: the MCP SDK is an optional dependency
        return mcp_server.main()
    if args.command in ("install", "uninstall", "update", "status"):
        return _user_level(args)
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
    if args.command == "setup":
        if args.print_hook_command:
            print(setup.hook_command(root))
            return EXIT_OK
        for line in setup.run(root, hook=not args.no_hook, agents_md=not args.no_agents_md):
            print(line)
        return EXIT_OK
    raise service.ServiceError(f"unknown command {args.command}")


def _user_level(args: argparse.Namespace) -> int:
    import json
    from . import clients, install, updates
    if args.command == "install":
        if args.list_clients:
            found = {c.key for c in clients.detected()}
            for c in clients.CLIENTS:
                print(f"{c.key:<15} {'detected' if c.key in found else '-':<9} {c.config()}")
            return EXIT_OK
        try:
            for line in install.install(client_keys=args.clients, config_files=args.config, python=args.python,
                                        register_clients=not args.no_clients):
                print(line)
        except (install.InstallError, clients.ClientError, OSError) as e:
            print(f"cleararch: error: {e}", file=sys.stderr)
            return EXIT_ERROR
        return EXIT_OK
    if args.command == "uninstall":
        for line in install.uninstall(purge=args.purge):
            print(line)
        return EXIT_OK
    if args.command == "update":
        result = updates.check(force=True, apply=False if args.check_only else None)
        print(json.dumps(result, ensure_ascii=False))
        return EXIT_ERROR if result["status"] == "error" else EXIT_OK
    print(json.dumps(install.status(), indent=2, ensure_ascii=False))
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except (service.ServiceError, setup.SetupError) as e:
        print(f"cleararch: error: {e}", file=sys.stderr)
        return EXIT_ERROR
