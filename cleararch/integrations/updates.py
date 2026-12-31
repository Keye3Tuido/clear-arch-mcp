"""Check release channels and install verified versions into the user-level home.

An installed copy lives under ``<home>/versions/<version>/`` and ``<home>/current.json``
names the active one. The MCP supervisor stages the new version alongside the running
one and checks the replacement server before switching. Source checkouts only report.

Use the newest available version, preferring PyPI, npm and GitHub in that order
for the same version. Every source publishes a digest that is checked: the
SHA-256 of the PyPI wheel, the npm ``integrity`` (SHA-512) and the GitHub asset digest.

Settings (``<home>/updates.json``): ``{"repository": "owner/name", "auto": true,
"sources": ["pypi", "npm", "github"]}``.
``CLEARARCH_NO_UPDATE=1`` disables network checks entirely.
"""
from __future__ import annotations

import base64
import datetime as _dt
import hashlib
import io
import tarfile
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
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cleararch.core import ports

from . import __version__, running_package

REPOSITORY = "Keye3Tuido/clear-arch-mcp"
ASSET = "cleararch.zip"
TOP = "cleararch"
REQUIRED = ("VERSION", "cleararch/__init__.py", "cleararch/commands.py", "cleararch/core/service.py")
PACKAGE = "cleararch"
SOURCES = ("pypi", "npm", "github")
PYPI_HOSTS = {"pypi.org", "files.pythonhosted.org"}
NPM_HOSTS = {"registry.npmjs.org"}
MAX_BYTES = 16 * 1024 * 1024
MAX_ENTRIES = 2000
THROTTLE_SECONDS = 600
RETRY_SECONDS = 30
DOWNLOAD_HOSTS = {"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(?:[.-]?(dev|a|b|rc)\.?(\d+)?)?$")


class Fetch(Protocol):
    """Transport shared by the release providers and their offline test doubles.

    Redirects must stay on allowed HTTPS hosts. Reject responses larger than limit
    bytes instead of returning truncated metadata or packages.
    """

    def __call__(self, url: str, allowed: set[str], limit: int, /) -> bytes: ...


class UpdateError(RuntimeError):
    pass


# ---------------------------------------------------------------- locations

def default_home() -> Path:
    return ports.storage().default_home()


def installed_root(home: Path) -> Path | None:
    """Version directory the running code came from, when it runs from ``home``."""
    pkg = running_package()
    versions = (home / "versions").resolve()
    return pkg.parent if versions in pkg.parents else None


def current_version(home: Path) -> str | None:
    try:
        version = json.loads((home / "current.json").read_text(encoding="utf-8"))["version"]
        return version if isinstance(version, str) and _VERSION.fullmatch(version) else None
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
    out = {"repository": REPOSITORY, "auto": True, "sources": list(SOURCES)}
    try:
        data = json.loads((home / "updates.json").read_text(encoding="utf-8"))
        if isinstance(data, dict):
            out.update({k: data[k] for k in ("repository", "auto", "sources") if k in data})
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


def _download(get: Fetch, url: str, allowed: set[str], limit: int) -> bytes:
    try:
        return get(url, allowed, limit)
    except HTTPError as exc:
        # HTTPError owns the response stream even when a provider falls back on 404.
        exc.close()
        raise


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
        return json.loads(_download(get, f"https://api.github.com/{endpoint}", {"api.github.com"}, 1024 * 1024))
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
    except zipfile.BadZipFile as exc:
        raise UpdateError("release package is not a valid zip file") from exc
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


def _safe(name: str) -> PurePosixPath:
    p = PurePosixPath(name)
    if name.startswith("/") or "\\" in name or ".." in p.parts or not p.parts:
        raise UpdateError(f"package has an invalid entry: {name!r}")
    return p


def _package_files(data: bytes, kind: str) -> dict[str, bytes]:
    """Files of the ``cleararch`` package inside a downloaded archive, keyed by their path
    below the version directory (``cleararch/...``, plus ``VERSION``)."""
    if kind == "npm":
        return _npm_files(data)
    return _zip_files(data, kind)


def _npm_files(data: bytes) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    total = 0
    try:
        tar = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except tarfile.TarError as exc:
        raise UpdateError("npm package is not a valid tarball") from exc
    with tar:
        members = tar.getmembers()
        if len(members) > MAX_ENTRIES:
            raise UpdateError("npm package has too many entries")
        for m in members:
            p = _safe(m.name)
            if m.isdir():
                continue
            if not m.isfile():
                raise UpdateError(f"npm package has a link or special file: {m.name!r}")
            if p.parts[0] != "package" or len(p.parts) < 2:
                continue
            rel = PurePosixPath(*p.parts[1:])
            if rel.parts[0] == PACKAGE or str(rel) == "VERSION":
                total += m.size
                if total > 4 * MAX_BYTES:
                    raise UpdateError("package is too large when extracted")
                member = tar.extractfile(m)
                if member is None:
                    raise UpdateError(f"cannot read npm package entry: {m.name!r}")
                with member:
                    out[str(rel)] = member.read()
    return out


