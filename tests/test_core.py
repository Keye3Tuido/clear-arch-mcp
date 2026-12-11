"""End-to-end and unit tests for the core, using the toy fixture plugin. Standard library only."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

from cleararch.core import baseline, configstore, service
from cleararch.domain import config, metrics, rules
from cleararch.domain.model import Dep, Graph, Symbol
from cleararch.domain.yamlsubset import YamlError, loads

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


class YamlSubsetTest(unittest.TestCase):
    def test_nested_structures(self):
        data = loads("a:\n  - x\n  - y: 1\n    z: [1, 'b,c', {k: v}]\nb: \"q # kept\"  # dropped\nc: true\nd:\n")
        self.assertEqual(data, {"a": ["x", {"y": 1, "z": [1, "b,c", {"k": "v"}]}], "b": "q # kept",
                                "c": True, "d": None})

    def test_escaped_quote_before_hash(self):
        self.assertEqual(loads('a: "x \\" y # z"  # c\n'), {"a": 'x " y # z'})

    def test_rejects_unsupported(self):
        for bad in ["a: |\n  x", "a:\n\tb: 1", "a: [1,\n 2]", "a: 1\na: 2", "&x a: 1", "a:\n  b: 1\n c: 2"]:
            with self.subTest(bad=bad), self.assertRaises(YamlError):
                loads(bad)


class ConfigTest(unittest.TestCase):
    def parse(self, text):
        return config.parse(loads(text), Path("/x"))

    def test_valid(self):
        cfg = self.parse(ARCH_YML)
        self.assertEqual(cfg.component_of("src/core/usecases/api/port.toy").name, "order-usecases")
        self.assertIsNone(cfg.component_of("src/other/x.toy"))

    def test_errors(self):
        cases = {
            "version: 2\nlayers: [a]\n": "version",
            "version: 1\nlayers: [a]\ncomponents:\n  - {name: c, layer: b, path: x}\n": "layer",
            "version: 1\nlayers: [a]\ncomponents:\n  - {name: c, layer: a, path: ../x}\n": "inside",
            "version: 1\nlayers: [a]\nextra: 1\n": "unknown",
            "version: 1\nlayers: [a]\nrules: {DEP-01: maybe}\n": "blocking",
        }
        for text, msg in cases.items():
            with self.subTest(text=text), self.assertRaisesRegex(config.ConfigError, msg):
                self.parse(text)


class RulesTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config.parse(loads(ARCH_YML), Path("/x"))

    def test_cycle_detection(self):
        # web -> main is outward (DEP-01); the cycle it closes is not reported twice.
        g = Graph(files={"src/web/a.toy", "src/main/b.toy"},
                  deps=[Dep("src/web/a.toy", "src/main/b.toy", 1), Dep("src/main/b.toy", "src/web/a.toy", 2)])
        found = rules.evaluate(self.cfg, g, cycles=True, today=dt.date(2026, 1, 1))
        self.assertEqual(sorted(v.rule for v in found), ["DEP-01"])

    def test_same_layer_cycle_and_directory_cycle(self):
        text = ARCH_YML.replace("  - { name: app,", "  - { name: web2, layer: adapters, path: src/web2 }\n  - { name: app,")
        cfg = config.parse(loads(text), Path("/x"))
        g = Graph(files={"src/web/a.toy", "src/web2/b.toy", "src/main/x/p.toy", "src/main/y/q.toy"},
                  deps=[Dep("src/web/a.toy", "src/web2/b.toy", 1), Dep("src/web2/b.toy", "src/web/a.toy", 2),
                        Dep("src/main/x/p.toy", "src/main/y/q.toy", 3), Dep("src/main/y/q.toy", "src/main/x/p.toy", 4)])
        found = rules.evaluate(cfg, g, cycles=True, today=dt.date(2026, 1, 1))
        # One finding per cycle, anchored at its first edge, listing every edge.
        self.assertEqual(sorted((v.rule, v.file) for v in found),
                         [("DEP-02", "src/main/x/p.toy"), ("DEP-02", "src/web/a.toy")])
        web = next(v for v in found if v.file == "src/web/a.toy")
        self.assertIn("src/web2/b.toy:2 -> src/web/a.toy", web.message)
        # Incremental: reported when the touched file has an edge in the cycle, same anchor.
        inc = rules.evaluate(cfg, g, cycles=True, only_files=["src/web2/b.toy"], today=dt.date(2026, 1, 1))
        self.assertEqual([(v.rule, v.file) for v in inc], [("DEP-02", "src/web/a.toy")])
        none = rules.evaluate(cfg, g, cycles=True, only_files=["src/main/x/other.toy"], today=dt.date(2026, 1, 1))
        self.assertEqual(none, [])

    def test_exception_and_expiry(self):
        cfg = config.parse(loads(ARCH_YML + "exceptions:\n  - {rule: DEP-01, path: src/core/entities, "
                                 "reason: r, owner: o, expires: 2026-06-30}\n"), Path("/x"))
        g = Graph(files={"src/core/entities/a.toy", "src/web/b.toy"},
                  deps=[Dep("src/core/entities/a.toy", "src/web/b.toy", 3)])
        self.assertEqual(rules.evaluate(cfg, g, today=dt.date(2026, 6, 1)), [])
        late = rules.evaluate(cfg, g, today=dt.date(2026, 7, 1))
        self.assertEqual(sorted(v.rule for v in late), ["DEP-01", "EXC-01"])


class MetricsTest(unittest.TestCase):
    def test_formulas(self):
        cfg = config.parse(loads(ARCH_YML), Path("/x"))
        g = Graph(files={"src/core/entities/e.toy", "src/web/w1.toy", "src/web/w2.toy", "src/main/m.toy"},
                  deps=[Dep("src/web/w1.toy", "src/core/entities/e.toy"),
                        Dep("src/web/w2.toy", "src/core/entities/e.toy"),
                        Dep("src/main/m.toy", "src/web/w1.toy")],
                  symbols=[Symbol("src/core/entities/e.toy", "E", True),
                           Symbol("src/web/w1.toy", "W1"), Symbol("src/web/w2.toy", "W2")])
        m = metrics.compute(cfg, g)
        self.assertEqual((m["order-entities"].instability, m["order-entities"].abstractness,
                          m["order-entities"].distance), (0.0, 1.0, 0.0))
        # web: Fan-in 1 (m.toy), Fan-out 2 (w1, w2) -> I = 2/3; A = 0 -> D = 1/3
        self.assertEqual((m["web"].fan_in, m["web"].fan_out, m["web"].instability, m["web"].distance),
                         (1, 2, 0.667, 0.333))
        self.assertIsNone(m["order-usecases"].instability)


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
