"""Configuration, rules and metrics without the service or a plugin process."""
from __future__ import annotations

import datetime as dt
import unittest
from pathlib import Path

from cleararch.core import config
from cleararch.core.graph import Dep, Graph, Symbol
from cleararch.core.yamlsubset import YamlError, loads
from cleararch.domain import metrics, rules
from tests.test_core import ARCH_YML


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
