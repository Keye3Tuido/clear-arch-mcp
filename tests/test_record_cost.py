import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cleararch.core import assess, history
from tests.test_core import make_symlink


class DecisionIndexTests(unittest.TestCase):
    def test_reuses_index_for_miss_and_invalidates_on_archive_edit(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / assess.DECISIONS
            cache = root / "cache.json.gz"
            evidence = root / "evidence.txt"
            evidence.write_text("reviewed", encoding="utf-8")
            old = assess.decision_entry(root, "OLD", "reviewed", "", "", [evidence.name])
            filler = {"rule": "NEW", "decision": "x" * 1000}
            with mock.patch.object(history, "_index_path", return_value=cache):
                history.append(path, [old, *[filler] * 200])
                head = history.journal_head(path)
                self.assertEqual(assess._decision_summary(root, root, {"OLD": [evidence.name]})[1], ["OLD"])
                self.assertTrue(cache.is_file())
                history._DECISION_INDEX_CACHE.pop(cache)
                with mock.patch.object(history, "newest", side_effect=AssertionError("journal scan")):
                    index = history.decision_index(path, head, write=False)
                    self.assertNotIn("MISSING", index)

                page = sorted(path.parent.glob("archive/decisions/*.jsonl"))[0]
                page.write_bytes(page.read_bytes().replace(b'"decision":"x', b'"decision":"y', 1))
                with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                    history.decision_index(path, head, write=False)

    def test_rebuilds_corrupt_cache_after_head_change(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / assess.DECISIONS
            cache = root / "cache.json.gz"
            with mock.patch.object(history, "_index_path", return_value=cache):
                first = {"rule": "A", "decision": "yes", "files": {"one": None}}
                second = {"rule": "B", "decision": "yes", "files": {"two": None}}
                assess.append_decisions(root, [first])
                cache.write_bytes(b"broken")
                history._DECISION_INDEX_CACHE.pop(cache)
                head = history.append(path, [second])
                index = history.decision_index(path, head, write=True)
                self.assertEqual(set(index), {"A", "B"})
                self.assertEqual(list(history.newest(path)), [second, first])

    def test_missing_unrelated_page_does_not_break_the_journal(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / assess.DECISIONS
            archive = path.parent / "archive" / "decisions"
            archive.mkdir(parents=True)
            make_symlink(archive / "orphan.jsonl", "missing")
            entry = {"rule": "A", "decision": "yes", "files": {"one": "hash"}}
            assess.append_decisions(Path(folder), [entry])
            index = history.decision_index(path, history.journal_head(path), write=True)
            self.assertIn("A", index)
