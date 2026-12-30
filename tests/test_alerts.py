"""Default rule checks, change history and developer-facing signals."""
import unittest
from unittest.mock import patch

from cleararch.adapters import output
from cleararch.core import service
from tests.test_assessment import mk, rules_of
from tests.test_core import git


class Alerts(unittest.TestCase):
    def setUp(self):
        self.root = mk({"src/domain/model.py": "class Order: pass\n",
                        "src/web/a.py": "from domain.model import Order\n"})

    def test_default_and_explicit_metrics_agree(self):
        default = service.check(self.root)
        full = service.check(self.root, scope="full", include=["deps", "cycles", "metrics"])
        ids = {v["rule"] for v in full["warnings"]}
        self.assertIn("MET-05", ids)
        for rid in ids:
            self.assertEqual(rules_of(default)[rid]["status"], "warn")
            self.assertEqual(rules_of(full)[rid]["status"], "warn")
        for fmt in ("agent", "text"):
            text = output.check(default, fmt)
            for r in rules_of(default).values():
                if r["status"] in ("fail", "warn"):
                    self.assertIn(r["id"], text)
            self.assertIn("Extract interfaces", text)

    def test_quiet_unknown_and_dirty(self):
        with patch.object(service.ports.vcs(), "commits", return_value=[]) as log:
            self.assertEqual(rules_of(service.check(self.root))["MET-05"]["status"], "pass")
            log.assert_called_once_with(self.root, 90)
            (self.root / "src/domain/model.py").write_text("class Order: x = 1\n")
            self.assertEqual(rules_of(service.check(self.root))["MET-05"]["status"], "warn")
        with patch.object(service.ports.vcs(), "commits", return_value=None):
            self.assertIn("unknown", rules_of(service.check(self.root))["MET-05"]["evidence"][0])

    def test_frequency_and_cross_component_change(self):
        for n in range(2):
            for f in ("src/domain/model.py", "src/web/a.py"):
                with (self.root / f).open("a") as stream:
                    stream.write(f"# {n}\n")
            git(self.root, "add", "src")
            git(self.root, "commit", "-qm", f"change {n}")
        result = rules_of(service.check(self.root))
        self.assertEqual(result["CMP-02"]["status"], "warn")
        self.assertEqual(result["DEC-03"]["status"], "warn")
        self.assertIn("3 commits", result["DEC-03"]["evidence"][0])
        self.assertIn("src-domain", result["DEC-03"]["evidence"][0])

    def test_history_window_exemptions_and_staging(self):
        service.context(self.root)
        with (self.root / "arch.yml").open("a") as f:
            f.write("metrics: {volatility_days: 14, stable_exempt: [src-domain]}\n")
        git(self.root, "add", "arch.yml")
        with patch.object(service.ports.vcs(), "commits", return_value=[["src/domain/model.py"]]) as log:
            result = rules_of(service.check(self.root, scope="staged"))
            log.assert_called_once_with(self.root, 14)
            self.assertEqual(result["MET-05"]["status"], "pass")
            self.assertEqual(result["DEC-03"]["metrics"]["window_days"], 14)

    def test_git_history_keeps_unusual_paths(self):
        name = "src/domain/test\r文件.py"
        (self.root / name).write_text("x = 1")
        git(self.root, "add", "src")
        git(self.root, "commit", "-qm", "add")
        self.assertIn(name, service.ports.vcs().commits(self.root, 90)[0])

    def test_routine_checks_keep_warnings_but_avoid_repeated_work(self):
        def check():
            return service.check(self.root, routine=True, refresh_adr=False)
        one = check()
        two = check()
        a = two["standard"]["assessment"]
        self.assertFalse((self.root / "docs/adr/architecture-assessment.md").exists())
        self.assertIn("MET-05", a["unchanged"])
        self.assertEqual(a["review"], one["standard"]["assessment"]["review"])
        self.assertFalse(a["checklist"])
        for fmt in ("agent", "text"):
            report = output.check(two, fmt)
            self.assertIn("MET-05 " + rules_of(two)["MET-05"]["summary"], report)
            self.assertIn("Extract interfaces", report)
            self.assertIn("Non-blocking", report)
            self.assertNotIn("Fix blockers", report)
            self.assertNotIn("Action required", report)
        self.assertIn("report", output.check(two, "agent"))
        self.assertEqual(rules_of(one), rules_of(two))
        self.assertTrue(service.check(self.root, scope="full")["standard"]["assessment"]["adr"])

    def test_guidance_distinguishes_blockers_warnings_and_clean_results(self):
        blocker = {"rule": "DEP-01", "file": "a.py", "line": 1, "message": "outward dependency"}
        warning = {"rule": "MET-01", "file": "b.py", "line": 2, "message": "unstable dependency"}
        clean = {"blocking": [], "warnings": [], "baseline_hits": 0, "files_checked": 2}
        self.assertEqual(output.check_guidance(clean), {})
        self.assertEqual(output.check(clean, "agent"), "")
        for result in (dict(clean, warnings=[warning]),
                       dict(clean, standard={"assessment": {"error": "incomplete analysis"}}),
                       dict(clean, standard={"assessment": {"rules": [
                           {"id": "DEP-07", "status": "fail", "summary": "project risk"}]}})):
            self.assertEqual(set(output.check_guidance(result)), {"report"})
        self.assertEqual(set(output.check_guidance(dict(clean, blocking=[blocker]))), {"blocking"})
        mixed = dict(clean, warnings=[warning], blocking=[blocker])
        self.assertEqual(set(output.check_guidance(mixed)), {"blocking", "report"})
        report = output.check(mixed, "agent")
        self.assertIn("DEP-01 a.py:1", report)
        self.assertIn("MET-01 b.py:2", report)
        self.assertIn("continue unaffected work", report)
        self.assertIn("impact", report)
        self.assertIn("without waiting", report)

    def test_resolved_warning_returns_as_new(self):
        def read(commits):
            with patch.object(service.ports.vcs(), "commits", return_value=commits):
                return service.check(self.root, routine=True, refresh_adr=False)["standard"]["assessment"]
        active = [["src/domain/model.py"]]
        read(active)
        self.assertIn("MET-05", read(active)["unchanged"])
        self.assertNotIn("MET-05", read([])["unchanged"])
        self.assertNotIn("MET-05", read(active)["unchanged"])

    def test_support_only_incoming_preserves_structural_warning(self):
        root = mk({"src/domain/model.py": "class Order: pass\n",
                   "ci/check.py": "from domain.model import Order\n"})
        with patch.object(service.ports.vcs(), "commits", return_value=[["src/domain/model.py"]] * 4):
            rules = rules_of(service.check(root, scope="full"))
        self.assertEqual(rules["MET-05"]["status"], "warn")
        self.assertIn("src-domain", rules["DEC-03"]["metrics"]["support_only"])
        self.assertEqual(rules["DEC-03"]["status"], "info")
