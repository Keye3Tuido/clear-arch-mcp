"""Entry point the 0.1.0 launcher calls. Migrates to cleararch, then runs it."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # the version directory holding both packages
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _migrate() -> None:
    try:
        from cleararch.adapters import install, updates
        home = updates.default_home()
        if (home / "migrated-from-archcheck").is_file():
            return
        py = sys.executable if install._has_mcp(sys.executable) else None
        lines = install.install(home, python=py)  # never prints: stdout may be the MCP channel
        (home / "migrated-from-archcheck").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("archcheck was renamed to cleararch and has been reinstalled; restart the agent.", file=sys.stderr)
    except Exception as e:  # migration must never break the running agent session
        print(f"archcheck -> cleararch migration failed: {e}. Run the cleararch installer by hand.", file=sys.stderr)


def main(argv=None):
    _migrate()  # quick: reuses this Python, which already has the MCP SDK
    from cleararch.adapters.cli import main as cleararch_main
    return cleararch_main(argv)
