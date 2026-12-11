"""Install the git pre-commit hook and the AGENTS.md section. Agent-neutral.

Never overwrites a hook it did not write, and leaves repositories that use a hook manager
(``core.hooksPath``) alone: it prints the command to add to that manager instead.
"""
from __future__ import annotations

import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path

from cleararch.core import configstore
from cleararch.domain import config

MARKER = "# cleararch-managed-hook"
BEGIN, END = "<!-- cleararch:begin -->", "<!-- cleararch:end -->"
TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "agents-md.md"


class SetupError(RuntimeError):
    pass


def _git(root: Path, *args: str) -> str:
    try:
        proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                              timeout=30, check=False)
    except FileNotFoundError as e:
        raise SetupError("git is not installed") from e
    if proc.returncode != 0:
        raise SetupError(proc.stderr.strip() or f"git {' '.join(args)} failed")
    return proc.stdout.strip()


def _repo_top(root: Path) -> Path:
    return Path(_git(root, "rev-parse", "--show-toplevel")).resolve()


def _check_args(root: Path) -> str:
    rel = os.path.relpath(root.resolve(), _repo_top(root))
    return f"check --root {shlex.quote(rel)} --scope staged --format agent"


def hook_command(root: Path) -> str:
    """Command for hook managers: the cleararch command, run from the repository top."""
    return f"cleararch {_check_args(root)}"


def hook_script(root: Path) -> str:
    """Portable hook: use ``cleararch`` from PATH, else the Python that ran setup if it can
    still import cleararch, else fail with install instructions instead of a stack trace."""
    from . import updates
    py = shlex.quote(sys.executable)
    shim = shlex.quote(str(updates.default_home() / "bin" / "cleararch"))
    args = _check_args(root)
    return f"""#!/bin/sh
{MARKER}
if command -v cleararch >/dev/null 2>&1; then
  exec cleararch {args}
fi
if [ -x {shim} ]; then
  exec {shim} {args}
fi
if {py} -c "import cleararch" >/dev/null 2>&1; then
  exec {py} -m cleararch {args}
fi
echo "cleararch: not found. Install it (pip install cleararch) or put it on PATH," >&2
echo "then commit again. To skip this check once: git commit --no-verify" >&2
exit 1
"""


def install_hook(root: Path) -> str:
    try:
        hooks_path = _git(root, "config", "--get", "core.hooksPath")
    except SetupError:
        hooks_path = ""
    if hooks_path:
        return (f"core.hooksPath is set ({hooks_path}); a hook manager owns the hooks. "
                f"Add this command to its pre-commit step instead:\n  {hook_command(root)}")
    hook = Path(_git(root, "rev-parse", "--path-format=absolute", "--git-path", "hooks")) / "pre-commit"
    if hook.exists() and MARKER not in hook.read_text(encoding="utf-8", errors="replace"):
        raise SetupError(f"{hook} already exists and was not written by cleararch. Add this line to it:\n"
                         f"  {hook_command(root)}")
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(hook_script(root), encoding="utf-8")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return f"Installed pre-commit hook at {hook}"


def agents_section(root: Path) -> str:
    cfg = configstore.load(root)
    return TEMPLATE.read_text(encoding="utf-8").replace("{layers}", " -> ".join(f"`{l}`" for l in cfg.layers))


def write_agents_md(root: Path) -> str:
    path = root / "AGENTS.md"
    section = agents_section(root).strip() + "\n"
    if not path.exists():
        path.write_text(section, encoding="utf-8")
        return f"Created {path}"
    text = path.read_text(encoding="utf-8")
    start, end = text.find(BEGIN), text.find(END)
    if start >= 0 and end > start:
        new = text[:start] + section.rstrip("\n") + text[end + len(END):]
        verb = "Updated"
    elif start >= 0 or end >= 0:
        raise SetupError(f"{path} has only one cleararch marker; fix or remove it and run setup again")
    else:
        new = text.rstrip("\n") + "\n\n" + section
        verb = "Appended section to"
    if new == text:
        return f"{path} is up to date"
    path.write_text(new, encoding="utf-8")
    return f"{verb} {path}"


def run(root: Path, hook: bool = True, agents_md: bool = True) -> list[str]:
    from cleararch.core import service
    try:
        root, notes = service.prepare(root)  # creates arch.yml when the project has none
        configstore.load(root)
    except (config.ConfigError, service.ServiceError) as e:
        raise SetupError(str(e)) from e
    out = list(notes)
    if agents_md:
        out.append(write_agents_md(root))
    if hook:
        out.append(install_hook(root))
    out.append("Other agents that read a different file (for example CLAUDE.md) can reference AGENTS.md.")
    return out
