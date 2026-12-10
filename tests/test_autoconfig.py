"""arch.yml is created, refreshed and confirmed without any human command."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from cleararch.core import autoconfig, config, service
from tests.test_core import git


class InferTest(unittest.TestCase):
    def test_layers_from_names_and_skipped_roots(self):
        comps, ignore = autoconfig.infer([
            "include/app/Contracts/a.h", "include/app/Service/b.h", "include/app/Misc/c.h",
            "src/Platform/p.cpp", "src/MetaGameView/v.cpp", "src/Feature/f.cpp",
            "platform/mac/m.mm", "tests/t.cpp", "third_party/x/y.c"])
        got = {c["path"]: c["layer"] for c in comps}
        self.assertEqual(got["include/app/Contracts"], "entities")
        self.assertEqual(got["include/app/Service"], "usecases")
        self.assertEqual(got["include/app/Misc"], "unclassified")
        self.assertEqual(got["src/Platform"], "frameworks")
        self.assertEqual(got["src/MetaGameView"], "frameworks")
        self.assertEqual(got["platform"], "frameworks")
        self.assertEqual(ignore, ["tests/**", "third_party/**"])

    def test_dump_round_trips(self):
        data = autoconfig.generate(["src/domain/a.py", "src/web/b.py"])
        cfg = config.parse(config.loads(autoconfig.dump(data)), Path("/x"))
        self.assertTrue(cfg.auto)
        self.assertFalse(cfg.confirmed)


class AutoProjectTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self._env = os.environ.pop("CLEARARCH_PLUGIN_PATH", None)
        for rel, text in {"src/domain/order.py": "from web import page\n", "src/domain/__init__.py": "",
                          "src/web/page.py": "x = 1\n", "src/web/__init__.py": ""}.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text)
        git(self.root, "init", "-q")

    def tearDown(self):
        if self._env is not None:
            os.environ["CLEARARCH_PLUGIN_PATH"] = self._env
        self._tmp.cleanup()

    def test_first_call_creates_config_and_baseline(self):
        r = service.check(self.root / "src", scope="full")  # any directory inside the project
        self.assertTrue((self.root / "arch.yml").is_file())
        self.assertTrue((self.root / ".cleararch" / "baseline.json").is_file())
        self.assertTrue(any("created arch.yml" in n for n in r["notes"]))
        self.assertEqual(r["blocking"], [])  # existing problem is in the baseline
        self.assertEqual(r["baseline_hits"], 1)

    def test_new_violation_warns_until_confirmed_then_blocks(self):
        service.check(self.root, scope="full")
        (self.root / "src/domain/more.py").write_text("from web import page\n")
        r = service.check(self.root, scope="full")
        self.assertEqual([w["rule"] for w in r["warnings"] if w["rule"] == "DEP-01"], ["DEP-01"])
        self.assertEqual(r["blocking"], [])
        service.layout(self.root, confirm=True)  # re-baselines: more.py is now known
        (self.root / "src/domain/third.py").write_text("from web import page\n")
        r = service.check(self.root, scope="full")
        self.assertEqual([(v["rule"], v["file"]) for v in r["blocking"]], [("DEP-01", "src/domain/third.py")])

    def test_refresh_adds_and_removes_components(self):
        service.context(self.root)
        (self.root / "src/infra").mkdir()
        (self.root / "src/infra/db.py").write_text("x = 1\n")
        r = service.context(self.root)
        self.assertTrue(any("added component" in n and "src/infra" in n for n in r["notes"]))
        self.assertIn("src-infra", {c["name"] for c in r["components"]})
        (self.root / "src/infra/db.py").unlink()
        r = service.context(self.root)
        self.assertTrue(any("removed component" in n for n in r["notes"]))

    def test_layout_changes_survive_refresh(self):
        service.context(self.root)
        service.layout(self.root, [{"component": "src-web", "layer": "adapters"}])
        (self.root / "src/extra").mkdir()
        (self.root / "src/extra/x.py").write_text("x = 1\n")
        service.context(self.root)
        cfg = config.load(self.root)
        self.assertEqual(cfg.by_name("src-web").layer, "adapters")
        with self.assertRaises(service.ServiceError):
            service.layout(self.root, [{"component": "nope", "layer": "entities"}])

    def test_hand_written_config_is_not_touched(self):
        text = ("version: 1\nlayers: [core, web]\ncomponents:\n  - { name: core, layer: core, path: src/domain }\n"
                "  - { name: web, layer: web, path: src/web }\n")
        (self.root / "arch.yml").write_text(text)
        (self.root / "src/new").mkdir()
        (self.root / "src/new/n.py").write_text("x = 1\n")
        service.check(self.root, scope="full")
        self.assertEqual((self.root / "arch.yml").read_text(), text)
        with self.assertRaises(service.ServiceError):
            service.layout(self.root, confirm=True)

    def test_not_a_project_root(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.py").write_text("x = 1\n")
            with self.assertRaisesRegex(service.ServiceError, "not a project root"):
                service.check(d)


if __name__ == "__main__":
    unittest.main()
