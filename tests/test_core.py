"""End-to-end and unit tests for the core, using the toy fixture plugin. Standard library only."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

from cleararch.core import baseline, service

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

    def test_no_changes_is_fast_noop(self):
        result = service.check(self.root, scope="changed")
        self.assertEqual((result["files_checked"], result["blocking"]), (0, []))

    def test_staged_scope(self):
        write(self.root, "src/core/entities/order.toy", "use src/main/main.toy\n")
        self.assertEqual(service.check(self.root, scope="staged")["blocking"], [])
        git(self.root, "add", "-A")
        self.assertEqual(self.rules_of(service.check(self.root, scope="staged")),
                         [("DEP-01", "src/core/entities/order.toy")])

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

    def test_path_safety(self):
        with self.assertRaises(service.ServiceError):
            service.check("relative/path")
        with self.assertRaises(service.ServiceError):
            service.context(self.root, ["../outside.toy"])
        with self.assertRaises(service.ServiceError):
            service.check(self.root, scope="changed", base="--output=/tmp/x")


if __name__ == "__main__":
    unittest.main()
