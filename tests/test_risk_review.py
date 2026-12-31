"""Review lifecycle across real dependency chains, unrelated changes and storage failures."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cleararch.adapters import reports
from cleararch.core import history, service
from tests.test_assessment import rules_of
from tests.test_core import git, write


class RiskReviewTest(unittest.TestCase):
    rules = ("CMP-02", "DEC-03")
    start = "src/web/start.py"
    middle = "src/adapters/middle.py"
    end = "src/domain/end.py"
    other = "src/main/other.py"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.adr = self.root / "docs/adr/architecture-assessment.md"
        self.journal = self.root / ".cleararch/decisions.jsonl"
        git(self.root, "init", "-q")
        write(self.root, self.start, "from adapters.middle import f\n")
        write(self.root, self.middle, "from services.handler import g\ndef f(): return g()\n")
        write(self.root, "src/services/handler.py", "from domain.end import h\ndef g(): return h()\n")
        write(self.root, self.end, "def h(): return 1\n")
        write(self.root, self.other, "value = 42\n")
        for i in range(3):
            for path in (self.start, self.end):
                with (self.root / path).open("a") as stream:
                    stream.write(f"# joint change {i}\n")
            git(self.root, "add", "src")
            git(self.root, "commit", "-qm", f"paired {i}")
        service.layout(self.root, confirm=True)
        git(self.root, "add", "arch.yml")
        self.original = rules_of(service.check(self.root))
        self.items = [dict(rule=rid, decision="Reviewed paths", reason="Verified calculation",
                           review_token=self.original[rid]["review_token"]) for rid in self.rules]

    def test_boundary_review_preserves_all_evidence_and_reopens_on_dependency_change(self):
        paths = [self.start] + [f"src/web/page{i}.py" for i in range(12)]
        for path in paths:
            write(self.root, path, "from adapters.middle import f\n" + "if f(): pass\n" * 10)
        # Multiple incoming edges make the adapter more stable than its dependency.
        # No rule may be signed off while that structural finding is active.
        conflicts = rules_of(service.check(self.root, scope="full"))
        self.assertEqual(conflicts["MET-01"]["status"], "warn")
        self.assertNotIn("review_token", conflicts["BND-01"])
        for path in paths[1:]:
            write(self.root, path, "flag = True\n" + "if flag: pass\n" * 10)
        git(self.root, "add", "src")
        result = service.check(self.root, scope="full")
        active = rules_of(result)["BND-01"]
        self.assertEqual(active["status"], "warn")
        self.assertEqual(len(active["evidence"]), len(paths))
        item = dict(rule="BND-01", decision="Checked presentation", reason="All branches render a value",
                    review_token=active["review_token"])
        with self.assertRaises(service.ServiceError):
            service.record_decisions(self.root, [dict(item, reason="")])
        service.record_decisions(self.root, [item], full_project=True)
        reviewed, text = reports.check(self.root, compact=True)
        rule = rules_of(reviewed)["BND-01"]
        self.assertEqual((rule["observed_status"], rule["review_state"]), ("warn", "reviewed"))
        self.assertEqual(rule["evidence"], active["evidence"])
        self.assertIn("reviewed: BND-01", text)
        write(self.root, self.middle, "from services.handler import g\ndef f(): return g() + 1\n")
        changed = service.check(self.root)
        self.assertEqual(rules_of(changed)["BND-01"]["status"], "warn")
        self.assertNotIn("BND-01", changed["standard"]["assessment"]["settled"])
        self.assertEqual(rules_of(service.check(self.root, scope="staged"))["BND-01"]["review_state"], "reviewed")
        with self.assertRaises(service.ServiceError):
            service.record_decisions(self.root, [item])

    def review(self):
        service.record_decisions(self.root, self.items)
        self.assert_status("info")

    def assert_status(self, status, scope="changed"):
        result, text = reports.check(self.root, scope=scope, compact=True, refresh_adr=False)
        for rid in self.rules:
            rule = rules_of(result)[rid]
            self.assertEqual(rule["status"], status, rule)
            self.assertEqual(rule.get("observed_status", status), "warn")
            for line in rule["evidence"]:
                self.assertIn(line, text)

    def test_intermediate_change_reopens_without_import_change(self):
        self.review()
        original = (self.root / self.middle).read_text()
        write(self.root, self.middle, original.replace("return g()", "return g() * 20"))
        self.assert_status("warn")
        with self.assertRaises(service.ServiceError):
            service.record_decisions(self.root, self.items)
        git(self.root, "add", self.middle)
        write(self.root, self.middle, original)
        self.assert_status("warn", "staged")
        self.assert_status("info")

    def test_unrelated_commit_does_not_reset_reviews(self):
        self.review()
        write(self.root, self.other, "value = 43\n")
        git(self.root, "add", self.other)
        git(self.root, "commit", "-qm", "unrelated change")
        self.assert_status("info", "full")
        write(self.root, "src/main/utility.py", "from main.other import value\n")
        self.assert_status("info")

    def test_non_displayed_parallel_path_also_invalidates_review(self):
        second = "src/adapters/second.py"
        write(self.root, second, "from services.handler import g\ndef other(): return g()\n")
        with (self.root / self.start).open("a") as out:
            out.write("from adapters.second import other\n")
        current = rules_of(service.check(self.root))
        self.assertNotIn(second, current["CMP-02"]["evidence"][0])
        for item in self.items:
            item["review_token"] = current[item["rule"]]["review_token"]
        self.review()
        write(self.root, second, "from services.handler import g\ndef other(): return g() + 1\n")
        self.assert_status("warn")

    def test_commit_of_reviewed_code_keeps_decision_but_new_joint_change_reopens(self):
        write(self.root, self.middle, "from services.handler import g\ndef f(): return g() + 2\n")
        current = rules_of(service.check(self.root))
        for item in self.items:
            item["review_token"] = current[item["rule"]]["review_token"]
        self.review()
        git(self.root, "add", self.middle)
        git(self.root, "commit", "-qm", "record reviewed code")
        self.assert_status("info")
        for name in (self.start, self.end):
            with (self.root / name).open("a") as stream:
                stream.write("# next change\n")
        git(self.root, "add", "src")
        git(self.root, "commit", "-qm", "new joint change")
        self.assert_status("warn")

    def test_damaged_archive_refuses_old_decisions_and_preserves_report(self):
        self.review()
        service.record_decision(self.root, "DEP-11", "x" * (history.PAGE_BYTES + 1))
        before = self.adr.read_bytes()
        archive = next(self.journal.parent.glob("archive/decisions/*.jsonl"))
        archive.write_bytes(archive.read_bytes() + b"\n")
        data, text = reports.check(self.root, scope="full", require_standard=True)
        self.assertFalse(data["passed"])
        self.assertEqual(self.adr.read_bytes(), before)
        self.assertIn("journal page checksum mismatch", text)
        self.assert_status("warn")

    def test_broken_adr_preserves_all_rules_and_fails_strict_check(self):
        bad = b"\xff\xfe"
        self.adr.write_bytes(bad)
        data, text = reports.check(self.root, scope="full", require_standard=True, refresh_adr=True)
        self.assertEqual(len(rules_of(data)), 52)
        self.assertFalse(data["passed"])
        self.assertIn("cannot update docs/adr/architecture-assessment.md", text)
        self.assertEqual(self.adr.read_bytes(), bad)
        for rid in self.rules:
            self.assertEqual(rules_of(data)[rid]["status"], "warn")
            self.assertIn(self.original[rid]["evidence"][0], text)

    def test_broken_decision_never_reuses_older_review(self):
        self.review()
        head = self.journal.read_bytes()
        for row in (b'{"rule":"CMP-02","decision":"reopen"', b'{"previous":4}',
                    b'{"fragment":3,"first":true}', b'{"fragment":"incomplete","first":false}',
                    b'{"rule":"CMP-02"}', b'[]'):
            with self.subTest(row=row), patch.object(history, "journal_head", return_value=head + row + b"\n"):
                data, text = reports.check(self.root, scope="full", require_standard=True)
                self.assertIn("cannot verify recorded decisions", text)
                self.assertFalse(data["passed"])
                for rid in self.rules:
                    self.assertEqual(rules_of(data)[rid]["status"], "warn")
                    self.assertNotIn("review_token", rules_of(data)[rid])
                with self.assertRaises(service.ServiceError):
                    service.record_decision(self.root, "CMP-02", "new note")
        self.assertEqual(self.journal.read_bytes(), head)

    def test_unexpected_failure_does_not_pass_strict_mode(self):
        with patch.object(service._assess, "run", side_effect=RuntimeError("analysis offline")):
            data, text = reports.check(self.root, require_standard=True)
        self.assertFalse(data["passed"])
        self.assertIn("analysis offline", text)
