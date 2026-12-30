"""Project commands shared by the installed and source-tree CLI launchers."""
from __future__ import annotations

from pathlib import Path

from cleararch.core import service
from . import output

EXIT_OK, EXIT_BLOCKING, EXIT_ERROR = 0, 1, 2


def _abs(path: str) -> str:
    """Paths typed on the command line are relative to the current directory."""
    return str((Path.cwd() / path).resolve()) if not Path(path).is_absolute() else path


def _target(t: str) -> str:
    """A can-depend target is a project path when it exists on disk, otherwise a library name."""
    return _abs(t) if (Path.cwd() / t).exists() else t


def _csv(value: str) -> list[str]:
    return [x.strip() for x in value.split(",") if x.strip()]


class ProjectCommands:
    errors = (service.ServiceError,)

    def add(self, sub, cmd) -> None:
        sp = cmd("context", "Show layer, component and allowed dependencies for paths.")
        sp.add_argument("paths", nargs="*")

        sp = cmd("can-depend", "Check whether a file may depend on targets (paths or library names).")
        sp.add_argument("source")
        sp.add_argument("targets", nargs="+")

        sp = cmd("check", "Check rules and show existing issues. Only new violations block by default.")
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

    def run(self, args, get_root) -> int:
        root = get_root()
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
                    print(output.dependency_line(r))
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
