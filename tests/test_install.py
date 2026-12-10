"""Update checks, user-level install and client registration. No network: GitHub is faked."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

import cleararch
from cleararch.adapters import clients, install, updates

REPO = Path(__file__).resolve().parent.parent


def bundle(version: str, extra: dict | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("cleararch/VERSION", version + "\n")
        for p in (REPO / "cleararch").rglob("*.py"):
            if "__pycache__" not in p.parts:
                text = p.read_text()
                if p.name == "__init__.py" and p.parent.name == "cleararch":
                    text = text.replace(cleararch.__version__, version)
                z.writestr(f"cleararch/{p.relative_to(REPO).as_posix()}", text)
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return buf.getvalue()


def fake_github(tag: str | None, data: bytes = b"", digest: str | None = None):
    calls = []

    def get(url, allowed, limit):
        calls.append(url)
        if "api.github.com" in url:
            if tag is None:
                raise HTTPError(url, 404, "Not Found", {}, None)
            asset = {"name": updates.ASSET, "digest": digest or "sha256:" + hashlib.sha256(data).hexdigest(),
                     "browser_download_url": f"https://github.com/{updates.REPOSITORY}/releases/download/{tag}/{updates.ASSET}"}
            return json.dumps({"tag_name": tag, "assets": [asset]}).encode()
        return data
    get.calls = calls
    return get


class HomeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name) / "home"
        self.user = Path(self._tmp.name) / "user"
        self.user.mkdir()
        self._env = mock.patch.dict(os.environ, {"CLEARARCH_HOME": str(self.home), "HOME": str(self.user)})
        self._env.start()
        os.environ.pop("CLEARARCH_NO_UPDATE", None)

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()


class UpdateCheckTest(HomeCase):
    def test_version_order(self):
        v = updates.parse_version
        self.assertLess(v("0.1.0.dev0"), v("0.1.0"))
        self.assertLess(v("0.1.0rc1"), v("v0.1.0"))
        self.assertLess(v("0.1.9"), v("0.2.0"))

    def test_no_release_and_up_to_date(self):
        self.assertEqual(updates.check(self.home, force=True, get=fake_github(None))["status"], "no_release")
        self.assertEqual(updates.check(self.home, force=True, get=fake_github(cleararch.__version__))["status"],
                         "up_to_date")

    def test_source_checkout_only_reports(self):
        r = updates.check(self.home, force=True, get=fake_github("v9.0.0", bundle("9.0.0")))
        self.assertEqual((r["status"], r["latest"]), ("available", "v9.0.0"))
        self.assertFalse((self.home / "versions").exists())

    def test_installs_and_switches_current(self):
        get = fake_github("v9.0.0", bundle("9.0.0"))
        r = updates.check(self.home, force=True, apply=True, get=get)
        self.assertEqual((r["status"], r["installed"]), ("updated", "9.0.0"))
        self.assertEqual(updates.current_version(self.home), "9.0.0")
        self.assertTrue((self.home / "versions/9.0.0/cleararch/core/service.py").is_file())
        self.assertIn("restart", updates.summary(r))

    def test_throttle_and_disable(self):
        get = fake_github(cleararch.__version__)
        updates.check(self.home, force=True, get=get)
        self.assertEqual(updates.check(self.home, get=get)["status"], "skipped")
        with mock.patch.dict(os.environ, {"CLEARARCH_NO_UPDATE": "1"}):
            self.assertEqual(updates.check(self.home, force=True, get=get)["status"], "disabled")

    def test_rejects_bad_packages(self):
        cases = {
            "digest": fake_github("v9.0.0", bundle("9.0.0"), digest="sha256:" + "0" * 64),
            "version": fake_github("v9.0.0", bundle("8.0.0")),
            "path": fake_github("v9.0.0", bundle("9.0.0", {"cleararch/../evil.py": "x"})),
            "top": fake_github("v9.0.0", bundle("9.0.0", {"other/x.py": "x"})),
        }
        for name, get in cases.items():
            with self.subTest(name):
                r = updates.check(self.home, force=True, apply=True, get=get)
                self.assertEqual(r["status"], "error", r)
                self.assertIsNone(updates.current_version(self.home))

    def test_network_error_is_reported_not_raised(self):
        def boom(url, allowed, limit):
            raise OSError("offline")
        r = updates.check(self.home, force=True, get=boom)
        self.assertEqual(r["status"], "error")


class ClientConfigTest(HomeCase):
    LAUNCHER = "/x/cleararch-launcher.py"

    def test_json_add_update_keep_others_and_backup(self):
        cfg = self.user / ".cursor" / "mcp.json"
        cfg.parent.mkdir()
        cfg.write_text('{"mcpServers": {"other": {"command": "o"}}, "theme": "dark"}')
        self.assertEqual(clients.register_json(cfg, "py", [self.LAUNCHER, "mcp"]), "added")
        self.assertEqual(clients.register_json(cfg, "py", [self.LAUNCHER, "mcp"]), "unchanged")
        self.assertEqual(clients.register_json(cfg, "py2", [self.LAUNCHER, "mcp"]), "updated")
        data = json.loads(cfg.read_text())
        self.assertEqual(data["theme"], "dark")
        self.assertEqual(data["mcpServers"]["other"], {"command": "o"})
        self.assertEqual(data["mcpServers"]["cleararch"]["command"], "py2")
        self.assertTrue(list(cfg.parent.glob("mcp.json.cleararch-backup-*")))
        self.assertEqual(clients.unregister_json(cfg), "removed")
        self.assertNotIn("cleararch", json.loads(cfg.read_text())["mcpServers"])

    def test_json_foreign_entry_and_invalid_file_untouched(self):
        cfg = self.user / "a.json"
        cfg.write_text('{"mcpServers": {"cleararch": {"command": "someone-else"}}}')
        with self.assertRaises(clients.ClientError):
            clients.register_json(cfg, "py", [self.LAUNCHER, "mcp"])
        bad = self.user / "b.json"
        bad.write_text("{not json")
        with self.assertRaises(clients.ClientError):
            clients.register_json(bad, "py", [self.LAUNCHER, "mcp"])
        self.assertEqual(bad.read_text(), "{not json")

    def test_toml_preserves_other_tables(self):
        cfg = self.user / "config.toml"
        cfg.write_text('model = "x"\n\n[mcp_servers.other]\ncommand = "o"\n\n[mcp_servers.other.tools."a.b"]\nx = 1\n')
        self.assertEqual(clients.register_toml(cfg, "py", [self.LAUNCHER, "mcp"]), "added")
        self.assertEqual(clients.register_toml(cfg, "py", [self.LAUNCHER, "mcp"]), "unchanged")
        text = cfg.read_text()
        self.assertIn('[mcp_servers.other.tools."a.b"]', text)
        self.assertIn('[mcp_servers.cleararch]\ncommand = "py"', text)
        self.assertEqual(clients.unregister_toml(cfg), "removed")
        self.assertNotIn("cleararch", cfg.read_text())
        self.assertIn('model = "x"', cfg.read_text())


class LegacyTest(HomeCase):
    def test_install_removes_old_archcheck_entries(self):
        (self.user / ".codex").mkdir()
        cfg = self.user / ".codex" / "config.toml"
        cfg.write_text('[mcp_servers.archcheck]\ncommand = "py"\nargs = ["/old/archcheck-launcher.py", "mcp"]\n'
                       '\n[mcp_servers.other]\ncommand = "o"\n')
        with mock.patch.object(install, "prepare_python", return_value=sys.executable):
            lines = install.install(self.home)
        self.assertTrue(any("removed the old 'archcheck' entry" in l for l in lines), lines)
        text = cfg.read_text()
        self.assertNotIn("[mcp_servers.archcheck]", text)
        self.assertIn("[mcp_servers.cleararch]", text)
        self.assertIn("[mcp_servers.other]", text)

    def test_foreign_archcheck_entry_is_kept(self):
        cfg = self.user / "x.json"
        cfg.write_text('{"mcpServers": {"archcheck": {"command": "archcheck", "args": ["serve"]}}}')
        self.assertEqual(clients.unregister_json(cfg, *clients.LEGACY), "absent")
        self.assertIn("archcheck", json.loads(cfg.read_text())["mcpServers"])


class InstallTest(HomeCase):
    def test_install_registers_detected_clients_and_launcher_runs(self):
        (self.user / ".codex").mkdir()
        (self.user / ".cursor").mkdir()
        with mock.patch.object(install, "prepare_python", return_value=sys.executable):
            lines = install.install(self.home)
        self.assertTrue(any(l.startswith("Codex: added") for l in lines), lines)
        self.assertTrue(any(l.startswith("Cursor: added") for l in lines), lines)
        self.assertFalse((self.user / ".claude.json").exists())  # not detected, not touched
        self.assertEqual(updates.current_version(self.home), cleararch.__version__)
        launcher = self.home / install.LAUNCHER
        self.assertIn(str(launcher), (self.user / ".codex" / "config.toml").read_text())
        env = {**os.environ, "CLEARARCH_NO_UPDATE": "1"}
        env.pop("PYTHONPATH", None)
        r = subprocess.run([sys.executable, "-I", str(launcher), "--version"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(cleararch.__version__, r.stdout)
        # The installed copy is what the launcher imports.
        r = subprocess.run([sys.executable, "-I", "-c",
                            f"import runpy,sys;sys.argv=['x','status'];runpy.run_path({str(launcher)!r},run_name='__main__')"],
                           capture_output=True, text=True, env=env)
        self.assertTrue(json.loads(r.stdout)["running_from_install"], r.stdout + r.stderr)

    def test_launcher_uses_updated_version(self):
        with mock.patch.object(install, "prepare_python", return_value=sys.executable):
            install.install(self.home, register_clients=False)
        updates.check(self.home, force=True, apply=True, get=fake_github("v9.0.0", bundle("9.0.0")))
        env = {**os.environ, "CLEARARCH_NO_UPDATE": "1"}
        env.pop("PYTHONPATH", None)
        r = subprocess.run([sys.executable, "-I", str(self.home / install.LAUNCHER), "--version"],
                           capture_output=True, text=True, env=env)
        self.assertIn("9.0.0", r.stdout, r.stderr)

    def test_uninstall(self):
        (self.user / ".gemini").mkdir()
        with mock.patch.object(install, "prepare_python", return_value=sys.executable):
            install.install(self.home)
        lines = install.uninstall(self.home, purge=True)
        self.assertIn("Gemini CLI: removed", lines)
        self.assertFalse(self.home.exists())


class ReleaseBuildTest(unittest.TestCase):
    def test_build_release_bundle_verifies(self):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, str(REPO / "scripts/build_release.py"), "--out-dir", d],
                               capture_output=True, text=True)
            out = Path(d) / "cleararch.zip"
            self.assertEqual(r.returncode, 0, r.stderr)
            data = out.read_bytes()
            v = updates.verify(data, cleararch.__version__, hashlib.sha256(data).hexdigest())
            self.assertEqual(v, cleararch.__version__)
            self.assertFalse(any(n.endswith(".pyc") for n in zipfile.ZipFile(out).namelist()))
            legacy = zipfile.ZipFile(Path(d) / "clear-archcheck.zip").namelist()
            for need in ("clear-archcheck/VERSION", "clear-archcheck/archcheck/adapters/cli.py",
                         "clear-archcheck/archcheck/core/service.py", "clear-archcheck/cleararch/core/service.py"):
                self.assertIn(need, legacy)


if __name__ == "__main__":
    unittest.main()
