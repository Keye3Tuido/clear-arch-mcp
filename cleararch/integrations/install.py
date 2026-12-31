"""User-level install: copy cleararch into its home, write a launcher, register clients.

Layout of the home (``updates.default_home()``)::

    current.json              {"version": "..."}: the version the launcher starts
    versions/<version>/       one self-contained copy per version (cleararch/, VERSION)
    cleararch-launcher.py     stable entry point that agents' MCP configs point at
    bin/cleararch             shell shim for PATH and git hooks
    venv/                     Python with the MCP SDK (unless --python is given)
    python.json               {"python": "..."}: interpreter used by the shim and clients
    plugins/                  user-supplied language plugins, independent of versions
    plugin-trust/             local project grants, created on first use

The launcher reads ``current.json`` on every start. A managed MCP connection also
switches its worker after an update, without changing client configuration.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

from . import __version__, clients, running_package, updates

LAUNCHER = "cleararch-launcher.py"
MCP_REQUIREMENT = "mcp==2.3.0"

LAUNCHER_SOURCE = '''#!/usr/bin/env python3
"""cleararch launcher, written by `cleararch install`. Starts the version named in current.json."""
import json
import re
import sys
from pathlib import Path

home = Path(__file__).resolve().parent
versions = home / "versions"


def _key(v):
    m = re.match(r"(\\d+)\\.(\\d+)\\.(\\d+)", v)
    return tuple(map(int, m.groups())) if m else (0, 0, 0)


def _ok(v):
    return (versions / v / "cleararch" / "__init__.py").is_file()


try:
    version = json.loads((home / "current.json").read_text(encoding="utf-8"))["version"]
except (OSError, ValueError, KeyError):
    version = ""
if not _ok(version):  # fall back to the newest complete copy
    found = sorted((p.name for p in versions.iterdir() if _ok(p.name)), key=_key) if versions.is_dir() else []
    if not found:
        sys.exit("cleararch: no installed version found in " + str(versions) + "; run the installer again")
    version = found[-1]
sys.path.insert(0, str(versions / version))
from cleararch.commands import main  # noqa: E402

sys.exit(main())
'''


class InstallError(RuntimeError):
    pass


def _ignore(_dir: str, names: list[str]) -> set[str]:
    return {n for n in names if n == "__pycache__" or n.endswith((".pyc", ".pyo"))}


def copy_running(home: Path) -> str:
    """Copy the running package into ``versions/<version>`` (atomic). Returns the version."""
    version = __version__
    target = home / "versions" / version
    src = running_package()
    if src.parent.resolve() == target.resolve():
        return version
    (home / "versions").mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=home / "versions", prefix=f".{version}."))
    try:
        shutil.copytree(src, tmp / "cleararch", ignore=_ignore)
        (tmp / "VERSION").write_text(version + "\n", encoding="utf-8")
        if target.exists():
            shutil.rmtree(target)
        os.replace(tmp, target)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return version


def _has_mcp(python: str) -> bool:
    try:
        return subprocess.run([python, "-c", "import mcp.server"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def prepare_python(home: Path, python: str | None) -> str:
    """Interpreter for the MCP server: given, else ``home/venv`` with the MCP SDK installed."""
    if python:
        if not _has_mcp(python):
            raise InstallError(f"{python} cannot import the MCP SDK; install it there: {python} -m pip install '{MCP_REQUIREMENT}'")
        return python
    vdir = home / "venv"
    vpy = vdir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not vpy.exists() and _has_mcp(sys.executable):
        return sys.executable  # e.g. installed with pip install 'cleararch[mcp]': no second copy of the SDK
    if not vpy.exists():
        print(f"Creating a private Python environment for the MCP SDK in {vdir} (one-time, needs network)...",
              file=sys.stderr, flush=True)
        venv.EnvBuilder(with_pip=True, clear=False).create(vdir)
    if not _has_mcp(str(vpy)):
        print(f"Installing {MCP_REQUIREMENT} (one-time)...", file=sys.stderr, flush=True)
        proc = subprocess.run([str(vpy), "-m", "pip", "install", "--disable-pip-version-check", "-q", MCP_REQUIREMENT],
                              capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            if _has_mcp(sys.executable):
                return sys.executable
            raise InstallError("installing the MCP SDK failed:\n" + (proc.stderr or proc.stdout).strip()[-800:])
    return str(vpy)


def write_entry_points(home: Path, python: str) -> Path:
    launcher = home / LAUNCHER
    updates.atomic_write(launcher, LAUNCHER_SOURCE)
    updates.atomic_write(home / "python.json", json.dumps({"python": python}) + "\n")
    shim = home / "bin" / ("cleararch.cmd" if os.name == "nt" else "cleararch")
    if os.name == "nt":
        updates.atomic_write(shim, f'@"{python}" "{launcher}" %*\r\n')
    else:
        updates.atomic_write(shim, f'#!/bin/sh\nexec "{python}" "{launcher}" "$@"\n')
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return launcher


def install(home: Path | None = None, *, client_keys: list[str] | None = None,
            config_files: list[str] | tuple[str, ...] = (),
            python: str | None = None, register_clients: bool = True) -> list[str]:
    """Install the running version and register it. ``client_keys`` None means all detected clients."""
    home = home or updates.default_home()
    (home / "plugins").mkdir(parents=True, exist_ok=True)
    out = []
    version = copy_running(home)
    updates.set_current(home, version)
    out.append(f"Installed cleararch {version} in {home}")
    py = prepare_python(home, python)
    launcher = write_entry_points(home, py)
    out.append(f"Launcher: {py} {launcher}")
    if register_clients:
        out.extend(_register_clients(py, launcher, client_keys, config_files))
    bindir = home / "bin"
    if str(bindir) not in os.environ.get("PATH", "").split(os.pathsep):
        out.append(f"Optional: add {bindir} to PATH to use the cleararch command and git hooks everywhere.")
    return out


def _register_clients(py, launcher, client_keys, config_files) -> list[str]:
    out = []
    args = [str(launcher), "mcp"]
    targets = clients.detected() if client_keys is None else [clients.by_key(k) for k in client_keys]
    if client_keys is None and not targets and not config_files:
        out.append("No known agent client detected. Register the MCP server by hand: "
                   f'command "{py}", args {json.dumps(args)}')
    for c in targets:
        try:
            out.append(f"{c.title}: {clients.register(c, py, args)} ({c.config()})")
            if c.guidance:
                out.append(f"{c.title} guidance: {clients.write_guidance(c.guidance())} ({c.guidance()})")
        except clients.ClientError as e:
            out.append(f"{c.title}: skipped, {e}")
    for f in config_files:
        p = Path(f).expanduser()
        try:
            out.append(f"{p}: {clients.register_file(p, py, args)}")
        except clients.ClientError as e:
            out.append(f"{p}: skipped, {e}")
    out.append("Restart the agents (or reload their MCP servers) to load cleararch.")
    return out


def uninstall(home: Path | None = None, *, purge: bool = False) -> list[str]:
    home = home or updates.default_home()
    out = []
    for c in clients.CLIENTS:
        try:
            r = clients.unregister(c)
        except clients.ClientError as e:
            r = f"skipped, {e}"
        if r != "absent":
            out.append(f"{c.title}: {r}")
        if c.guidance:
            try:
                g = clients.remove_guidance(c.guidance())
            except (clients.ClientError, OSError) as e:
                g = f"skipped, {e}"
            if g != "absent":
                out.append(f"{c.title} guidance: {g}")
    if purge and home.exists():
        shutil.rmtree(home)
        out.append(f"Removed {home}")
    elif not out:
        out.append("No client registrations found.")
    return out


def status(home: Path | None = None) -> dict:
    home = home or updates.default_home()
    py = None
    try:
        py = json.loads((home / "python.json").read_text(encoding="utf-8"))["python"]
    except (OSError, ValueError, KeyError):
        pass
    return {"home": str(home), "running": __version__, "current": updates.current_version(home),
            "running_from_install": updates.installed_root(home) is not None, "python": py,
            "clients": {c.key: _registered(c) for c in clients.detected()}}


def _registered(c: clients.Client) -> bool:
    p = c.config()
    try:
        return p.exists() and LAUNCHER in p.read_text(encoding="utf-8")
    except OSError:
        return False