def _zip_files(data: bytes, kind: str) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    total = 0
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise UpdateError("package is not a valid zip file") from exc
    with z:
        entries = z.infolist()
        if len(entries) > MAX_ENTRIES:
            raise UpdateError("package has too many entries")
        for e in entries:
            p = _safe(e.filename)
            mode = stat.S_IFMT(e.external_attr >> 16)
            if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise UpdateError(f"package has a link or special file: {e.filename!r}")
            if e.is_dir():
                continue
            if kind == "github":
                if p.parts[0] != TOP:
                    raise UpdateError(f"release package has an invalid entry: {e.filename!r}")
                rel = PurePosixPath(*p.parts[1:])
            else:  # wheel: package at the top, metadata in *.dist-info
                rel = p
                if rel.parts[0] != PACKAGE:
                    continue
            total += e.file_size
            if total > 4 * MAX_BYTES:
                raise UpdateError("package is too large when extracted")
            out[str(rel)] = z.read(e)
        if z.testzip() is not None:
            raise UpdateError("package is corrupt")
    return out


def check_files(files: dict[str, bytes], version: str) -> dict[str, bytes]:
    if "VERSION" not in files:
        files = {**files, "VERSION": (version + "\n").encode()}
    for req in REQUIRED:
        if req not in files:
            raise UpdateError(f"package is missing {req}")
    inner = files["VERSION"].decode("utf-8").strip()
    if parse_version(inner) != parse_version(version):
        raise UpdateError(f"package version {inner} does not match the published version {version}")
    return files


