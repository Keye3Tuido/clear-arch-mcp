"""End-to-end and unit tests for the core, using the toy fixture plugin. Standard library only."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from cleararch.core import baseline, service
from cleararch.domain.model import Violation

FIXTURE_PLUGINS = Path(__file__).parent / "fixtures" / "plugins"

ARCH_YML = """\
version: 1
languages: [toy]
layers: [entities, usecases, adapters, main]
components:
  - { name: order-entities, layer: entities, path: src/core/entities }
  - { name: order-usecases, layer: usecases, path: src/core/usecases, public: src/core/usecases/api }
  - { name: web, layer: adapters, path: src/web }
  - { name: app, layer: main, path: src/main }
forbidden:
  entities: ["sql*"]
  usecases: ["sql*"]
"""


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text))


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"})


@contextmanager
def environment(**settings):
    """Restore only keys we touch. Clearing os.environ loses empty Git values on Windows."""
    def apply(values):
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    old = {key: os.environ.get(key) for key in settings}
    try:
        apply(settings)
        yield
    finally:
        apply(old)


def make_symlink(path: Path, target: str | Path, *, directory: bool = False) -> None:
    try:
        path.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
            raise unittest.SkipTest("Windows did not grant permission to create symlinks") from exc
        raise


class ProjectCase(unittest.TestCase):
    """A clean sample project committed to a throwaway git repository."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self._env = os.environ.get("CLEARARCH_PLUGIN_PATH")
        os.environ["CLEARARCH_PLUGIN_PATH"] = str(FIXTURE_PLUGINS)
        write(self.root, "arch.yml", ARCH_YML)
        write(self.root, "src/core/entities/order.toy", "class Order\n")
        write(self.root, "src/core/usecases/api/port.toy", "abstract OrderRepo\nuse src/core/entities/order.toy\n")
        write(self.root, "src/core/usecases/place.toy", "class PlaceOrder\nuse src/core/usecases/api/port.toy\n")
        write(self.root, "src/web/controller.toy", "class Controller\nuse src/core/usecases/api/port.toy\nlib sqlite3\n")
        write(self.root, "src/main/main.toy", "class Main\nuse src/web/controller.toy\n")
        git(self.root, "init", "-q")
        # Staged content and working-tree fixtures must have the same bytes.
        git(self.root, "config", "--local", "core.autocrlf", "false")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "init")

    def tearDown(self):
        if self._env is None:
            os.environ.pop("CLEARARCH_PLUGIN_PATH", None)
        else:
            os.environ["CLEARARCH_PLUGIN_PATH"] = self._env
        self._tmp.cleanup()

    def rules_of(self, result, key="blocking"):
        return sorted((v["rule"], v["file"]) for v in result[key])


