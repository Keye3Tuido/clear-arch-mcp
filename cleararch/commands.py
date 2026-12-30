"""Commands that need outer-layer code: the MCP server, installer, updater and git hook
setup. Part of the main component; registered with the CLI by ``wiring``."""
from __future__ import annotations

from cleararch import maintenance
from cleararch.adapters import cli
from cleararch.integrations import setup


class IntegrationCommands:
    errors = (setup.SetupError,)

    def add(self, sub, cmd) -> None:
        sub.add_parser("mcp", help="Run the local stdio MCP server (needs the 'mcp' extra).",
                       description="Run the local stdio MCP server (needs the 'mcp' extra).")
        maintenance.add(sub)
        sp = cmd("setup", "Install the git pre-commit hook and the AGENTS.md section.", fmt=False)
        sp.add_argument("--no-hook", action="store_true")
        sp.add_argument("--no-agents-md", action="store_true")
        sp.add_argument("--print-hook-command", action="store_true",
                        help="print the command for hook managers instead of installing")

    def run(self, args, root) -> int | None:
        if args.command == "mcp":
            from cleararch.integrations import mcp_server  # lazy: the MCP SDK is optional
            return mcp_server.main()
        if args.command == "setup":
            r = root()
            if args.print_hook_command:
                print(setup.hook_command(r))
                return cli.EXIT_OK
            for line in setup.run(r, hook=not args.no_hook, agents_md=not args.no_agents_md):
                print(line)
            return cli.EXIT_OK
        if args.command not in ("install", "uninstall", "update", "status"):
            return None
        return cli.EXIT_OK if maintenance.run(args) else cli.EXIT_ERROR


COMMANDS = IntegrationCommands()


def register() -> None:
    cli.register(COMMANDS)


def main(argv: list[str] | None = None) -> int:
    """Program entry point: every command, including the outer-layer ones."""
    return cli.main(argv)
