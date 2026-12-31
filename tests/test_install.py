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
from cleararch.integrations import clients, install, updates
from tests.test_core import environment

REPO = Path(__file__).resolve().parent.parent


def bundle(version: str, extra: dict | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("cleararch/VERSION", version + "\n")
        for p in (REPO / "cleararch").rglob("*.py"):
            if "__pycache__" not in p.parts:
                text = p.read_text(encoding="utf-8")
                if p.name == "version.py" and p.parent.name == "domain":
                    text = text.replace(cleararch.__version__, version)
                z.writestr(f"cleararch/{p.relative_to(REPO).as_posix()}", text)
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return buf.getvalue()


def fake_github(tag: str | None, data: bytes = b"", digest: str | None = None):
    calls = []

    def get(url, allowed, limit):
        calls.append(url)
        if "pypi.org/pypi/" in url or "registry.npmjs.org/" in url:
            raise HTTPError(url, 404, "Not Found", {}, None)  # not published there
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
        self._env = environment(CLEARARCH_HOME=str(self.home), HOME=str(self.user),
                                CLEARARCH_NO_UPDATE=None, CLEARARCH_PLUGIN_PATH=None)
        self._env.__enter__()
        self.addCleanup(self._env.__exit__, None, None, None)

    def tearDown(self):
        self._tmp.cleanup()


class UpdateCheckTest(HomeCase):
    def test_each_provider_closes_the_error_response_before_fallback(self):
        responses = []

        def missing(url, allowed, limit):
            error = HTTPError(url, 404, "Not Found", {}, io.BytesIO(b"missing"))
            responses.append(error)  # keep a reference so GC cannot close it for us
            raise error

        result = updates.check(self.home, force=True, get=missing)
        self.assertEqual(result["status"], "no_release")
        self.assertEqual(len(responses), 3)
        self.assertTrue(all(error.closed for error in responses))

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
        self.assertEqual((r["status"], r["latest"]), ("available", "9.0.0"))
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
        with environment(CLEARARCH_NO_UPDATE="1"):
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

    def test_failed_or_check_only_does_not_delay_installation(self):
        good = fake_github("v9.0.0", bundle("9.0.0"))
        bad = fake_github("v9.0.0", b"invalid")
        for case, get, apply in [("failed", bad, True), ("check-only", good, False)]:
            with self.subTest(case=case):
                home = self.home / case
                updates.check(home, get=fake_github(cleararch.__version__))
                result = updates.check(home, apply=apply, force=True, get=get)
                self.assertIn(result["status"], ("error", "available"))
                self.assertIsNotNone(updates.summary(result))
                self.assertEqual(updates.check(home, apply=True, get=good)["status"], "updated")
                again = updates.check(home, apply=True, get=good)
                self.assertIn("9.0.0", updates.summary(again))

    def test_retry_after_offline_and_malformed_cache(self):
        self.home.mkdir()
        state = self.home / "update-state.json"
        state.write_text('{"checked_at": "broken"}')
        failed = updates.check(self.home, get=mock.Mock(side_effect=OSError("offline")))
        self.assertIn("offline", updates.summary(failed))
        self.assertEqual(updates.check(self.home, get=fake_github(cleararch.__version__))["status"], "up_to_date")

    def test_staging_does_not_activate_an_unproven_version(self):
        get = fake_github("v9.0.0", bundle("9.0.0"))
        result = updates.check(self.home, get=get, apply=True, stage_only=True)
        self.assertEqual(result["status"], "staged")
        self.assertIsNone(updates.current_version(self.home))
        self.assertTrue((self.home / "versions/9.0.0/cleararch/__init__.py").is_file())
        damaged = self.home / "versions/9.0.0/cleararch/core/service.py"
        damaged.unlink()
        self.assertEqual(updates.check(self.home, get=get, apply=True, stage_only=True)["status"], "staged")
        self.assertTrue(damaged.is_file())
        self.assertIsNone(updates.current_version(self.home))

    def test_slow_session_never_overwrites_a_newer_installation(self):
        updates.set_current(self.home, "9.1.0")
        with self.assertRaises(updates.UpdateError):
            updates.activate(self.home, "9.0.0")
        self.assertEqual(updates.current_version(self.home), "9.1.0")


def wheel(version: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in (REPO / "cleararch").rglob("*.py"):
            if "__pycache__" not in p.parts:
                text = p.read_text(encoding="utf-8")
                if p.name == "version.py" and p.parent.name == "domain":
                    text = text.replace(cleararch.__version__, version)
                z.writestr(p.relative_to(REPO).as_posix(), text)
        z.writestr(f"cleararch-{version}.dist-info/METADATA", "Name: cleararch\n")
    return buf.getvalue()


def npm_tgz(version: str) -> bytes:
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in [("package/package.json", json.dumps({"name": "cleararch", "version": version}).encode()),
                           ("package/VERSION", (version + "\n").encode())]:
            info = tarfile.TarInfo(name); info.size = len(data); tar.addfile(info, io.BytesIO(data))
        for p in (REPO / "cleararch").rglob("*.py"):
            if "__pycache__" not in p.parts:
                data = p.read_bytes()
                if p.name == "version.py" and p.parent.name == "domain":
                    data = data.replace(cleararch.__version__.encode(), version.encode())
                info = tarfile.TarInfo("package/" + p.relative_to(REPO).as_posix()); info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def registries(pypi: str | None = None, npm: str | None = None, github: str | None = None, bad: set = frozenset()):
    import base64
    w = wheel(pypi) if pypi else b""
    n = npm_tgz(npm) if npm else b""
    g = bundle(github) if github else b""
    calls = []

    def get(url, allowed, limit):
        calls.append(url)
        if url == "https://pypi.org/pypi/cleararch/json":
            if not pypi:
                raise HTTPError(url, 404, "Not Found", {}, None)
            sha = "0" * 64 if "pypi" in bad else hashlib.sha256(w).hexdigest()
            return json.dumps({"info": {"version": pypi}, "urls": [{
                "packagetype": "bdist_wheel", "filename": f"cleararch-{pypi}-py3-none-any.whl",
                "url": "https://files.pythonhosted.org/x.whl", "digests": {"sha256": sha}}]}).encode()
        if url == "https://files.pythonhosted.org/x.whl":
            return w
        if url == "https://registry.npmjs.org/cleararch/latest":
            if not npm:
                raise HTTPError(url, 404, "Not Found", {}, None)
            integ = "sha512-" + ("A" * 86 + "==" if "npm" in bad else base64.b64encode(hashlib.sha512(n).digest()).decode())
            return json.dumps({"version": npm, "dist": {"tarball": "https://registry.npmjs.org/cleararch/-/x.tgz",
                                                       "integrity": integ}}).encode()
        if url == "https://registry.npmjs.org/cleararch/-/x.tgz":
            return n
        if not github:
            raise HTTPError(url, 404, "Not Found", {}, None)
        return fake_github("v" + github, g)(url, allowed, limit)
    get.calls = calls
    return get


class SourceOrderTest(HomeCase):
    def test_pypi_first(self):
        get = registries(pypi="9.0.0", npm="9.0.0", github="9.0.0")
        r = updates.check(self.home, force=True, apply=True, get=get)
        self.assertEqual((r["status"], r["source"], r["installed"]), ("updated", "pypi", "9.0.0"))
        self.assertTrue((self.home / "versions/9.0.0/cleararch/core/service.py").is_file())
        self.assertNotIn("https://registry.npmjs.org/cleararch/-/x.tgz", get.calls)

    def test_falls_back_to_npm_then_github_on_bad_digest(self):
        r = updates.check(self.home, force=True, apply=True, get=registries(pypi="9.0.0", npm="9.0.0", bad={"pypi"}))
        self.assertEqual((r["status"], r["source"]), ("updated", "npm"))
        r = updates.check(Path(self._tmp.name) / "h2", force=True, apply=True,
                          get=registries(pypi="9.0.0", npm="9.0.0", github="9.0.0", bad={"pypi", "npm"}))
        self.assertEqual((r["status"], r["source"]), ("updated", "github"))

    def test_newest_source_wins(self):
        r = updates.check(self.home, force=True, apply=True, get=registries(pypi="9.0.0", github="9.1.0"))
        self.assertEqual((r["source"], r["installed"]), ("github", "9.1.0"))

    def test_npm_tarball_with_link_is_rejected(self):
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            info = tarfile.TarInfo("package/cleararch/evil"); info.type = tarfile.SYMTYPE; info.linkname = "/etc/passwd"
            tar.addfile(info)
        with self.assertRaises(updates.UpdateError):
            updates._package_files(buf.getvalue(), "npm")


class BehaviourTest(HomeCase):
    def test_failed_source_is_reported_even_when_up_to_date(self):
        def get(url, allowed, limit):
            if "api.github.com" in url:
                raise OSError("rate limited")
            return registries(pypi=cleararch.__version__)(url, allowed, limit)
        r = updates.check(self.home, force=True, get=get)
        self.assertEqual(r["status"], "up_to_date")
        self.assertTrue(any(e.startswith("github:") for e in r["errors"]), r)

    def test_old_versions_are_pruned(self):
        for v in ("9.0.0", "9.1.0", "9.2.0"):
            updates.check(self.home, force=True, apply=True, get=registries(pypi=v))
        self.assertEqual(sorted(p.name for p in (self.home / "versions").iterdir()), ["9.1.0", "9.2.0"])

    def test_install_reuses_python_with_mcp(self):
        with mock.patch.object(install, "_has_mcp", return_value=True):
            self.assertEqual(install.prepare_python(self.home, None), sys.executable)
        self.assertFalse((self.home / "venv").exists())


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


class InstallTest(HomeCase):
    def test_install_registers_detected_clients_and_launcher_runs(self):
        (self.user / ".codex").mkdir()
        (self.user / ".cursor").mkdir()
        with mock.patch.object(install, "prepare_python", return_value=sys.executable):
            lines = install.install(self.home)
        self.assertTrue((self.home / "plugins").is_dir())
        self.assertTrue(any(l.startswith("Codex: added") for l in lines), lines)
        self.assertTrue(any(l.startswith("Cursor: added") for l in lines), lines)
        self.assertFalse((self.user / ".claude.json").exists())  # not detected, not touched
        self.assertEqual(updates.current_version(self.home), cleararch.__version__)
        launcher = self.home / install.LAUNCHER
        self.assertIn(json.dumps(str(launcher), ensure_ascii=False),
                      (self.user / ".codex" / "config.toml").read_text(encoding="utf-8"))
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

    def test_active_update_only_refreshes_registered_stock_guidance(self):
        old = self.home / "versions/0.9.1/cleararch/templates/global-guidance.md"
        old.parent.mkdir(parents=True)
        old.write_text(clients.BEGIN + "\nold\n" + clients.END)
        updates.set_current(self.home, cleararch.__version__)
        client = clients.by_key("codex")
        clients.register(client, sys.executable, [str(self.home / install.LAUNCHER), "mcp"])
        path = client.guidance()
        path.write_text("before\n" + old.read_text() + "\nafter")
        self.assertEqual(updates.sync_guidance(), [])  # source checkout
        with mock.patch.object(updates, "installed_root", return_value=self.home):
            self.assertTrue(updates.sync_guidance())
            self.assertIn("arch_check.user_report", path.read_text())
            self.assertTrue(path.read_text().startswith("before\n"))
            self.assertTrue(path.read_text().endswith("\nafter"))
            for override in ("opted out", old.read_text().replace("old", "custom")):
                path.write_text(override)
                self.assertEqual(updates.sync_guidance(), [])
                self.assertEqual(path.read_text(), override)
            path.write_text(old.read_text())
            client.config().unlink()
            self.assertEqual(updates.sync_guidance(), [])
            self.assertEqual(path.read_text(), old.read_text())

    def test_guidance_written_once_and_removed(self):
        (self.user / ".codex").mkdir()
        (self.user / ".codex" / "AGENTS.md").write_text("# Mine\n\nKeep.\n")
        with mock.patch.object(install, "prepare_python", return_value=sys.executable):
            install.install(self.home)
            install.install(self.home)
        text = (self.user / ".codex" / "AGENTS.md").read_text()
        self.assertEqual(text.count(clients.BEGIN), 1)
        self.assertIn("Keep.", text)
        self.assertIn("arch_context", text)
        self.assertIn("recheck", text)
        self.assertIn("ask the user", text)
        self.assertIn("without waiting", text)
        self.assertIn("arch_check.user_report", text)
        self.assertIn("Never delete or revert", text)
        self.assertIn("By default, track `arch.yml` and `.cleararch/` in Git", text)
        self.assertIn(".cleararch/arch.lock", text)
        (self.user / ".kiro").mkdir()
        with mock.patch.object(install, "prepare_python", return_value=sys.executable):
            install.install(self.home)
        self.assertTrue((self.user / ".kiro/steering/cleararch.md").is_file())
        install.uninstall(self.home)
        self.assertEqual((self.user / ".codex" / "AGENTS.md").read_text(), "# Mine\n\nKeep.\n")
        self.assertFalse((self.user / ".kiro/steering/cleararch.md").exists())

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


if __name__ == "__main__":
    unittest.main()
