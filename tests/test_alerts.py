"""Default rule checks, change history and developer-facing signals."""
import unittest
from unittest.mock import patch

from cleararch.adapters import output, reports
from cleararch.core import history, service
from cleararch.domain import metrics
from tests.test_assessment import mk, rules_of
from tests.test_core import git


class Alerts(unittest.TestCase):
    def test_only_production_targets_count_towards_test_coupling(self):
        files = {f"src/domain/p{i}.py": f"class P{i}: pass" for i in range(8)}
        root = mk({**files, "tests/helper.py": "class Helper: pass", "tests/check.py": "x = 1"})
        service.layout(root, tests=["tests"], confirm=True)
        for count in (7, 8):
            lines = ["from tests.helper import Helper"] + [f"from domain.p{i} import P{i}" for i in range(count)]
            (root / "tests/check.py").write_text("\n".join(lines) + "\n")
            rule = rules_of(service.check(root, refresh_adr=False))["TST-03"]
            self.assertEqual(rule["status"], "warn" if count == 8 else "info")
            if count == 8:
                self.assertIn("8 production files", rule["evidence"][0])

    def test_indirect_paths_are_visible_in_both_history_rules(self):
        paths = ["src/domain/model.py", "src/web/a.py"]
        (self.root / "src/web/link.py").write_text("from domain.model import Order\n")
        (self.root / paths[1]).write_text("from web.link import Order\n")
        with patch.object(service.ports.vcs(), "commits", return_value=[paths] * 3):
            data = rules_of(service.check(self.root, refresh_adr=False))
        self.assertEqual(data["CMP-02"]["metrics"]["cross_pairs_with_indirect_dependency"], 1)
        for rid in ("CMP-02", "DEC-03"):
            self.assertIn("src/web/a.py -> src/web/link.py -> src/domain/model.py", data[rid]["evidence"][0])

    def test_history_review_requires_current_evidence_and_reopens_on_regression(self):
        paths = ["src/domain/model.py", "src/web/a.py"]
        page = self.root / paths[1]
        page.write_text("class View: pass\n")
        service.layout(self.root, confirm=True)
        commits = [paths] * 3
        with patch.object(service.ports.vcs(), "commits", return_value=commits):
            rules = ("CMP-02", "DEC-03")
            service.record_decision(self.root, "CMP-02", "ordinary note")
            active = rules_of(service.check(self.root))
            items = [dict(rule=rid, decision="Boundaries checked", reason="No remaining import after refactor",
                          review_token=active[rid]["review_token"]) for rid in rules]
            with self.assertRaises(service.ServiceError):
                service.record_decisions(self.root, [items[0], dict(items[1], review_token="stale")])
            with self.assertRaises(service.ServiceError):
                service.record_decisions(self.root, [dict(items[0], reason="")])
            self.assertEqual(rules_of(service.check(self.root))["CMP-02"]["status"], "warn")
            service.record_decisions(self.root, items)
            for compact in (True, False):
                payload, text = reports.check(self.root, compact=compact)
                for rid in rules:
                    reviewed = rules_of(payload)[rid]
                    self.assertEqual(reviewed["status"], "info")
                    self.assertEqual(reviewed["observed_status"], "warn")
                    self.assertEqual(reviewed["evidence"], active[rid]["evidence"])
                    self.assertIn(f"reviewed: {rid}", text)
                    self.assertIn(reviewed["evidence"][0], text)
            adr = self.root / "docs/adr/architecture-assessment.md"
            for rid in rules:
                self.assertIn(f"**{rid}** [evidence matches]", adr.read_text())
            commits.append(paths)
            for rid in rules:
                self.assertEqual(rules_of(service.check(self.root))[rid]["status"], "warn")
                self.assertIn(f"**{rid}** [historical]", adr.read_text())
            commits.pop()
            page.write_text("class View: value = 1\n")
            self.assertEqual(rules_of(service.check(self.root))["CMP-02"]["status"], "warn")
            page.write_text("from domain.model import Order\n")
            with self.assertRaises(service.ServiceError):
                service.record_decisions(self.root, items)
            fresh = rules_of(service.check(self.root))
            for rid in rules:
                self.assertEqual(fresh[rid]["status"], "warn")
                self.assertIn("src/web/a.py -> src/domain/model.py", fresh[rid]["evidence"][0])
                self.assertNotIn("review_token", fresh[rid])
            self.assertEqual(fresh["MET-05"]["status"], "warn")

    def test_latest_review_survives_rotation_and_an_ordinary_note_reopens(self):
        paths = ["src/domain/model.py", "src/web/a.py"]
        (self.root / paths[1]).write_text("class View: pass\n")
        service.layout(self.root, confirm=True)
        with patch.object(service.ports.vcs(), "commits", return_value=[paths] * 3):
            signal = rules_of(service.check(self.root))["CMP-02"]
            item = dict(rule="CMP-02", decision="Independent changes", reason="Verified the class boundaries",
                        review_token=signal["review_token"])
            service.record_decisions(self.root, [item])
            service.record_decision(self.root, "DEP-11", "x" * (history.PAGE_BYTES + 1))
            journal = self.root / ".cleararch/decisions.jsonl"
            with patch.object(history, "_index_path", return_value=self.root / "empty-cache"):
                current = rules_of(service.check(self.root))
                self.assertEqual(current["CMP-02"]["review_state"], "reviewed")
                self.assertEqual(current["DEC-03"]["status"], "warn")
            service.record_decision(self.root, "CMP-02", "reconsider the boundary")
            self.assertEqual(rules_of(service.check(self.root))["CMP-02"]["status"], "warn")
            with patch.object(history, "_index_path", return_value=self.root / "another-cache"):
                self.assertEqual(rules_of(service.check(self.root))["CMP-02"]["status"], "warn")
            self.assertTrue(journal.exists())

    def test_shared_adapter_preserves_scope_and_snapshot_defaults(self):
        for scope in ("changed", "files", "staged", "full"):
            for compact in (False, True):
                with self.subTest(scope=scope, compact=compact), patch.object(service, "check") as check:
                    check.return_value = dict(blocking=[], warnings=[], files_checked=0, baseline_hits=0)
                    payload, text = reports.check(
                        self.root, scope=scope, compact=compact, notes=["test diagnostic"])
                    check.assert_called_once()
                    routine = compact and scope in ("changed", "files")
                    self.assertEqual(check.call_args.kwargs["routine"], routine)
                    self.assertEqual(check.call_args.kwargs["refresh_adr"], not routine)
                    self.assertEqual(check.call_args.kwargs["include"], service.DEFAULT_INCLUDE)
                    self.assertEqual(payload["notes"], ["test diagnostic"])
                    self.assertEqual(text, output.check(payload, "agent"))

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

    def test_metrics_reused_only_for_the_same_production_graph(self):
        service.context(self.root)
        with patch.object(metrics, "measure", wraps=metrics.measure) as measure:
            result = service.check(self.root, scope="full", include=["metrics"], refresh_adr=False)
            self.assertEqual(measure.call_count, 1)
        self.assertEqual(result["metrics"]["components"]["src-domain"]["fan_in"], 1)
        self.assertEqual(rules_of(result)["MET-05"]["status"], "warn")

        with (self.root / "arch.yml").open("a") as stream:
            stream.write("ignore: [src/web/a.py]\n")
        commits = [["src/domain/model.py", "src/web/a.py"]] * 3
        with patch.object(service.ports.vcs(), "commits", return_value=commits), \
                patch.object(metrics, "measure", wraps=metrics.measure) as measure:
            result = service.check(self.root, scope="full", include=["metrics"], refresh_adr=False)
            self.assertEqual(measure.call_count, 2)
        self.assertEqual(result["metrics"]["components"]["src-domain"]["fan_in"], 0)
        self.assertEqual(rules_of(result)["MET-05"]["status"], "warn")
        self.assertEqual(rules_of(result)["CMP-02"]["metrics"]["pairs_across_components"], 1)
        self.assertEqual(len(rules_of(result)["DEC-03"]["evidence"]), 2)

    def test_strict_check_recovers_retired_owner_even_when_locally_ignored(self):
        service.context(self.root)
        web = self.root / "src/web/a.py"
        web.unlink()
        service.context(self.root)
        with (self.root / "arch.yml").open("a") as stream:
            stream.write("ignore: [src/web/**]\n")
        web.write_text("from domain.model import Order\n")
        commits = [["src/domain/model.py", "src/web/a.py"]] * 3
        with patch.object(service.ports.vcs(), "commits", return_value=commits):
            result = service.check(self.root, refresh_adr=False)
        self.assertEqual(rules_of(result)["CMP-02"]["status"], "warn")
        self.assertEqual(rules_of(result)["DEC-03"]["status"], "warn")
        self.assertTrue(any("restored" in note for note in result["notes"]))

    def test_adr_write_failure_is_visible_with_findings(self):
        (self.root / "docs").write_text("not a directory")
        payload, text = reports.check(self.root, compact=True, refresh_adr=True)
        self.assertIsNone(payload["standard"]["assessment"]["adr"])
        self.assertIn("cannot update docs/adr/architecture-assessment.md", text)
        self.assertEqual(rules_of(payload)["MET-05"]["status"], "warn")

    def test_current_dependencies_do_not_erase_co_change_history(self):
        commits = [["src/domain/model.py", "src/web/a.py"]] * 3
        with patch.object(service.ports.vcs(), "commits", return_value=commits):
            for count, label in [(1, "src/web/a.py -> src/domain/model.py"),
                                 (0, "no direct dependency detected")]:
                if not count:
                    (self.root / "src/web/a.py").write_text("x = 1\n")
                found = rules_of(service.check(self.root, refresh_adr=False))
                self.assertEqual(found["CMP-02"]["metrics"]["cross_pairs_with_direct_dependency"], count)
                for rule, size in (("CMP-02", 1), ("DEC-03", 2)):
                    self.assertEqual(found[rule]["status"], "warn")
                    self.assertEqual(len(found[rule]["evidence"]), size)
                    for line in found[rule]["evidence"]:
                        self.assertIn("3 commits together", line)
                        self.assertIn(label, line)

    def test_corrupt_snapshot_keeps_other_alerts_visible(self):
        commits = [["src/domain/model.py", "src/web/a.py"]] * 3
        path = self.root / history.HISTORY_DIR / "v1.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        with patch.object(service.ports.vcs(), "commits", return_value=commits):
            for data in ('[]', '{"components":{"src-domain":null}}',
                         '{"components":{"src-domain":{"distance":"bad"}}}'):
                path.write_text(data)
                found = rules_of(service.check(self.root, refresh_adr=False))
                for rule in ("MET-07", "CMP-02", "DEC-03"):
                    self.assertEqual(found[rule]["status"], "warn")
                self.assertIn("v1", found["MET-07"]["summary"])

    def test_explicit_metrics_on_empty_scope_do_not_promote_project_warnings(self):
        service.context(self.root)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "layout")
        for scope in ("changed", "staged", "files"):
            with self.subTest(scope=scope):
                result = service.check(self.root, scope=scope, include=["metrics"], refresh_adr=False)
                self.assertEqual((result["files_checked"], result["blocking"], result["warnings"]), (0, [], []))
                self.assertIsNotNone(result["metrics"])
                self.assertEqual(result["metrics"]["components"]["src-domain"]["fan_in"], 1)
                self.assertEqual(rules_of(result)["MET-05"]["status"], "warn")

    def test_failed_release_snapshot_is_reported_without_losing_alerts(self):
        git(self.root, "tag", "v1")
        with patch.object(history, "save", side_effect=OSError("read-only snapshot")):
            payload, text = reports.check(self.root, compact=True)
        self.assertIn("read-only snapshot", text)
        self.assertTrue(any("v1" in note and "read-only snapshot" in note for note in payload["notes"]))
        self.assertEqual(rules_of(payload)["MET-05"]["status"], "warn")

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

    def test_staged_layout_and_new_files_are_independent_of_worktree(self):
        service.context(self.root)
        config = self.root / "arch.yml"
        config.write_text(config.read_text() + "metrics: {volatility_days: 14}\n")
        git(self.root, "add", "arch.yml")
        git(self.root, "commit", "-qm", "layout")
        config.write_text(config.read_text().replace("volatility_days: 14", "volatility_days: 30"))
        path = "src/domain/new.py"
        (self.root / path).write_text("x = 1\n")
        git(self.root, "add", path)
        (self.root / path).unlink()
        result = rules_of(service.check(self.root, scope="staged"))
        self.assertEqual(result["DEC-03"]["metrics"]["window_days"], 14)
        self.assertEqual(result["CLS-01"]["status"], "pass")

    def test_staged_uses_release_metrics_without_saving_index_as_release(self):
        git(self.root, "tag", "-a", "v1", "-m", "annotated release")
        service.check(self.root, scope="full")
        self.assertTrue((self.root / ".cleararch/metrics/v1.json").is_file())
        git(self.root, "add", "arch.yml")
        git(self.root, "commit", "-qm", "layout")
        git(self.root, "tag", "v2")
        (self.root / "src/domain/model.py").write_text("x = 2\n")
        git(self.root, "add", "src")
        result = rules_of(service.check(self.root, scope="staged"))
        self.assertEqual(result["MET-07"]["metrics"].get("compared_to"), "v1")
        self.assertFalse((self.root / ".cleararch/metrics/v2.json").exists())

    def test_git_history_keeps_unusual_paths(self):
        name = "src/domain/test\r文件.py"
        (self.root / name).write_text("x = 1")
        git(self.root, "add", "src")
        git(self.root, "commit", "-qm", "add")
        commits = service.ports.vcs().commits(self.root, 90)
        assert commits
        self.assertIn(name, commits[0])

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

    def test_alert_list_covers_scope_project_and_metrics_without_repeating_scope(self):
        warn = dict(rule="CUSTOM", file="a.py", line=4, message="missing guard", severity="warning")
        result = dict(blocking=[], warnings=[warn], baseline_hits=0, files_checked=1,
                      standard=dict(summary="checked", findings=[dict(warn, baseline=False),
                                    dict(warn, baseline=False, message="missing test")]))
        for fmt in ("agent", "text", "json"):
            report = output.check(result, fmt)
            for message in ("missing guard", "missing test"):
                self.assertEqual(report.count(f"- [CUSTOM] Custom rule — a.py:4 — {message}"), 1)
        self.assertEqual(output.alert_list({}), [])
        changes = [dict(component="web", previous=0.1, current=0.4, since="v2")]
        metrics = dict(warnings=[], components={}, summary=dict(mean=None), changes=changes)
        for fmt in ("agent", "text", "json"):
            self.assertIn("- [MET-07] Distance regression — web D rose 0.10 -> 0.40", output.metrics(metrics, fmt))

    def test_resolved_warning_returns_as_new(self):
        def read(commits):
            with patch.object(service.ports.vcs(), "commits", return_value=commits):
                return service.check(self.root, routine=True, refresh_adr=False)["standard"]["assessment"]
        active = [["src/domain/model.py"]]
        read(active)
        self.assertIn("MET-05", read(active)["unchanged"])
        self.assertNotIn("MET-05", read([])["unchanged"])
        self.assertNotIn("MET-05", read(active)["unchanged"])

    def test_ci_caller_counts_towards_refactoring_evidence(self):
        root = mk({"src/domain/model.py": "class Order: pass\n",
                   "ci/check.py": "from domain.model import Order\n"})
        with patch.object(service.ports.vcs(), "commits", return_value=[["src/domain/model.py"]] * 4):
            rules = rules_of(service.check(root, scope="full"))
        self.assertEqual(rules["MET-05"]["status"], "warn")
        self.assertIn("1 production caller", rules["DEC-03"]["evidence"][0])

    def test_strongest_pair_includes_ci_source(self):
        model, page, tool = "src/domain/model.py", "src/web/page.py", "ci/check.py"
        root = mk({model: "class Order: pass", page: "x = 1", tool: "from domain.model import Order"})
        history = [[model, page]] * 3 + [[model, tool]] * 4
        with patch.object(service.ports.vcs(), "commits", return_value=history):
            payload, text = reports.check(root)
        rule = rules_of(payload)["DEC-03"]
        self.assertNotIn("src-domain", rule["metrics"].get("support_only", []))
        detail = next(line for line in rule["evidence"] if line.startswith("src-domain:"))
        self.assertIn(f"{tool} + {model}: 4 commits together", detail)
        self.assertIn(detail, text)

    def test_nested_tests_neither_create_nor_dilute_production_coupling(self):
        model, page = "src/domain/model.py", "src/web/a.py"
        tests = [f"src/web/tests/case{i}.py" for i in range(3)]
        root = mk({model: "x = 1", page: "y = 1", **{p: "from domain.model import x" for p in tests}})
        service.layout(root, tests=["src/web/tests"], confirm=True)

        def run(paths):
            with patch.object(service.ports.vcs(), "commits", return_value=[paths] * 3):
                return rules_of(service.check(root, scope="full", refresh_adr=False))

        self.assertEqual(run([model])["DEC-03"]["status"], "info")
        no_pair = run([model, *tests])
        self.assertEqual(no_pair["DEC-03"]["status"], "info")
        self.assertEqual(no_pair["CMP-02"]["metrics"]["co_changing_pairs"], 0)
        pair = run([model, page, *tests])
        self.assertEqual(pair["CMP-02"]["status"], "warn")
        self.assertEqual(pair["CMP-02"]["metrics"]["co_changing_pairs"], 1)
        self.assertEqual(pair["CMP-05"]["metrics"]["co_changes"], 1)
        self.assertEqual(pair["DEC-03"]["status"], "warn")
        self.assertIn("0 production callers", pair["DEC-03"]["evidence"][0])

    def test_unowned_test_files_do_not_count_as_within_component_pairs(self):
        model, page = "src/domain/model.py", "src/web/a.py"
        root = mk({model: "x=1", page: "y=1", "tests/check.py": "x=1"})
        service.layout(root, tests=["tests"], confirm=True)
        with patch.object(service.ports.vcs(), "commits", return_value=[[model, page, "tests/check.py"]] * 3):
            found = rules_of(service.check(root, refresh_adr=False))
        self.assertEqual(found["CMP-02"]["metrics"]["pairs_within_components"], 0)
        self.assertEqual(found["CMP-02"]["status"], "warn")

    def test_pair_beyond_first_two_hundred_still_triggers_refactoring(self):
        many = [f"src/domain/file{i}.py" for i in range(21)]
        pair = ["src/domain/other.py", "src/web/view.py"]
        root = mk({p: "x = 1" for p in many + pair})
        with patch.object(service.ports.vcs(), "commits", return_value=[many] * 4 + [pair] * 3):
            found = rules_of(service.check(root, refresh_adr=False))
        self.assertEqual(found["CMP-02"]["metrics"]["co_changing_pairs"], 211)
        self.assertEqual(found["CMP-02"]["metrics"]["pairs_across_components"], 1)
        self.assertEqual(found["DEC-03"]["status"], "warn")
        self.assertEqual(len(found["DEC-03"]["evidence"]), 2)
        for line in found["DEC-03"]["evidence"]:
            self.assertIn(pair[0], line)
            self.assertIn(pair[1], line)

    def test_all_candidates_reach_cli_on_repeated_checks(self):
        paths = [f"src/web{i}/view.py" for i in range(12)]
        root = mk({p: "x = 1" for p in paths})
        with patch.object(service.ports.vcs(), "commits", return_value=[paths] * 3):
            for _ in range(2):
                data = service.check(root, routine=True, refresh_adr=False)
                found = rules_of(data)
                self.assertEqual(len(found["CMP-02"]["evidence"]), 66)
                self.assertEqual(len(found["DEC-03"]["evidence"]), 12)
                for fmt in ("agent", "text", "json"):
                    report = output.check(data, fmt)
                    for rule in ("DEC-03", "CMP-02"):
                        for detail in found[rule]["evidence"]:
                            self.assertIn(detail, report)

    def test_same_line_forbidden_imports_and_file_access_are_all_visible(self):
        service.layout(self.root, confirm=True)
        source = self.root / "src/domain/model.py"
        source.write_text("import sqlite3, requests, sqlite3\nfrom pathlib import Path\nPath('data').read_text()\n")
        result = service.check(self.root, refresh_adr=False)
        self.assertEqual(sorted(v["subject"] for v in result["blocking"]), ["requests", "sqlite3"])
        rule = rules_of(result)["DEP-05"]
        self.assertEqual(rule["status"], "fail")
        self.assertTrue(any("read_text" in s for s in rule["evidence"]))
        for fmt in ("text", "agent", "json"):
            self.assertIn("read_text", output.check(result, fmt))

    def test_all_parse_diagnostics_reach_check_and_metrics(self):
        source = self.root / "src/domain/model.py"
        source.write_text("__import__(name)\n" * 25)
        result = service.check(self.root, refresh_adr=False)
        metrics = service.metrics(self.root)
        for fmt in ("text", "agent", "json"):
            for report in (output.check(result, fmt), output.metrics(metrics, fmt)):
                for line in range(1, 26):
                    self.assertIn(f"src/domain/model.py:{line}: dynamic import", report)

    def test_test_analysis_error_does_not_turn_into_missing_test_claim(self):
        root = mk({"src/domain/a.py": "x=1", "tests/t.py": "import a"})
        service.layout(root, tests=["tests"], confirm=True)
        real = service.build_graph

        def build(path, cfg, files):
            if files == ["tests/t.py"]:
                raise service.ServiceError("test extractor unavailable")
            return real(path, cfg, files)

        with patch.object(service, "build_graph", side_effect=build):
            result = service.check(root, scope="full", refresh_adr=False)
        for fmt in ("agent", "text", "json"):
            report = output.check(result, fmt)
            self.assertIn("test extractor unavailable", report)
            self.assertNotIn("no test files found", report)
        self.assertEqual(rules_of(result)["TST-05"]["status"], "n/a")

    def test_scope_dedup_keeps_different_locations_and_messages(self):
        item = dict(rule="CUSTOM", file="a.py", subject="shared", line=1, message="first")
        project = dict(item, baseline=False)
        findings = [project, dict(project, line=2, message="second"), dict(project, message="third")]
        data = dict(blocking=[item], warnings=[], files_checked=1, baseline_hits=0,
                    standard={"summary": "standard: NOT met", "findings": findings})
        self.assertEqual(set(output.check_guidance(data)), {"blocking", "report"})
        for fmt in ("agent", "text"):
            report = output.check(data, fmt)
            self.assertEqual(report.count("CUSTOM a.py:1 first"), 1)
            self.assertIn("CUSTOM a.py:2 second", report)
            self.assertIn("CUSTOM a.py:1 third", report)

    def test_preflight_and_metrics_present_diagnostics(self):
        data = {"results": [{"target": "x", "allowed": True, "reason": "inferred", "fix": "confirm layer"}],
                "notes": ["resolver unavailable"]}
        for fmt in ("agent", "text", "json"):
            report = output.dependencies(data, fmt)
            for text in ("resolver unavailable", "confirm layer", "inferred"):
                self.assertIn(text, report)

    def test_every_documented_rule_keeps_each_alert_in_all_renderings(self):
        # Exercise presentation separately from rule thresholds and project history.
        ids = [r["id"] for r in service._rule_rows(service.rules_document())]
        for status in ("fail", "warn"):
            rules = [dict(id=rid, kind="measure", status=status, summary=f"summary-{rid}",
                          evidence=[f"[{rid}-{i}]" for i in range(14)]) for rid in ids]
            raw: dict = dict(files_checked=0, blocking=[], warnings=[], baseline_hits=0,
                             standard={"summary": "project", "assessment": {"rules": rules}})
            for compact in (True, False):
                payload = output.check_payload(raw, compact=compact)
                self.assertEqual(payload["standard"]["assessment"]["rules"], rules)
                for fmt in ("text", "agent", "json"):
                    report = output.check(payload, fmt)
                    for rule in rules:
                        prefix = "Failed: " if status == "fail" else ""
                        rid = rule["id"]
                        self.assertIn(f"- [{rid}] {output._TITLES[rid]} — {prefix}{rule['summary']}", report)
                        for item in rule["evidence"]:
                            self.assertIn(item, report)
            self.assertNotIn("guidance", raw)
            self.assertNotIn("detail", raw["standard"]["assessment"])

    def test_review_output_keeps_every_pending_item_and_file(self):
        reviews = [dict(rule=f"REVIEW-{i}", ask=f"question-{i}", evidence=[f"[file-{i}-{j}]" for j in range(15)])
                   for i in range(13)]
        assessment = dict(review=reviews, overview={"by_status": {"review": 13}, "failed": []}, adr=None)
        raw = dict(files_checked=0, blocking=[], warnings=[], baseline_hits=0,
                   standard={"summary": "project", "assessment": assessment})
        for fmt in ("text", "agent", "json"):
            report = output.check(raw, fmt)
            for item in reviews:
                self.assertIn(item["ask"], report)
                for detail in item["evidence"]:
                    self.assertIn(detail, report)