def install_files(home: Path, files: dict[str, bytes], *, stage_only: bool = False) -> str:
    """Write verified files. Managed MCP workers must pass startup before activation."""
    version = files["VERSION"].decode("utf-8").strip()
    parse_version(version)
    target = home / "versions" / version
    if target.is_symlink():
        raise UpdateError("version directory may not be a link")
    # An interrupted or failed staging attempt can leave an incomplete copy.
    if not all((target / rel).is_file() and (target / rel).read_bytes() == data
               for rel, data in files.items()):
        tmp = Path(tempfile.mkdtemp(dir=_mk(home / "versions"), prefix=f".{version}."))
        try:
            for rel, data in files.items():
                dest = tmp.joinpath(*PurePosixPath(rel).parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            if target.exists():
                shutil.rmtree(target)
            os.replace(tmp, target)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
    if not stage_only:
        set_current(home, version)
        prune(home, keep=2)
    return version


def prune(home: Path, keep: int = 2) -> list[str]:
    """Remove old version directories, keeping the current one and the newest ``keep``."""
    vdir = home / "versions"
    cur = current_version(home)
    try:
        names = [p.name for p in vdir.iterdir() if p.is_dir() and not p.name.startswith(".")]
        names.sort(key=lambda n: parse_version(n) if _VERSION.fullmatch(n) else (0,))
    except (OSError, UpdateError):
        return []
    removed = []
    for n in names[:-keep] if len(names) > keep else []:
        if n != cur:
            shutil.rmtree(vdir / n, ignore_errors=True)
            removed.append(n)
    return removed


def install_bundle(home: Path, data: bytes) -> str:
    """Install a verified GitHub release bundle (kept for the bundle format checks in verify)."""
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        version = bundle.read(f"{TOP}/VERSION").decode("utf-8").strip()
    return install_files(home, check_files(_package_files(data, "github"), version))


# ---------------------------------------------------------------- sources

def _pypi(get: Fetch) -> dict | None:
    try:
        data = json.loads(_download(get, f"https://pypi.org/pypi/{PACKAGE}/json", PYPI_HOSTS, 4 * 1024 * 1024))
    except HTTPError as e:
        if e.code == 404:
            return None
        raise UpdateError(f"PyPI HTTP {e.code}") from e
    version = str(data["info"]["version"])
    wheel = next((u for u in data.get("urls", []) if u.get("packagetype") == "bdist_wheel"
                  and str(u.get("filename", "")).endswith("-py3-none-any.whl")), None)
    if not wheel or not re.fullmatch(r"[0-9a-f]{64}", (wheel.get("digests") or {}).get("sha256", "")):
        raise UpdateError(f"PyPI release {version} has no universal wheel with a SHA-256 digest")
    if urlsplit(wheel["url"]).hostname not in PYPI_HOSTS:
        raise UpdateError("PyPI wheel URL is on an unexpected host")
    return {"source": "pypi", "version": version, "url": wheel["url"], "kind": "wheel",
            "check": ("sha256", wheel["digests"]["sha256"])}


def _npm(get: Fetch) -> dict | None:
    try:
        data = json.loads(_download(get, f"https://registry.npmjs.org/{PACKAGE}/latest", NPM_HOSTS, 1024 * 1024))
    except HTTPError as e:
        if e.code == 404:
            return None
        raise UpdateError(f"npm HTTP {e.code}") from e
    version = str(data["version"])
    dist = data.get("dist") or {}
    integrity = str(dist.get("integrity") or "")
    if not integrity.startswith("sha512-") or urlsplit(str(dist.get("tarball", ""))).hostname not in NPM_HOSTS:
        raise UpdateError(f"npm release {version} has no tarball with a SHA-512 integrity")
    return {"source": "npm", "version": version, "url": dist["tarball"], "kind": "npm",
            "check": ("sha512b64", integrity[7:])}


def _github(repo: str, get: Fetch) -> dict | None:
    release = latest_release(repo, get)
    if release is None:
        return None
    tag = str(release["tag_name"])
    asset = next((a for a in release.get("assets", []) if a.get("name") == ASSET), None)
    expected = f"https://github.com/{repo}/releases/download/{quote(tag, safe='')}/{ASSET}"
    digest = (asset or {}).get("digest") or ""
    if not asset or asset.get("browser_download_url") != expected or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise UpdateError(f"release {tag} has no {ASSET} asset with a SHA-256 digest")
    return {"source": "github", "version": tag.lstrip("v"), "url": expected, "kind": "github",
            "check": ("sha256", digest[7:])}


def _verified(get: Fetch, rel: dict) -> dict[str, bytes]:
    hosts = {"pypi": PYPI_HOSTS, "npm": NPM_HOSTS, "github": DOWNLOAD_HOSTS}[rel["source"]]
    data = _download(get, rel["url"], hosts, MAX_BYTES)
    algo, expected = rel["check"]
    if algo == "sha256":
        ok = hashlib.sha256(data).hexdigest() == expected
    else:
        ok = base64.b64encode(hashlib.sha512(data).digest()).decode() == expected
    if not ok:
        raise UpdateError(f"{rel['source']} package digest does not match the published digest")
    return check_files(_package_files(data, rel["kind"]), rel["version"])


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

def activate(home: Path, version: str) -> None:
    """Commit a tested replacement without undoing a concurrent newer update."""
    with _Lock(home / ".update.lock"):
        current = current_version(home)
        if current and parse_version(current) > parse_version(version):
            raise UpdateError(f"another server already installed {current}")
        if current != version:
            set_current(home, version)
        _remember(home / "update-state.json", version)
        prune(home)


def check(home: Path | None = None, *, apply: bool | None = None, force: bool = False,
          get: Fetch = fetch, stage_only: bool = False) -> dict:
    """Check for a newer release; install it when running from an installed copy.

    Returns ``{"status": ..., "current": ..., ...}`` with status one of ``disabled``,
    ``skipped`` (checked recently), ``no_release``, ``up_to_date``, ``available`` (newer
    release, not installed: running from source or auto updates off), ``staged``
    (awaiting worker startup), ``updated`` (activated) or ``error``.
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
    installed = current_version(home)
    if installed and installed != running:
        base["installed"] = installed
    newest_local = max([v for v in (running, installed) if v], key=parse_version)
    state_path = home / "update-state.json"
    cached = _recent_check(state_path, newest_local, force)
    if cached:
        return {**base, **cached}
    sources = [s for s in cfg.get("sources") or SOURCES if s in SOURCES]
    if not sources:
        return {**base, "status": "error", "error": "no supported release sources configured"}
    found, errors = _query_sources(sources, repo, get)
    return _resolve_update(home, state_path, newest_local, found, errors, base, get, apply, stage_only)


def _recent_check(state_path: Path, newest_local: str, force: bool) -> dict | None:
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        age = time.time() - float(state["checked_at"])
        pending = state.get("latest") and parse_version(state["latest"]) > parse_version(newest_local)
        if not force and not pending and 0 <= age < THROTTLE_SECONDS:
            return {"status": "skipped", "latest": state.get("latest"),
                    "retry_after": THROTTLE_SECONDS - age}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UpdateError):
        return None
    return None


def _query_sources(sources: list[str], repo: str, get: Fetch) -> tuple[list[dict], list[str]]:
    errors: list[str] = []
    found: list[dict] = []
    for name in sources:
        try:
            rel = _pypi(get) if name == "pypi" else _npm(get) if name == "npm" else _github(repo, get)
            if rel is not None:
                parse_version(rel["version"])
        except (UpdateError, KeyError, TypeError, ValueError, AttributeError, OSError) as e:
            errors.append(f"{name}: {e}")
            continue
        if rel is not None:
            found.append(rel)
    return found, errors


def _resolve_update(home: Path, state_path: Path, newest_local: str, found: list[dict], errors: list[str],
                    base: dict, get: Fetch, apply: bool, stage_only: bool) -> dict:
    if not found:
        if errors:
            _remember(state_path, None, retry=True)
            return {**base, "status": "error", "error": "; ".join(errors)}
        _remember(state_path, None)
        return {**base, "status": "no_release"}
    latest = max(found, key=lambda r: parse_version(r["version"]))["version"]
    if parse_version(latest) <= parse_version(newest_local):
        _remember(state_path, latest, retry=bool(errors))
        return {**base, "status": "up_to_date", "latest": latest,
                "sources": {r["source"]: r["version"] for r in found},
                **({"errors": errors} if errors else {})}
    # A forced check may have found a new release inside the previous success window.
    # Until installation succeeds it must not suppress the next automatic attempt.
    _remember(state_path, latest, retry=True)
    if not apply:
        return {**base, "status": "available", "latest": latest, **({"errors": errors} if errors else {}),
                "how": "run: cleararch update (installed copy) or pip install -U cleararch"}
    return _install_latest(home, state_path, latest, found, errors, base, get, stage_only)


def _install_latest(home: Path, state_path: Path, latest: str, found: list[dict], errors: list[str],
                    base: dict, get: Fetch, stage_only: bool) -> dict:
    # Prefer the source order (PyPI, npm, GitHub) among sources that have the newest version.
    for rel in [r for r in found if parse_version(r["version"]) == parse_version(latest)]:
        try:
            files = _verified(get, rel)
            with _Lock(home / ".update.lock"):
                current = current_version(home)
                if current and parse_version(current) >= parse_version(latest):
                    return {**base, "status": "up_to_date", "latest": latest, "installed": current}
                version = install_files(home, files, stage_only=stage_only)
            if stage_only:
                return {**base, "status": "staged", "latest": version, "source": rel["source"]}
            _remember(state_path, version)
            return {**base, "status": "updated", "latest": latest, "installed": version, "source": rel["source"],
                    "how": "restart the MCP server (or the agent) to use the new version"}
        except (UpdateError, KeyError, TypeError, ValueError, OSError) as e:
            errors.append(f"{rel['source']}: {e}")
    return {**base, "status": "error", "latest": latest, "error": "; ".join(errors)}


def _remember(path: Path, latest: str | None, *, retry: bool = False) -> None:
    try:
        atomic_write(path, json.dumps({"checked_at": 0 if retry else time.time(), "latest": latest,
                                       "at": _dt.datetime.now(_dt.timezone.utc).isoformat()}) + "\n")
    except OSError:
        pass


def summary(result: dict) -> str | None:
    """One line for agents and people, or None when there is nothing to say."""
    s = result.get("status")
    if s == "error":
        return f"cleararch update failed: {result.get('error', 'unknown error')}"
    if s in ("skipped", "up_to_date") and result.get("installed") and result["installed"] != result["current"]:
        return f"cleararch {result['installed']} installed; restart pending (running {result['current']})."
    if s == "updated":
        return f"cleararch {result['installed']} was installed; restart the MCP server to use it."
    if s == "available":
        return f"cleararch {result['latest']} is available (running {result['current']})."
    if result.get("errors"):
        return "cleararch update check incomplete: " + "; ".join(result["errors"])
    return None


def sync_guidance() -> list[str]:
    """An old supervisor can activate a new worker. Only sync once it is current."""
    if os.environ.get("CLEARARCH_NO_UPDATE"):
        return []
    home = default_home()
    if not installed_root(home) or current_version(home) != __version__ or not settings(home).get("auto"):
        return []
    from . import clients
    try:
        with _Lock(home / ".update.lock"):
            if current_version(home) == __version__:
                return clients.refresh_managed_guidance(home)
    except (OSError, UnicodeError, UpdateError) as exc:
        return [f"ClearArch guidance not refreshed: {exc}"]
    return []