class ServiceTest(ProjectCase):
    def test_strict_plugin_findings_are_independent_of_scoped_settings(self):
        path = "src/core/entities/order.toy"

        def checks(plugin, root, files, settings):
            if path in files and "requests" in settings["forbidden"]["entities"]:
                return [Violation("PLUGIN", path, 1, "requests", "strict plugin finding", severity="warning")]
            return []

        with patch.object(service.ports.plugins(), "checks", side_effect=checks):
            for scope in ("changed", "full", "files"):
                result = service.check(self.root, scope=scope, files=[path], refresh_adr=False)
                self.assertFalse(result["blocking"])
                self.assertNotIn("PLUGIN", [v["rule"] for v in result["warnings"]])
                self.assertIn("PLUGIN", [v["rule"] for v in result["standard"]["findings"]], scope)

    def test_clean_project_passes(self):
        result = service.check(self.root, scope="full", include=["deps", "cycles", "metrics"])
        self.assertEqual(result["blocking"], [])
        self.assertIn("summary", result["metrics"])

    def test_changed_scope_reports_only_new_problems(self):
        write(self.root, "src/core/entities/order.toy", "class Order\nuse src/web/controller.toy\nlib sqlite3\n")
        write(self.root, "src/core/usecases/place.toy", "class PlaceOrder\nuse src/core/usecases/api/port.toy\n")
        write(self.root, "src/web/extra.toy", "use src/core/usecases/place.toy\n")
        write(self.root, "src/stray/x.toy", "class X\n")
        write(self.root, "src/core/entities/plat.toy", "ifdef BOARD\n")
        result = service.check(self.root, scope="changed")
        self.assertEqual(self.rules_of(result), [
            ("DEP-01", "src/core/entities/order.toy"), ("DEP-05", "src/core/entities/order.toy"),
            ("DEP-08", "src/web/extra.toy"), ("EMB-03", "src/core/entities/plat.toy"),
            ("STR-04", "src/stray/x.toy")])
        self.assertTrue(result["self_review"])

    def test_public_boundary_violation_preserves_both_rule_ids(self):
        write(self.root, "src/web/extra.toy", "use src/core/usecases/place.toy\n")
        a = service.check(self.root)["standard"]["assessment"]
        ids = [r["id"] for r in a["rules"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue({"STR-02", "DEP-08"} <= set(a["overview"]["failed"]))

    def test_expired_exception_is_visible_even_with_clean_tree(self):
        write(self.root, "arch.yml", ARCH_YML + "exceptions:\n  - {rule: DEP-01, path: src/core/entities, "
              "reason: old, owner: test, expires: 2001-01-01}\n")
        git(self.root, "add", "arch.yml")
        git(self.root, "commit", "-qm", "expired")
        r = service.check(self.root, refresh_adr=False)
        self.assertEqual(r["blocking"], [])
        self.assertIn("EXC-01", [v["rule"] for v in r["standard"]["findings"]])

    def test_no_changes_is_fast_noop(self):
        result = service.check(self.root, scope="changed")
        self.assertEqual((result["files_checked"], result["blocking"]), (0, []))

    def test_staged_scope(self):
        write(self.root, "src/core/entities/order.toy", "use src/main/main.toy\n")
        self.assertEqual(service.check(self.root, scope="staged")["blocking"], [])
        git(self.root, "add", "-A")
        self.assertEqual(self.rules_of(service.check(self.root, scope="staged")),
                         [("DEP-01", "src/core/entities/order.toy")])

    def test_staged_project_check_without_selected_files_uses_index(self):
        path = "src/core/entities/order.toy"

        def check(expected):
            result = service.check(self.root, scope="staged")
            self.assertEqual((result["files_checked"], result["blocking"]), (0, []))
            standard = result["standard"]
            self.assertEqual([v["file"] for v in standard["findings"] if v["rule"] == "DEP-01"], expected)
            self.assertIsNone(standard["assessment"]["adr"])
            self.assertFalse((self.root / "docs/adr/architecture-assessment.md").exists())

        write(self.root, path, "use src/web/controller.toy\n")
        with self.subTest("unstaged violation"):
            check([])
        git(self.root, "add", path)
        git(self.root, "commit", "-qm", "existing violation")
        write(self.root, path, "class Order\n")
        with self.subTest("unstaged fix"):
            check([path])
        git(self.root, "rm", "-q", "src/main/main.toy")
        with self.subTest("deletion only"):
            check([path])

    def test_baseline_hides_known_and_survives_line_shift(self):
        write(self.root, "src/core/entities/order.toy", "use src/web/controller.toy\n")
        service.write_baseline(self.root)
        write(self.root, "src/core/entities/order.toy", "class Order\n\nuse src/web/controller.toy\n")
        result = service.check(self.root, scope="changed")
        self.assertEqual((result["blocking"], result["baseline_hits"]), ([], 1))
        data = json.loads((self.root / baseline.BASELINE_PATH).read_text())
        self.assertEqual(data["entries"], ["DEP-01|src/core/entities/order.toy|src/web/controller.toy"])

    def test_severity_override(self):
        write(self.root, "arch.yml", ARCH_YML + "rules: {DEP-05: warning}\n")
        write(self.root, "src/core/entities/order.toy", "lib sqlite3\n")
        result = service.check(self.root, scope="changed")
        self.assertEqual((result["blocking"], self.rules_of(result, "warnings")),
                         ([], [("DEP-05", "src/core/entities/order.toy")]))

    def test_context_and_can_depend(self):
        ctx = service.context(self.root, ["src/core/usecases/place.toy", "src/nowhere/x.toy"])["paths"]
        self.assertEqual(ctx[0]["may_depend_on_layers"], ["entities", "usecases"])
        self.assertTrue(ctx[1]["unregistered"])
        res = service.can_depend(self.root, "src/core/usecases/place.toy",
                                 ["src/web/controller.toy", "sqlite3", "src/core/entities/order.toy", "json"])
        self.assertEqual([(r["allowed"], r.get("rule")) for r in res["results"]],
                         [(False, "DEP-01"), (False, "DEP-05"), (True, None), (True, None)])

    def test_metrics_history(self):
        saved = service.metrics(self.root, save_as="v1")
        self.assertTrue(Path(saved["saved"]).is_file())
        write(self.root, "src/core/entities/extra.toy", "class A\nclass B\nclass C\nuse src/core/entities/order.toy\n")
        self.assertIn("changes", service.metrics(self.root, compare_to="v1"))
        with self.assertRaises(service.ServiceError):
            service.metrics(self.root, save_as="../escape")

    def test_filtered_metrics_save_a_complete_compatible_snapshot(self):
        view = service.metrics(self.root, components=["web"], save_as="v1")
        self.assertEqual(set(view["components"]), {"web"})
        saved = json.loads(Path(view["saved"]).read_text())
        table = service.check(self.root, scope="full", include=["metrics"])["metrics"]["components"]
        self.assertEqual(saved, {"format": 1, "version": "v1", "components": table})
        self.assertEqual(service.metrics(self.root, compare_to="v1")["changes"], [])

    def test_path_safety(self):
        with self.assertRaises(service.ServiceError):
            service.check("relative/path")
        with self.assertRaises(service.ServiceError):
            service.context(self.root, ["../outside.toy"])
        with self.assertRaises(service.ServiceError):
            service.check(self.root, scope="changed", base="--output=/tmp/x")


if __name__ == "__main__":
    unittest.main()
