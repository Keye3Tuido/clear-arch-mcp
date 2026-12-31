"""Commands that need outer-layer code: the MCP server, installer, updater and git hook
setup. Part of the main component; registered with the CLI by ``wiring``."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from cleararch.adapters import cli
from cleararch.core.project import find_root
from cleararch.infra import plugin_paths, plugins
from cleararch.integrations import maintenance, setup


@dataclass(frozen=True)
class IntegrationCommands:
    run_mcp: Callable[[], int]
    errors = (setup.SetupError, plugins.PluginError)

    def add(self, sub, cmd) -> None:
        sub.add_parser("mcp", help="Run the local stdio MCP server (needs the 'mcp' extra).",
                       description="Run the local stdio MCP server (needs the 'mcp' extra).")
        maintenance.add(sub)
        sp = cmd("plugins", "List language plugins or manage trust for this project's executable plugins.",
                 fmt=False)
        sp.add_argument("action", nargs="?", default="list", choices=["list", "trust", "untrust"])
        sp = cmd("setup", "Install the git pre-commit hook and the AGENTS.md section.", fmt=False)
        sp.add_argument("--no-hook", action="store_true")
        sp.add_argument("--no-agents-md", action="store_true")
        sp.add_argument("--print-hook-command", action="store_true",
                        help="print the command for hook managers instead of installing")

    def run(self, args, root) -> int | None:
        if args.command == "plugins":
            project = find_root(root())
            try:
                if args.action == "trust":
                    # Validate manifests before granting permission to run their programs.
                    plugins.discover(paths=[plugin_paths.project_dir(project)])
                if args.action != "list":
                    plugin_paths.set_trust(project, args.action == "trust")
                print(f"User plugins: {plugin_paths.default_home() / 'plugins'}")
                state = "trusted" if plugin_paths.trusted(project) else "not trusted"
                print(f"Project plugins: {plugin_paths.project_dir(project)} ({state})")
                for note in plugins.project_notes(project):
                    print(note)
                for name, plugin in sorted(plugins.discover(root=project).items()):
                    print(f"{name} {plugin.version}  {plugin.directory}")
            except OSError as exc:
                raise plugins.PluginError(str(exc)) from exc
            return cli.EXIT_OK
        if args.command == "mcp":
            return self.run_mcp()
        if args.command == "setup":
            r = root()
            if args.print_hook_command:
                print(setup.hook_command(r))
                return cli.EXIT_OK
            for line in setup.run(r, hook=not args.no_hook, agents_md=not args.no_agents_md):
                print(line)
            return cli.EXIT_OK
        handler = getattr(args, "maintenance_handler", None)
        if handler is None:
            return None
        return cli.EXIT_OK if handler(args) else cli.EXIT_ERROR


def register(run_mcp: Callable[[], int]) -> None:
    cli.register(IntegrationCommands(run_mcp))


def main(argv: list[str] | None = None) -> int:
    """Program entry point: every command, including the outer-layer ones."""
    return cli.main(argv)
