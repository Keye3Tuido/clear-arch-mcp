"""Check GitHub Releases for a newer cleararch and install it into the user-level home.

An installed copy lives under ``<home>/versions/<version>/`` and ``<home>/current.json``
names the active one; the launcher reads it at every start. An update downloads the
release asset, verifies its SHA-256 (GitHub's asset digest) and its contents, extracts it
next to the running version and then switches ``current.json`` atomically. The running
process keeps its code; the new version takes effect the next time an agent starts the
MCP server. A copy run from source is never modified: it only reports a newer release.

Settings (``<home>/updates.json``): ``{"repository": "owner/name", "auto": true}``.
``CLEARARCH_NO_UPDATE=1`` disables network checks entirely.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cleararch.domain.version import __version__

REPOSITORY = "Keye3Tuido/clear-arch-mcp"
ASSET = "cleararch.zip"
TOP = "cleararch"
REQUIRED = ("VERSION", "cleararch/__init__.py", "cleararch/commands.py", "cleararch/core/service.py")
MAX_BYTES = 16 * 1024 * 1024
MAX_ENTRIES = 2000
THROTTLE_SECONDS = 600
DOWNLOAD_HOSTS = {"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(?:[.-]?(dev|a|b|rc)\.?(\d+)?)?$")

Fetch = Callable[[str, set, int], bytes]


class UpdateError(RuntimeError):
    pass


# ---------------------------------------------------------------- locations

def default_home() -> Path:
    env = os.environ.get("CLEARARCH_HOME")
    if env:
        return Path(env).expanduser()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "cleararch"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "cleararch"


def running_package() -> Path:
    return Path(__file__).resolve().parent.parent  # the cleararch package directory


def installed_root(home: Path) -> Path | None:
    """Version directory the running code came from, when it runs from ``home``."""
    pkg = running_package()
    versions = (home / "versions").resolve()
    return pkg.parent if versions in pkg.parents else None


def current_version(home: Path) -> str | None:
    try:
        return json.loads((home / "current.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def parse_version(value: str) -> tuple:
    m = _VERSION.fullmatch((value or "").strip())
    if not m:
        raise UpdateError(f"version must look like 1.2.3: {value!r}")
    major, minor, patch, pre, num = m.groups()
    rank = {"dev": 0, "a": 1, "b": 2, "rc": 3}.get(pre or "", 4)
    return int(major), int(minor), int(patch), rank, int(num or 0)


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def settings(home: Path) -> dict:
    out = {"repository": REPOSITORY, "auto": True}
    try:
        data = json.loads((home / "updates.json").read_text(encoding="utf-8"))
        if isinstance(data, dict):
            out.update({k: data[k] for k in ("repository", "auto") if k in data})
    except (OSError, ValueError):
        pass
    return out


# ---------------------------------------------------------------- network

class _Redirect(HTTPRedirectHandler):
    def __init__(self, allowed: set):
        self.allowed = allowed

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urlsplit(newurl)
        if u.scheme != "https" or u.hostname not in self.allowed or u.username or u.port not in (None, 443):
            raise UpdateError("release download was redirected to an unexpected host")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, allowed: set, limit: int) -> bytes:
    req = Request(url, headers={"User-Agent": f"cleararch/{__version__}",
                                "Accept": "application/vnd.github+json"})
    with build_opener(_Redirect(allowed)).open(req, timeout=6) as resp:
        data = resp.read(limit + 1)
    if len(data) > limit:
        raise UpdateError("release data is larger than allowed")
    return data


def _gh_api(endpoint: str) -> dict | None:
    gh = shutil.which("gh")
    if not gh:
        return None
    try:
        proc = subprocess.run([gh, "api", "--hostname", "github.com", endpoint], capture_output=True,
                              timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        return json.loads(proc.stdout)
    except ValueError:
        return None


def latest_release(repository: str, get: Fetch = fetch) -> dict | None:
    """Release metadata, or None when the repository has no release yet."""
    endpoint = f"repos/{repository}/releases/latest"
    try:
        return json.loads(get(f"https://api.github.com/{endpoint}", {"api.github.com"}, 1024 * 1024))
    except HTTPError as e:
        if e.code == 404:
            return None
        if e.code in (403, 429) and get is fetch:
            data = _gh_api(endpoint)  # authenticated, higher rate limit
            if data is not None:
                return data
            raise UpdateError(f"GitHub HTTP {e.code}: rate limit reached; try again later or log in with gh") from e
        raise UpdateError(f"GitHub HTTP {e.code}") from e
    except (URLError, TimeoutError, OSError) as e:
        raise UpdateError(f"cannot reach GitHub: {e}") from e


# ---------------------------------------------------------------- verification and install

def verify(data: bytes, tag: str, sha256: str) -> str:
    """Check digest, layout and version of a release bundle. Returns the bundle version."""
    if hashlib.sha256(data).hexdigest() != sha256:
        raise UpdateError("release package SHA-256 does not match the published digest")
    try:
        bundle = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise UpdateError("release package is not a valid zip file") from e
    with bundle:
        entries = bundle.infolist()
        if len(entries) > MAX_ENTRIES or sum(e.file_size for e in entries) > 4 * MAX_BYTES:
            raise UpdateError("release package is too large when extracted")
        for e in entries:
            p = PurePosixPath(e.filename)
            mode = stat.S_IFMT(e.external_attr >> 16)
            if (not p.parts or p.parts[0] != TOP or ".." in p.parts or "\\" in e.filename
                    or e.filename.startswith("/") or mode not in (0, stat.S_IFREG, stat.S_IFDIR)):
                raise UpdateError(f"release package has an invalid entry: {e.filename!r}")
        names = set(bundle.namelist())
        for req in REQUIRED:
            if f"{TOP}/{req}" not in names:
                raise UpdateError(f"release package is missing {req}")
        version = bundle.read(f"{TOP}/VERSION").decode("utf-8").strip()
        if parse_version(version) != parse_version(tag):
            raise UpdateError(f"release package version {version} does not match tag {tag}")
        if bundle.testzip() is not None:
            raise UpdateError("release package is corrupt")
    return version


def install_bundle(home: Path, data: bytes) -> str:
    """Extract a verified bundle to ``versions/<version>`` and make it current."""
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        version = bundle.read(f"{TOP}/VERSION").decode("utf-8").strip()
        target = home / "versions" / version
        if not (target / "cleararch" / "__init__.py").is_file():
            tmp = Path(tempfile.mkdtemp(dir=home / "versions" if (home / "versions").is_dir() else _mk(home / "versions"),
                                        prefix=f".{version}."))
            try:
                for e in bundle.infolist():
                    rel = PurePosixPath(e.filename).relative_to(TOP)
                    if not rel.parts:
                        continue
                    dest = tmp.joinpath(*rel.parts)
                    if e.is_dir():
                        dest.mkdir(parents=True, exist_ok=True)
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(bundle.read(e))
                if target.exists():
                    shutil.rmtree(target)
                os.replace(tmp, target)
            except BaseException:
                shutil.rmtree(tmp, ignore_errors=True)
                raise
    set_current(home, version)
    return version


def _mk(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


def set_current(home: Path, version: str) -> None:
    atomic_write(home / "current.json", json.dumps({"version": version}) + "\n")


class _Lock:
    """Cross-platform exclusive lock file; a lock older than 10 minutes counts as stale."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if time.time() - self.path.stat().st_mtime > 600:
                self.path.unlink()
        except OSError:
            pass
        try:
            self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise UpdateError("another cleararch update is in progress") from None
        return self

    def __exit__(self, *exc):
        os.close(self.fd)
        self.path.unlink(missing_ok=True)


