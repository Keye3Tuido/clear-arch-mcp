"""Port overrides and filesystem behavior used by project state."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from cleararch.core import baseline, extraction, ports
from cleararch.core.config import Config
from cleararch.core.graph import Graph
from cleararch.infra import storage
from cleararch.integrations import updates


class ExtractionTest(unittest.TestCase):
    def test_preflight_and_build_follow_the_same_partition(self):
        host = Mock(spec=ports.Plugins)
        first, chosen = Mock(), Mock()
        first.name, chosen.name = "first", "chosen"
        host.select.return_value = [first, chosen]
        host.partition.return_value = {"first": [], "chosen": ["src.py"]}
        host.extract.return_value = Graph()
        host.checks.return_value = []
        token = ports.configure(replace(ports.current(), plugins=host))
        self.addCleanup(ports.reset, token)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src.py").touch()
            cfg = Config(root, [], [])
            extraction.resolve(root, cfg, "src.py", ["target"])
            graph, _ = extraction.build(root, cfg, ["src.py"])
            self.assertEqual([n["file"] for n in graph.notes], ["src.py"])
            self.assertIn("chosen omitted", graph.notes[0]["message"])
            host.resolve.assert_called_once_with(chosen, root, "src.py", ["target"])
            host.extract.assert_any_call(chosen, root, ["src.py"])
            host.extract.assert_any_call(first, root, [])


class StorageTest(unittest.TestCase):
    def test_update_home_uses_active_storage(self):
        fake = Mock(spec=ports.Storage)
        fake.default_home.return_value = Path("isolated")
        token = ports.configure(replace(ports.current(), storage=fake))
        self.addCleanup(ports.reset, token)
        self.assertEqual(updates.default_home(), Path("isolated"))

    def test_failed_replace_keeps_old_data_and_removes_temp_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "nested" / "state"
            storage.atomic_write(path, "原始内容")
            with patch.object(storage.os, "replace", side_effect=OSError("rename failed")):
                with self.assertRaisesRegex(OSError, "rename failed"):
                    storage.atomic_write(path, b"replacement")
            self.assertEqual(storage.text(path), "原始内容")
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_source_is_bounded_and_stays_inside_the_project(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "project"
            root.mkdir()
            (root / "visible.py").write_bytes(b"abcd")
            (root.parent / "other.py").write_bytes(b"efgh")
            self.assertEqual(storage.source(root, Path("visible.py"), 4), b"abcd")
            self.assertEqual(storage.source(root, Path("visible.py"), 3), b"")
            self.assertEqual(storage.source(root, Path("../other.py"), 4), b"")
            self.assertEqual(storage.source(root, root.parent / "other.py", 4), b"")

    def test_byte_stream_preserves_line_endings(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "log"
            payload = b"first\r\nsecond\nlast"
            storage.atomic_write(path, payload)
            self.assertEqual(storage.binary(path), payload)
            self.assertEqual(list(storage.lines(path)), [b"first\r\n", b"second\n", b"last"])

    def test_storage_override_is_local_to_worker_and_can_be_reset(self):
        original = ports.current()
        fake = Mock(spec=ports.Storage)

        def save_in_worker(root):
            token = ports.configure(replace(original, storage=fake))
            try:
                baseline.save(root, ["example"])
            finally:
                ports.reset(token)

        with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(max_workers=1) as pool:
            root = Path(folder)
            pool.submit(save_in_worker, root).result()
            fake.atomic_write.assert_called_once()
            self.assertFalse((root / baseline.BASELINE_PATH).exists())
            self.assertIs(pool.submit(ports.current).result(), original)
            self.assertIs(ports.current(), original)
            baseline.save(root, ["示例"])
            self.assertEqual(baseline.load(root), {"示例"})
