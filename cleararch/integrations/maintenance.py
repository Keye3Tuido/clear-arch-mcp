"""Installation, update and status commands. These do not require a project."""
from __future__ import annotations

import json
import sys


def add(sub) -> None:
    def command(name, **kwargs):
        parser = sub.add_parser(name, **kwargs)
        parser.set_defaults(maintenance_handler=run)
        return parser

    sp = command("install", help="Install for this user and register the MCP server in detected agents.",
                 description="Copy cleararch to its user home, write a launcher and register the MCP "
                             "server in the config of detected agent clients (backups are kept).")
    sp.add_argument("--client", action="append", dest="clients", metavar="KEY",
                    help="register only this client (repeatable); default: all detected")
    sp.add_argument("--config", action="append", default=[], metavar="FILE",
                    help="also register in this MCP config file (JSON mcpServers or .toml)")
    sp.add_argument("--python", help="interpreter that already has the MCP SDK (default: a private venv)")
    sp.add_argument("--no-clients", action="store_true", help="install only, do not touch agent configs")
    sp.add_argument("--list-clients", action="store_true", help="list known and detected clients")
    sp = command("uninstall", help="Remove cleararch from agent configs (and with --purge, its home).")
    sp.add_argument("--purge", action="store_true",
                    help="delete the entire ClearArch home, including user plugins and project trust")
    sp = command("update", help="Check GitHub Releases now and install a newer version.")
    sp.add_argument("--check-only", action="store_true")
    command("status", help="Show installed version, update state and client registrations.")


def run(args) -> bool:
    from . import clients, install, updates
    if args.command == "install":
        if args.list_clients:
            found = {c.key for c in clients.detected()}
            for c in clients.CLIENTS:
                print(f"{c.key:<15} {'detected' if c.key in found else '-':<9} {c.config()}")
            return True
        try:
            for line in install.install(client_keys=args.clients, config_files=args.config, python=args.python,
                                        register_clients=not args.no_clients):
                print(line)
        except (install.InstallError, clients.ClientError, OSError) as e:
            print(f"cleararch: error: {e}", file=sys.stderr)
            return False
        return True
    if args.command == "uninstall":
        for line in install.uninstall(purge=args.purge):
            print(line)
        return True
    if args.command == "update":
        result = updates.check(force=True, apply=False if args.check_only else None)
        print(json.dumps(result, ensure_ascii=False))
        return result["status"] != "error"
    print(json.dumps(install.status(), indent=2, ensure_ascii=False))
    return True
