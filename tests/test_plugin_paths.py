"""Custom plugins are tools belonging to a user or an explicitly trusted checkout."""
import asyncio
import io
import os
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from cleararch.adapters import cli
from cleararch.core import service
from cleararch.infra import plugins
from cleararch.integrations import updates
from tests.test_core import ARCH_YML, FIXTURE_PLUGINS, git, write
from tests.test_install import HomeCase, bundle


try:
    from mcp import Client
    from cleararch.integrations import mcp_server
except ImportError:
    Client = None


class PluginPathsTest(HomeCase):
    def setUp(self):
        super().setUp()
        os.environ.pop("CLEARARCH_PLUGIN_PATH", None)
        self.root = (self.user / "shop").resolve()
        self.root.mkdir()
        self.personal = self.home / "plugins"
        self.local = self.root / ".cleararch" / "plugins"
        self.src = "src/core/entities/order.toy"
        git(self.root, "init", "-q")
        write(self.root, "arch.yml", ARCH_YML)
        write(self.root, self.src, "use src/web/view.toy\n")
        write(self.root, "src/web/view.toy", "")

    def command(self, action="list"):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(cli.main(["plugins", action, "--root", str(self.root)]), 0)
        return output.getvalue()

    def test_precedence_revoke_and_project_isolation(self):
        shutil.copytree(FIXTURE_PLUGINS, self.local)
        shutil.copytree(FIXTURE_PLUGINS, self.personal)
        def owner(root):
            return plugins.discover(root=root)["toy"].directory.resolve()
        self.assertEqual(owner(self.root), (self.personal / "toy").resolve())
        self.assertIn("plugins trust", self.command())
        self.command("trust")
        self.assertEqual(owner(self.root), self.local / "toy")
        self.assertIn(str(self.local / "toy"), self.command())
        other = self.user / "other"
        shutil.copytree(self.local, other / ".cleararch/plugins")
        self.assertEqual(owner(other), (self.personal / "toy").resolve())
        with patch.dict(os.environ, {"CLEARARCH_PLUGIN_PATH": str(FIXTURE_PLUGINS)}):
            self.assertEqual(owner(self.root), (FIXTURE_PLUGINS / "toy").resolve())
        self.command("untrust")
        self.assertEqual(owner(self.root), (self.personal / "toy").resolve())

    def test_untrusted_manifest_is_not_parsed_or_executed(self):
        write(self.local, "python/plugin.yml", "not a plugin")
        write(self.root, "arch.yml", ARCH_YML.replace("[toy]", "[python]"))
        write(self.root, "src/web/view.py", "import sys\n")
        report = service.check(self.root, scope="full")
        self.assertIn("plugins trust", " ".join(report["notes"]))
        self.assertIn("plugins trust", " ".join(report["standard"]["analysis_notes"]))
        self.assertEqual(sum("plugins trust" in n for n in report["notes"]), 1)
        write(self.root, "arch.yml", ARCH_YML)
        with self.assertRaisesRegex(service.ServiceError, "plugins trust"):
            service.check(self.root, scope="full")

    def test_bad_manifest_does_not_grant_project_trust(self):
        write(self.local, "broken/plugin.yml", "name: broken\napi: 1\nfiles: ['*.toy']\nextract: ''\n")
        error = io.StringIO()
        with redirect_stderr(error):
            self.assertEqual(cli.main(["plugins", "trust", "--root", str(self.root)]), 2)
        self.assertIn("empty extract command", error.getvalue())
        self.assertIn("not trusted", self.command())

    def test_trusted_plugin_runs_for_worktree_and_staged_sources(self):
        shutil.copytree(FIXTURE_PLUGINS, self.local)
        self.command("trust")
        self.assertEqual(service.source_files(self.root), [self.src, "src/web/view.toy"])
        git(self.root, "add", "arch.yml", "src")
        for scope in ("full", "files", "staged"):
            with self.subTest(scope=scope):
                r = service.check(self.root, scope=scope, files=[self.src])
                self.assertIn("DEP-01", [v["rule"] for v in r["blocking"]])
        write(self.root, self.src, "")
        self.assertEqual(service.check(self.root, scope="full")["blocking"], [])
        self.assertTrue(service.check(self.root, scope="staged")["blocking"])

    def test_user_plugin_and_project_trust_survive_updates(self):
        shutil.copytree(FIXTURE_PLUGINS, self.personal)
        shutil.copytree(FIXTURE_PLUGINS, self.local)
        self.command("trust")
        for version in ("1.0.0", "1.0.1", "1.0.2"):
            updates.install_bundle(self.home, bundle(version))
        self.assertFalse((self.home / "versions/1.0.0").exists())
        self.assertIn(str(self.local / "toy"), self.command())
        self.command("untrust")
        self.assertTrue(service.check(self.root, scope="full")["blocking"])
        self.assertIn("toy", plugins.discover())

    def test_project_can_override_bundled_plugin_without_affecting_another_checkout(self):
        shutil.copytree(FIXTURE_PLUGINS, self.local)
        manifest = self.local / "toy/plugin.yml"
        manifest.write_text(manifest.read_text().replace("name: toy", "name: python"))
        builtin = plugins.discover()["python"]
        self.assertEqual(plugins.discover(root=self.root)["python"], builtin)
        self.command("trust")
        self.assertEqual(plugins.discover(root=self.root)["python"].directory, self.local / "toy")
        self.command("untrust")
        self.assertEqual(plugins.discover(root=self.root)["python"], builtin)

    def test_project_local_home_is_not_implicit_trust(self):
        shutil.copytree(FIXTURE_PLUGINS, self.local)
        with patch.dict(os.environ, {"CLEARARCH_HOME": str(self.root / ".cleararch")}):
            self.assertNotIn("toy", plugins.discover(root=self.root))

    def test_autoconfiguration_ignores_plugin_implementation_and_uses_custom_sources(self):
        (self.root / "arch.yml").unlink()
        shutil.copytree(FIXTURE_PLUGINS, self.local)
        with self.assertRaisesRegex(service.ServiceError, "plugins trust"):
            service.context(self.root)
        self.command("trust")
        paths = [c["path"] for c in service.context(self.root)["components"]]
        self.assertTrue(paths)
        self.assertFalse(any(p.startswith(".cleararch") for p in paths))

    @unittest.skipIf(Client is None, "MCP SDK not installed")
    def test_mcp_live_trust_and_revocation_affect_preflight_and_checks(self):
        shutil.copytree(FIXTURE_PLUGINS, self.local)
        write(self.root, "arch.yml", ARCH_YML.replace("languages: [toy]", ""))
        write(self.local, "toy/resolve.py", """
            import json, sys
            req = json.load(sys.stdin)
            print(json.dumps({"results": [{"spec": s, "file": "src/web/view.toy"} for s in req["specs"]]}))
        """)
        with (self.local / "toy/plugin.yml").open("a") as f:
            f.write("\nresolve: ./resolve.py\n")

        async def exercise():
            async with Client(mcp_server.build()) as client:
                async def call(tool, **kwargs):
                    result = await client.call_tool(tool, {"project_root": str(self.root), **kwargs})
                    self.assertFalse(result.is_error, result.content)
                    return result.structured_content
                untrusted = await call("arch_check", scope="full")
                self.assertIn("plugins trust", " ".join(untrusted["notes"]))
                self.assertIn("report", untrusted["guidance"])
                self.command("trust")
                pre = await call("arch_can_depend", source=self.src, targets=["widget"])
                self.assertEqual(pre["results"][0]["rule"], "DEP-01")
                checked = await call("arch_check", scope="full")
                self.assertIn("DEP-01", [b["rule"] for b in checked["blocking"]])
                self.command("untrust")
                after = await call("arch_check", scope="full")
                self.assertIn("plugins trust", " ".join(after["notes"]))
                self.assertFalse(after["blocking"])

        asyncio.run(exercise())