# ---------------------------------------------------------------- check

def check(home: Path | None = None, *, apply: bool | None = None, force: bool = False,
          get: Fetch = fetch) -> dict:
    """Check for a newer release; install it when running from an installed copy.

    Returns ``{"status": ..., "current": ..., ...}`` with status one of ``disabled``,
    ``skipped`` (checked recently), ``no_release``, ``up_to_date``, ``available`` (newer
    release, not installed: running from source or auto updates off), ``updated``
    (installed; restart the MCP server to use it) or ``error``.
    """
    home = home or default_home()
    running = __version__
    base = {"current": running}
    if os.environ.get("CLEARARCH_NO_UPDATE"):
        return {**base, "status": "disabled"}
    cfg = settings(home)
    repo = cfg.get("repository")
    if not repo:
        return {**base, "status": "disabled"}
    if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        return {**base, "status": "error", "error": "updates.json repository must be owner/name"}
    if apply is None:
        apply = bool(cfg.get("auto", True)) and installed_root(home) is not None
    state_path = home / "update-state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not force and time.time() - float(state.get("checked_at", 0)) < THROTTLE_SECONDS:
        return {**base, "status": "skipped", "latest": state.get("latest")}
    try:
        release = latest_release(repo, get)
        _remember(state_path, None if release is None else release.get("tag_name"))
        if release is None:
            return {**base, "status": "no_release"}
        tag = str(release["tag_name"])
        installed = current_version(home)
        newest_local = max([v for v in (running, installed) if v], key=parse_version)
        if parse_version(tag) <= parse_version(newest_local):
            return {**base, "status": "up_to_date", "latest": tag,
                    **({"installed": installed} if installed and installed != running else {})}
        if not apply:
            return {**base, "status": "available", "latest": tag,
                    "how": "run: cleararch update (installed copy) or reinstall from the release"}
        asset = next((a for a in release.get("assets", []) if a.get("name") == ASSET), None)
        expected = f"https://github.com/{repo}/releases/download/{quote(tag, safe='')}/{ASSET}"
        digest = (asset or {}).get("digest") or ""
        if not asset or asset.get("browser_download_url") != expected or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise UpdateError(f"release {tag} has no {ASSET} asset with a SHA-256 digest")
        with _Lock(home / ".update.lock"):
            data = get(expected, DOWNLOAD_HOSTS, MAX_BYTES)
            verify(data, tag, digest[7:])
            version = install_bundle(home, data)
        return {**base, "status": "updated", "latest": tag, "installed": version,
                "how": "restart the MCP server (or the agent) to use the new version"}
    except (UpdateError, KeyError, TypeError, ValueError, OSError) as e:
        return {**base, "status": "error", "error": str(e) or type(e).__name__}


def _remember(path: Path, latest: str | None) -> None:
    try:
        atomic_write(path, json.dumps({"checked_at": time.time(), "latest": latest,
                                       "at": _dt.datetime.now(_dt.timezone.utc).isoformat()}) + "\n")
    except OSError:
        pass


def summary(result: dict) -> str | None:
    """One line for agents and people, or None when there is nothing to say."""
    s = result.get("status")
    if s == "updated":
        return f"cleararch {result['installed']} was installed; restart the MCP server to use it."
    if s == "available":
        return f"cleararch {result['latest']} is available (running {result['current']})."
    return None
