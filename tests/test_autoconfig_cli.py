"""Automatic configuration at CLI, setup and plugin boundaries."""
import os

from cleararch.core import service
from tests.test_autoconfig import AutoProjectCase


class AutoProjectCliTest(AutoProjectCase):
    def test_cli_creates_config_without_root_argument(self):
        import io
        from contextlib import redirect_stdout
        from cleararch.adapters import cli
        cwd = os.getcwd()
        os.chdir(self.root / "src")
        try:
            with redirect_stdout(io.StringIO()):
                code = cli.main(["check", "--format", "agent"])
        finally:
            os.chdir(cwd)
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "arch.yml").is_file())

    def test_setup_in_fresh_project(self):
        from cleararch.integrations import setup
        lines = setup.run(self.root)
        self.assertTrue((self.root / "arch.yml").is_file())
        self.assertTrue(any("pre-commit" in l for l in lines), lines)

    def test_can_depend_survives_resolve_failure(self):
        from unittest import mock
        from cleararch.infra import plugins as plugin_host
        service.context(self.root)
        with mock.patch.object(plugin_host, "resolve", side_effect=plugin_host.PluginError("boom")):
            r = service.can_depend(self.root, "src/web/page.py", ["json"])
        self.assertTrue(r["results"][0]["allowed"])
        self.assertTrue(any("could not resolve" in n for n in r["notes"]))

    def test_cli_require_standard(self):
        import io
        from contextlib import redirect_stdout
        from cleararch.adapters import cli
        self._confirmed()  # one baselined problem: incremental passes, standard does not
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["check", "--root", str(self.root)]), 0)
            self.assertEqual(cli.main(["check", "--root", str(self.root), "--require-standard"]), 1)
