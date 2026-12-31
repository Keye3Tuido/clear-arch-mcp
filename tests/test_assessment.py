"""Rule-by-rule assessment, review prompts, recorded decisions and the ADR."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import textwrap
import unittest
from unittest import mock
from pathlib import Path

from cleararch.core import compliance, history, service
from cleararch.domain import assessment
from tests.test_core import git


def mk(files: dict[str, str]) -> Path:
    root = Path(tempfile.mkdtemp()).resolve()
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text).lstrip("\n"))
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "c")
    return root


def rules_of(result: dict) -> dict:
    return {r["id"]: r for r in result["standard"]["assessment"]["rules"]}


class AssessmentTest(unittest.TestCase):
    def setUp(self):
        self._env = os.environ.pop("CLEARARCH_PLUGIN_PATH", None)

    def tearDown(self):
        if self._env is not None:
            os.environ["CLEARARCH_PLUGIN_PATH"] = self._env

    def test_every_rule_in_the_document_is_assessed(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "from domain import a\n"})
        r = service.check(root, scope="full")
        ids = {x["id"] for x in r["standard"]["assessment"]["rules"]}
        documented = {x["id"] for x in service._rule_rows(service.rules_document())}
        self.assertEqual(ids, documented)
        for x in r["standard"]["assessment"]["rules"]:
            self.assertIn(x["kind"], ("auto", "measure", "semantic"))
            self.assertIn(x["status"], ("pass", "fail", "warn", "info", "review", "n/a"))

    def test_structural_rules_are_decided(self):
        root = mk({
            "src/domain/__init__.py": "",
            "src/domain/order.py": "class Order:\n    pass\n",
            "src/domain/store.py": textwrap.dedent("""
                from typing import Protocol
                from web.page import Page
                registry = []
                class SqlOrderRepo(Protocol):
                    def save(self) -> None: ...
                def show(p: Page) -> None:
                    q = "SELECT id FROM orders"
            """),
            "src/web/__init__.py": "",
            "src/web/page.py": "class Page:\n    pass\n",
            "src/domain/testing/fakes.py": "class FakeRepo:\n    pass\n",
        })
        rules = rules_of(service.check(root, scope="full"))
        self.assertEqual(rules["DEP-07"]["status"], "fail")      # outer type in an inner signature
        self.assertEqual(rules["BND-03"]["status"], "fail")      # SQL text in an inner layer
        self.assertEqual(rules["CLS-03"]["status"], "fail")      # technology in an interface name
        self.assertEqual(rules["CLS-04"]["status"], "warn")      # module-level mutable list
        self.assertEqual(rules["TST-04"]["status"], "review")  # a name is not proof
        self.assertEqual(rules["DEP-03"]["status"], "fail")      # outward dependency not inverted

    def test_semantic_rules_ask_the_agent(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n"})
        (root / "src/domain/a.py").write_text("x = 2\n")
        r = service.check(root)
        a = r["standard"]["assessment"]
        review = {x["rule"]: x["ask"] for x in a["review"]}
        checklist = {x["rule"] for x in a["checklist"]}
        self.assertIn("CLS-01", review)  # an existing inner file was modified: evidence names it
        self.assertIn("CMP-06", checklist)  # no file evidence: answered in the summary, not recorded
        self.assertIn("CMP-01", review.keys() | checklist)
        text = __import__("cleararch.adapters.output", fromlist=["x"]).check(r, "agent")
        self.assertIn("review CLS-01", text)
        (root / "src/domain/new.py").write_text("x = 3\n")
        full = service.check(root, scope="full")["standard"]["assessment"]
        self.assertEqual(full["evidence_files"]["CLS-01"], ["src/domain/a.py"])
        self.assertIn("checklist", text)

    def test_change_coupling_from_history(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n"})
        for n in range(4):
            (root / "src/domain/a.py").write_text(f"x = {n}\n")
            (root / "src/web/b.py").write_text(f"y = {n}\n")
            git(root, "add", "-A")
            git(root, "commit", "-q", "-m", f"c{n}")
        r = rules_of(service.check(root, scope="full"))["CMP-02"]
        self.assertEqual(r["metrics"]["pairs_across_components"], 1)
        self.assertTrue(any("src/domain/a.py + src/web/b.py" in e for e in r["evidence"]))

    def test_build_links_are_checked(self):
        root = mk({
            "core/CMakeLists.txt": "add_library(core core.cpp)\ntarget_link_libraries(core PRIVATE ui)\n",
            "core/core.cpp": "int a;\n",
            "ui/CMakeLists.txt": "add_library(ui ui.cpp)\n",
            "ui/ui.cpp": "int b;\n",
        })
        text = ("version: 1\nlayers: [entities, frameworks]\ncomponents:\n"
                "  - { name: core, layer: entities, path: core }\n  - { name: ui, layer: frameworks, path: ui }\n")
        (root / "arch.yml").write_text(text)
        r = rules_of(service.check(root, scope="full"))["STR-03"]
        self.assertEqual(r["status"], "fail")
        self.assertIn("core/CMakeLists.txt:2", r["evidence"][0])

    def test_release_metrics_saved_at_tag_and_compared(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "from domain import a\n"})
        service.check(root, scope="full")
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "arch")
        git(root, "tag", "v1")
        service.check(root, scope="full")
        self.assertTrue((root / ".cleararch/metrics/v1.json").is_file())
        r = rules_of(service.check(root, scope="full"))["MET-07"]
        self.assertEqual(r["metrics"]["saved"], ["v1"])

    def test_adr_written_and_decisions_recorded(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n"})
        service.check(root, scope="full")
        adr = root / "docs/adr/architecture-assessment.md"
        self.assertTrue(adr.is_file())
        first = adr.read_text()
        self.assertIn("| CMP-01 | semantic | review |", first)
        self.assertIn("| CLS-01 | semantic | pass |", first)
        service.check(root, scope="full")
        self.assertEqual(adr.read_text(), first)  # deterministic: no churn between checks
        adr.write_text("older report")
        check = service.check(root, scope="full", refresh_adr=False)
        self.assertTrue(check["standard"]["assessment"]["adr_stale"])
        self.assertEqual(adr.read_text(), "older report")
        service.check(root, scope="full")
        self.assertEqual(adr.read_text(), first)
        service.record_decision(root, "CMP-01", "a.py serves one actor (ordering)", "single use case")
        service.check(root, scope="full")
        self.assertIn("**CMP-01**", adr.read_text())
        self.assertIn("serves one actor", adr.read_text())
        with self.assertRaises(service.ServiceError):
            service.record_decision(root, "XYZ-99", "x")
        with self.assertRaises(service.ServiceError):
            service.record_decision(root, "CMP-01", "  ")

    def test_journal_rotation_preserves_legacy_decisions_and_coverage(self):
        root = mk({"src/domain/a.py": "x = 1", "src/web/b.py": "y = 2"})
        service.check(root)
        source = root / "src/domain/a.py"
        source.write_text("x = 2")
        service.record_decision(root, "CLS-01", "first review")
        log = root / ".cleararch/decisions.jsonl"
        old = json.loads(log.read_text())
        legacy = [{"rule": "CMP-01", "decision": f"old {n}" + "x" * 512} for n in range(200)]
        with log.open("a") as f:
            for d in legacy:
                f.write(json.dumps(d) + "\n")
        large = {"rule": "CMP-01", "decision": "最新" * 30000}
        history.append(log, [large])
        history.append(log, [{"rule": "DEP-11", "decision": "new"}])
        entries = list(history.newest(log))
        self.assertEqual(entries[1:], [large, *reversed(legacy), old])
        self.assertTrue(all(p.stat().st_size <= history.PAGE_BYTES for p in log.parent.rglob("*.jsonl")))
        self.assertNotIn("CLS-01", service.check(root)["self_review"])
        adr = (root / "docs/adr/architecture-assessment.md").read_text()
        self.assertIn("最新", adr)
        self.assertNotIn("old 199", adr)
        self.assertLessEqual(len(adr.encode()), assessment.ADR_BYTES)
        source.write_text("x = 3")
        self.assertIn("CLS-01", service.check(root)["self_review"])

    def test_layout_rotation_and_interrupted_batch(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            log = root / ".cleararch/layout-log.jsonl"
            service._log_layout(root, ["old"])
            original = history.atomic_write

            def fail_head(path, data):
                if path == log:
                    raise OSError("interrupted")
                original(path, data)

            changes = ["界" * history.PAGE_BYTES]
            with mock.patch.object(history, "atomic_write", fail_head), self.assertRaises(OSError):
                service._log_layout(root, changes)
            self.assertEqual(compliance.logged_changes(root), {"old"})
            service._log_layout(root, changes)
            self.assertEqual(compliance.logged_changes(root), {"old", *changes})
            self.assertTrue(all(p.stat().st_size <= history.PAGE_BYTES for p in root.rglob("*.jsonl")))

    def test_bounded_adr_and_version_list(self):
        results = [{"id": f"MET-{n:02}", "kind": "measure", "status": "info",
                    "summary": "大" * 1000, "metrics": {"components": ["web"] * 1000}}
                   for n in range(100)]
        decisions = [{"rule": f"MET-{n:02}", "decision": "评估" * 1000} for n in range(100)]
        text = assessment.adr(results, "project", decisions)
        self.assertLessEqual(len(text.encode()), assessment.ADR_BYTES)
        self.assertEqual(text.split("## 4.")[1].count("- **MET-"), assessment.ADR_DECISIONS)
        versions = [f"v{i}" for i in range(500)]
        self.assertEqual(history.version_window(versions), {"saved": versions[-10:], "saved_total": 500})

    def test_review_uses_exact_paths_even_after_a_preview_limit(self):
        def view(n):
            return "def value(x):\n" + "".join(f"    if x == {i}: return {i}\n" for i in range(n))

        files = [f"src/views/view{i}.py" for i in range(11)] + [
            "src/views/订单 + tax.py", "src/views/price+tax.py", "src/views/item[1].py"]
        root = mk({**{path: view(12) for path in files}, "tax.py": "x = 1\n"})
        self.addCleanup(shutil.rmtree, root)

        def check(scope="full"):
            a = service.check(root, scope=scope, refresh_adr=False)["standard"]["assessment"]
            self.assertEqual(a["evidence_files"]["BND-01"], sorted(f for f in files if (root / f).exists()))
            return "BND-01" in a["settled"]

        self.assertFalse(check())
        recorded = service.record_decision(root, "BND-01", "verified all views")
        self.assertEqual(sorted(recorded["recorded"]["files"]), sorted(files))
        (root / files[0]).write_text(view(15))
        reviewed = service.record_decisions(root, [{"rule": "BND-01", "decision": "reviewed all"}],
                                            full_project=True)
        self.assertEqual(sorted(reviewed["recorded"]["files"]), sorted(files))
        self.assertTrue(check())
        (root / "tax.py").write_text("x = 2\n")
        self.assertTrue(check())
        for path in files[-3:]:
            (root / path).write_text(view(19))
            self.assertFalse(check())
            (root / path).write_text(view(12))
        # A shrinking evidence set also invalidates the previous assessment.
        (root / files[-1]).unlink()
        self.assertFalse(check())
        (root / files[-1]).write_text(view(12))
        (root / files[-2]).write_text(view(19))
        git(root, "add", files[-2])
        (root / files[-2]).write_text(view(12))
        self.assertFalse(check("staged"))
        self.assertTrue(check())

    def test_mixed_failure_and_review_keep_both_signature_sources(self):
        root = mk({"src/domain/model.py": "class Entity: pass",
                   "src/web/page.py": "class Page: pass",
                   "src/usecases/bad.py": "from web.page import Page\ndef use(p: Page): pass",
                   "src/usecases/read + save.py": "from domain.model import Entity\ndef save(e: Entity): pass"})
        self.addCleanup(shutil.rmtree, root)
        a = service.check(root, scope="full")["standard"]["assessment"]
        rule = next(r for r in a["rules"] if r["id"] == "DEP-07")
        self.assertEqual(rule["status"], "fail")
        self.assertIn("src/usecases/read + save.py", a["evidence_files"]["DEP-07"])
        self.assertIn("src/usecases/bad.py", a["evidence_files"]["DEP-07"])

    def test_deleted_file_is_not_missing_review_evidence(self):
        root = mk({"src/domain/gone.py": "a = 1", "src/domain/keep.py": "b = 1"})
        self.addCleanup(shutil.rmtree, root)
        (root / "src/domain/gone.py").unlink()
        (root / "src/domain/keep.py").write_text("b = 2")
        a = service.check(root, refresh_adr=False)["standard"]["assessment"]
        self.assertEqual(a["evidence_files"]["CLS-01"], ["src/domain/keep.py"])
        self.assertFalse(a["verification_errors"])

    def test_unavailable_evidence_cannot_be_signed_off(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for path in ("missing.py", "../outside.py", str(root / "absolute.py")):
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, "unavailable review evidence"):
                    service._assess.decision_entry(root, "CLS-01", "checked", "", "", [path])

    def test_recorded_decision_settles_review_until_evidence_changes(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n"})
        service.check(root, scope="full")
        (root / "src/domain/a.py").write_text("x = 2\n")  # CLS-01: an inner-layer file was modified
        r = service.check(root)
        a = r["standard"]["assessment"]
        self.assertIn("CLS-01", r["self_review"])
        self.assertTrue(all(c["rule"] not in r["self_review"] for c in a["checklist"]))
        out = service.record_decisions(root, [{"rule": "CLS-01", "decision": "edit needed"},
                                              {"rule": "DEP-11", "decision": "no new switches"}])
        self.assertEqual([e["rule"] for e in out["recorded_all"]], ["CLS-01", "DEP-11"])
        self.assertEqual(out["recorded"]["rule"], "CLS-01")  # single-entry shape kept for old clients
        self.assertEqual(list(out["recorded"]["files"]), ["src/domain/a.py"])
        self.assertEqual(out["recorded_all"][1]["files"], {})  # checklist rule: nothing to bind
        self.assertNotIn("CLS-01", service.check(root)["self_review"])
        again = service.record_decisions(root, [{"rule": "CLS-01", "decision": "still needed"}])
        self.assertEqual(list(again["recorded"]["files"]), ["src/domain/a.py"])  # settled rule keeps its files
        self.assertNotIn("CLS-01", service.check(root)["self_review"])
        (root / "src/web/b.py").write_text("x = 3\n")  # not in CLS-01's evidence
        self.assertNotIn("CLS-01", service.check(root)["self_review"])
        (root / "src/domain/a.py").write_text("x = 4\n")
        self.assertIn("CLS-01", service.check(root)["self_review"])
        before = (root / ".cleararch/decisions.jsonl").read_text()
        for bad in ([{"rule": "CLS-01", "decision": "ok"}, {"rule": "XYZ-99", "decision": "x"}],
                    [{"rule": "CLS-01", "decision": "ok"}, {"rule": "CMP-01", "decision": "ok", "reason": None}]):
            with self.assertRaises(service.ServiceError):
                service.record_decisions(root, bad)
        self.assertEqual((root / ".cleararch/decisions.jsonl").read_text(), before)  # nothing half-written

    def test_coverage_uses_full_evidence_not_the_shown_list(self):
        files = {f"src/usecases/u{n}.py": f"class C{n}:\n" + "".join(f"    def m{k}(self): pass\n" for k in range(12))
                 for n in range(12)}
        root = mk({"src/domain/e.py": "x = 1\n", **files})
        for n in range(12):
            (root / f"src/usecases/u{n}.py").write_text(files[f"src/usecases/u{n}.py"] + "X = 1\n")
        r = service.check(root)
        item = next((i for i in r["standard"]["assessment"]["review"] if len(i["files"]) > 10), None)
        if item is None:
            self.skipTest("no rule produced more than 10 evidence files here")
        service.record_decisions(root, [{"rule": item["rule"], "decision": "ok"}])
        self.assertNotIn(item["rule"], service.check(root)["self_review"])
        last = item["files"][-1]
        (root / last).write_text((root / last).read_text() + "Y = 2\n")
        self.assertIn(item["rule"], service.check(root)["self_review"])

    def test_self_review_falls_back_when_assessment_fails(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n"})
        (root / "src/domain/a.py").write_text("x = 2\n")
        with mock.patch.object(service._assess, "run", side_effect=RuntimeError("boom")):
            r = service.check(root)
        self.assertEqual(r["self_review"], service.SELF_REVIEW)

    def test_staged_check_reads_decisions_from_the_work_tree(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n"})
        service.check(root, scope="full")
        (root / "src/domain/a.py").write_text("x = 2\n")
        git(root, "add", "src/domain/a.py")
        self.assertIn("CLS-01", service.check(root, scope="staged")["self_review"])
        service.record_decisions(root, [{"rule": "CLS-01", "decision": "edit needed"}])  # not staged
        self.assertNotIn("CLS-01", service.check(root, scope="staged")["self_review"])

    def test_test_files_may_depend_on_production_code(self):
        root = mk({"src/domain/a.py": "x = 1\n", "tests/test_a.py": "from src.domain import a\n"})
        service.check(root, scope="full")
        r = service.can_depend(root, "tests/test_a.py", ["src/domain/a.py", "sqlite3"])
        self.assertTrue(all(x["allowed"] for x in r["results"]), r)
        self.assertEqual(r["results"][0].get("resolved"), "src/domain/a.py")
        bad = service.can_depend(root, "tests/test_a.py", ["../../outside/x.py"])["results"][0]
        self.assertFalse(bad["allowed"], bad)

    def test_tests_are_marked_by_the_agent_not_by_name(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n", "tests/test_a.py": "x = 1\n"})
        service.check(root, scope="full")
        comps = {c.path: c.layer for c in __import__("cleararch.core.configstore", fromlist=["x"]).load(root).components}
        self.assertEqual(comps.get("tests"), "unclassified")  # an ordinary component until marked
        out = service.layout(root, tests=["tests"], confirm=True)
        self.assertIn("tests += tests/**", out["changed"])
        cfg = __import__("cleararch.core.configstore", fromlist=["x"]).load(root)
        self.assertTrue(cfg.is_test("tests/test_a.py"))
        self.assertNotIn("tests", {c.path for c in cfg.components})
        with self.assertRaises(service.ServiceError):
            service.layout(root, tests=["nope"])

    def test_marking_production_code_as_tests_is_refused(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "from src.domain import a\n"})
        service.check(root, scope="full")
        with self.assertRaises(service.ServiceError):
            service.layout(root, tests=["src/domain"])

    def test_mark_tests_in_the_same_call_as_a_layer_update(self):
        root = mk({"src/domain/a.py": "x = 1\n", "tests/t.py": "x = 1\n"})
        service.check(root, scope="full")
        out = service.layout(root, [{"component": "tests", "layer": "main"}], tests=["tests"], confirm=True)
        self.assertIn("tests += tests/**", out["changed"])
        self.assertFalse(any(c.startswith("tests:") for c in out["changed"]))

    def test_precheck_of_a_file_outside_every_component_does_not_fail(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n"})
        service.check(root, scope="full")
        res = service.can_depend(root, "src/__init__.py", ["src/web/b.py"])["results"][0]
        self.assertEqual((res["allowed"], res["rule"]), (False, "STR-04"))
        self.assertIn("arch_layout", res["fix"])

    def test_inner_layer_environment_reads_block_and_file_access_is_reported(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n"})
        service.check(root, scope="full")
        service.layout(root, confirm=True)
        (root / "src/domain/a.py").write_text("import os\nfrom pathlib import Path\nA = os.environ.get('X')\n"
                                              "B = os.getenv('Y')\nC = Path('f').read_text()\n")
        (root / "src/web/b.py").write_text("import os\nX = os.environ.get('X')\n")  # outer layer: fine
        r = service.check(root)
        self.assertEqual(sorted((v["rule"], v["line"]) for v in r["blocking"]), [("DEP-05", 3), ("DEP-05", 4)])
        (root / "src/domain/a.py").write_text("from pathlib import Path\nC = Path('f').read_text()\n")
        dep05 = next(x for x in service.check(root, scope="full")["standard"]["assessment"]["rules"] if x["id"] == "DEP-05")
        self.assertEqual(dep05["status"], "warn")
        self.assertIn("read_text", dep05["evidence"][0])

    def test_broad_test_patterns_are_refused(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n"})
        service.check(root, scope="full")
        service.layout(root, confirm=True)
        for pats in (["**"], ["src/domain"], ["src/**"], ["src/domain/*.py"]):
            with self.assertRaises(service.ServiceError, msg=pats):
                service.layout(root, tests=pats)
        self.assertNotIn("tests:", (root / "arch.yml").read_text())

    def test_nested_tests_in_a_layered_component_can_be_marked(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n",
                   "src/domain/tests/test_a.py": "from src.web import b\n"})
        service.check(root, scope="full")
        service.layout(root, confirm=True)
        git(root, "add", "-A"); git(root, "commit", "-q", "-m", "confirm")
        service.layout(root, tests=["src/domain/tests"])
        git(root, "add", "-A"); git(root, "commit", "-q", "-m", "mark")
        r = service.check(root, scope="full")
        self.assertTrue(r["standard"]["meets_standard"], r["standard"]["problems"])
        self.assertEqual(r["blocking"], [])
        self.assertEqual(service.metrics(root)["components"]["src-domain"]["fan_out"], 0)  # test deps do not count

    def test_unclassified_dirs_are_not_a_way_around_can_depend(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n"})
        service.check(root, scope="full")
        service.layout(root, confirm=True)
        (root / "src/extra").mkdir()
        (root / "src/extra/x.py").write_text("x = 1\n")
        service.check(root)
        for src, dst in (("src/extra/x.py", "src/web/b.py"), ("src/domain/a.py", "src/extra/x.py")):
            res = service.can_depend(root, src, [dst])["results"][0]
            self.assertEqual((res["allowed"], res.get("rule")), (False, "STR-04"))

    def test_hand_written_ignore_stays_an_ignore(self):
        root = mk({"src/domain/a.py": "x = 1\n", "tests/t.py": "x = 1\n",
                   "arch.yml": "version: 1\nlayers: [entities]\ncomponents:\n"
                               "  - { name: d, layer: entities, path: src/domain }\nignore: [tests/**]\n"})
        r = service.check(root, scope="full")
        self.assertFalse(service._load(root).is_test("tests/t.py"))
        self.assertTrue(any("tests/**" in w for w in r["standard"]["weakened_settings"]))
        self.assertEqual([v for v in r["blocking"] if v["file"].startswith("tests/")], [])

    def test_code_in_a_component_without_layer_blocks_after_confirmation(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n"})
        service.check(root, scope="full")
        service.layout(root, confirm=True)
        (root / "src/extra").mkdir()
        (root / "src/extra/x.py").write_text("from src.web import b\n")
        r = service.check(root)
        self.assertIn(("STR-04", "src/extra/x.py"), {(v["rule"], v["file"]) for v in r["blocking"]})

    def test_inner_layer_file_io_is_reported(self):
        root = mk({"src/domain/a.py": "x = 1\n", "src/web/b.py": "x = 1\n"})
        service.check(root, scope="full")
        service.layout(root, confirm=True)
        (root / "src/domain/a.py").write_text("def load(p):\n    with open(p) as f:\n        return f.read()\n")
        (root / "src/web/b.py").write_text("def load(p):\n    return open(p).read()\n")  # outer layer: fine
        r = service.check(root)
        self.assertEqual({(v["rule"], v["file"]) for v in r["blocking"]}, {("DEP-05", "src/domain/a.py")})

    def test_old_name_based_test_ignore_is_migrated(self):
        root = mk({"src/domain/a.py": "x = 1\n", "tests/test_a.py": "x = 1\n"})
        service.check(root, scope="full")
        y = root / "arch.yml"
        y.write_text(y.read_text() + "ignore: [tests/**]\n")
        service.check(root)
        text = y.read_text()
        self.assertNotIn("tests: [tests/**]", text)
        self.assertIsNotNone(service._load(root).component_of("tests/test_a.py"))
        self.assertNotIn("ignore: [tests/**]", text)

    def test_platform_name_does_not_grant_an_exemption(self):
        root = mk({"platform/logic.c": "#include <stm32f4xx.h>\n"})
        rule = rules_of(service.check(root, scope="full"))["EMB-01"]
        self.assertEqual(rule["status"], "review")
        self.assertIn("platform/logic.c", rule["evidence"][0])

    def test_embedded_rules(self):
        root = mk({
            "src/hal/gpio.c": "#include <stm32f4xx.h>\nvoid gpio(void) {}\n",
            "src/domain/platform/logic.c": "#include <stm32f4xx.h>\n#include <pthread.h>\n__attribute__((interrupt)) void isr(void) {}\n",
        })
        text = ("version: 1\nlayers: [entities, frameworks]\ncomponents:\n"
                "  - { name: domain, layer: entities, path: src/domain }\n"
                "  - { name: hal, layer: frameworks, path: src/hal }\n")
        (root / "arch.yml").write_text(text)
        rules = rules_of(service.check(root, scope="full"))
        self.assertEqual([rules[k]["status"] for k in ("EMB-01", "EMB-02", "EMB-04")], ["fail", "fail", "fail"])
        self.assertTrue(all("src/domain/platform/logic.c" in rules[k]["evidence"][0] for k in ("EMB-01", "EMB-02", "EMB-04")))

    def test_no_false_positives_on_prose_constants_and_domain_names(self):
        root = mk({
            "src/domain/a.py": textwrap.dedent('''
                """Select the order from the list and update the set."""
                from typing import Protocol
                msg = "please select one from the menu"
                __all__ = ["f"]
                LIMITS = {"a": 1}
                class FileNamePolicy(Protocol):
                    def ok(self) -> bool: ...
            '''),
            "src/web/b.py": "x = 1\n",
        })
        rules = rules_of(service.check(root, scope="full"))
        self.assertEqual(rules["BND-03"]["status"], "pass")
        self.assertNotEqual(rules["CLS-03"]["status"], "fail")
        self.assertEqual(rules["CLS-04"]["status"], "info")

    def test_js_constants_are_not_mutable_state(self):
        root = mk({"src/domain/a.ts": "export const COLORS = ['r'];\nexport const cfg = { a: 1 } as const;\n"
                                      "let counter = 0;\n", "src/web/w.ts": "export const x = 1;\n"})
        r = rules_of(service.check(root, scope="full"))["CLS-04"]
        self.assertEqual(r["evidence"], ["src/domain/a.ts:3 module variable counter"])

    def test_overview_counts(self):
        res = [{"id": "A", "kind": "auto", "status": "fail", "summary": "x"},
               {"id": "B", "kind": "semantic", "status": "review", "summary": "y", "ask": "q"}]
        ov = assessment.overview(res)
        self.assertEqual((ov["failed"], ov["review"]), (["A"], ["B"]))


if __name__ == "__main__":
    unittest.main()
