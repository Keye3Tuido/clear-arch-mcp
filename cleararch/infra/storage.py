"""Filesystem implementation for project state, evidence and bounded source reads."""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Iterator

from cleararch.core.ports import LockTimeout


def default_home() -> Path:
    env = os.environ.get("CLEARARCH_HOME")
    if env:
        return Path(env).expanduser()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "cleararch"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "cleararch"


def text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def binary(path: Path) -> bytes:
    return path.read_bytes()


def lines(path: Path) -> Iterator[bytes]:
    with path.open("rb") as stream:
        yield from stream


def atomic_write(path: Path, data: bytes | str) -> None:
    """Publish only complete files, with temporary files on the same filesystem."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        if isinstance(data, str):
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(data)
        else:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def source(root: Path, relative: Path, limit: int) -> bytes:
    """Read a small regular file, rejecting symlinks in its relative path."""
    if relative.is_absolute() or ".." in relative.parts:
        return b""
    path = root
    try:
        for part in relative.parts[:-1]:
            path /= part
            if not stat.S_ISDIR(path.lstat().st_mode):
                return b""
        path /= relative.name
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return b""
        with path.open("rb") as stream:
            return stream.read(limit + 1)
    except OSError:
        return b""


def _document_path(root: Path, relative: Path) -> Path:
    if relative.is_absolute() or relative.drive or not relative.parts or ".." in relative.parts:
        raise ValueError("expected a relative project path")
    path = root / relative
    if path.resolve(strict=True) != path or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"not a regular project file: {relative}")
    return path


def document_digest(root: Path, relative: Path) -> str:
    digest = hashlib.sha256()
    with _document_path(root, relative).open("rb") as stream:
        for chunk in iter(lambda: stream.read(256 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def replace_document(root: Path, relative: Path, old: str, data: bytes) -> None:
    """Prepare in the same directory. Refuse stale plans and changes to shared file identities."""
    path = _document_path(root, relative)
    stat_before = path.stat()
    if stat_before.st_nlink != 1 or not stat_before.st_mode & stat.S_IWUSR:
        raise ValueError("read-only or hard-linked document; use a fresh output directory")
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        shutil.copymode(path, tmp)
        if document_digest(root, relative) != old or not os.path.samestat(stat_before, path.stat()):
            raise ValueError("document changed during review; preview again")
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def export_documents(root: Path, folder: Path, expected: dict[str, str], name: str, data: bytes) -> None:
    """Publish a complete directory only after verifying every reachable resource by content."""
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        stage = Path(tmp).resolve() / "collection"
        for path, digest in expected.items():
            relative = Path(path)
            src = _document_path(root, relative)
            dst = stage / relative
            dst.parent.mkdir(parents=True, exist_ok=True)
            if path == name:
                dst.write_bytes(data)
                shutil.copymode(src, dst)
                digest = hashlib.sha256(data).hexdigest()
            else:
                shutil.copyfile(src, dst)
            if document_digest(stage, relative) != digest:
                raise ValueError(f"resource changed during export: {path}")
        if folder.exists() or folder.is_symlink() or document_digest(root, Path(name)) != expected[name]:
            raise ValueError("output exists or source changed; preview again")
        stage.rename(folder)


class ConfigLock:
    """Serialises read-modify-write of arch.yml and the baseline across processes.

    The lock file holds the owner's pid and a random token. It is broken only when that
    pid no longer runs, and released only by the owner whose token is still in it, so a
    slow holder can never lose the lock to a waiter or delete someone else's lock.
    """

    def __init__(self, root: Path, wait: float = 60.0):
        self.path = root / ".cleararch" / "arch.lock"
        self.wait = wait

    @staticmethod
    def _alive(pid: int) -> bool:
        if sys.platform == "win32":  # os.kill would terminate the process on Windows
            import ctypes
            k32 = ctypes.windll.kernel32
            handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return k32.GetLastError() == 5  # access denied: it exists
            code = ctypes.c_ulong()
            ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
            k32.CloseHandle(handle)
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        return True

    def __enter__(self):
        import time
        import uuid
        self.path.parent.mkdir(parents=True, exist_ok=True)
        gi = self.path.parent / ".gitignore"
        lines = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
        if "arch.lock" not in lines:  # a lock left by a crash must never be committed
            gi.write_text("\n".join([*lines, "arch.lock"]) + "\n", encoding="utf-8")
        import socket
        self.token = f"{os.getpid()} {socket.gethostname()} {uuid.uuid4().hex}"
        deadline = time.time() + self.wait
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w") as f:
                    f.write(self.token)
                return self
            except FileExistsError:
                try:
                    owner = self.path.read_text().split()
                    same_host = len(owner) >= 2 and owner[1] == socket.gethostname()
                    gone = (same_host and owner[0].isdigit() and not self._alive(int(owner[0]))) or \
                        (not same_host and time.time() - self.path.stat().st_mtime > 3600)
                    if gone:  # owner process ended, or a lock from another host is an hour old
                        self.path.unlink()
                        continue
                except (OSError, ValueError):
                    pass
                if time.time() > deadline:
                    raise LockTimeout("another cleararch call is updating arch.yml; try again") from None
                time.sleep(0.05)

    def __exit__(self, *exc):
        try:
            if self.path.read_text() == self.token:
                self.path.unlink()
        except OSError:
            pass


def config_lock(root: Path, wait: float) -> ConfigLock:
    return ConfigLock(root, wait)
