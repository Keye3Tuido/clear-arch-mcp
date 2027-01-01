import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cleararch.infra import plugins


class PythonGraphCacheTests(unittest.TestCase):
    def test_broken_updates_are_never_cached(self):
        plugin = plugins.load_plugin(plugins.BUNDLED_PYTHON)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = ["a.py", "b.py"]
            valid = ["digest", [], {"files": ["a.py"]}]
            for updates in (None, {}, {"a.py": []}, {"a.py": valid, "b.py": [None, {}, None]},
                            {"a.py": valid, "b.py": valid},
                            {"a.py": valid, "b.py": ["digest", [None], {"files": ["b.py"]}]}):
                with self.subTest(updates=updates), patch.object(
                        plugins, "_run", return_value={"python_cache_updates": updates}):
                    with self.assertRaises(plugins.PluginError):
                        plugins.extract(plugin, root, files)
            self.assertFalse(plugins._FRAGMENTS.snapshot(
                plugins._cache_namespace(plugin, str(root.resolve())), files))

    def test_invalid_document_batch_does_not_cache_partial_results(self):
        plugin = plugins.load_plugin(plugins.BUNDLED / "arch4docs")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            files = ["a.md", "b.md"]
            digest = plugins.sha256(b"a").hexdigest()
            header = {"file": "a.md", "line": 1, "kind": "doc.file", "detail": {"hash": digest, "lines": 1}}
            valid = [digest, 1, {"files": ["a.md"], "facts": [header]}]
            foreign = {"file": "a.md", "kind": "doc.file", "detail": {}}
            for bad in (None, valid, ["digest", True, {"files": ["b.md"]}],
                        ["digest", 1, {"files": ["b.md"], "facts": [foreign]}]):
                response = {"arch4docs_cache_updates": {"a.md": valid, "b.md": bad}}
                with self.subTest(bad=bad), patch.object(plugins, "_run", return_value=response):
                    with self.assertRaises(plugins.PluginError):
                        plugins.extract(plugin, root, files)
                self.assertFalse(plugins._FRAGMENTS.snapshot(
                    plugins._cache_namespace(plugin, str(root)), files))

    def test_document_ranges_are_validated_before_caching_and_preview(self):
        plugin = plugins.load_plugin(plugins.BUNDLED / "arch4docs")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            raw = b"one\ntwo\n"
            (root / "a.md").write_bytes(raw)
            digest = plugins.sha256(raw).hexdigest()
            header = {"file": "a.md", "line": 1, "kind": "doc.file", "detail": {"hash": digest, "lines": 2}}
            unit = {"file": "a.md", "line": 1, "kind": "doc.unit", "detail": {"type": "paragraph", "end": 2}}
            future = {"file": "a.md", "line": 2, "kind": "doc.future", "detail": {"unknown": 1}}
            for facts in ([], [unit], [header, header], [header, unit, unit],
                          [header, dict(unit, detail={"type": "literal", "end": 2, "short_git_refs": [3]})],
                          [dict(header, detail={"lines": 2, "hash": "wrong"})],
                          [header, dict(unit, line=0)], [header, dict(unit, detail={"type": "paragraph", "end": 888})],
                          [header, dict(unit, detail={"type": "paragraph", "end": True})], [header, dict(future, line=3)]):
                payload = {"files": ["a.md"], "facts": facts}
                updates = {"arch4docs_cache_updates": {"a.md": [digest, len(raw), payload]}}
                with self.subTest(facts=facts), patch.object(plugins, "_FRAGMENTS", plugins._FragmentCache()):
                    with patch.object(plugins, "_run", return_value=updates), self.assertRaises(plugins.PluginError):
                        plugins.extract(plugin, root, ["a.md"])
                    self.assertFalse(plugins._FRAGMENTS._entries)
                    with patch.object(plugins, "_run", return_value={"api": 1, **payload}), self.assertRaises(
                            plugins.PluginError):
                        plugins.document_preview(root, "a.md", raw)
                    self.assertEqual((root / "a.md").read_bytes(), raw)
            inflated = dict(header, detail={"hash": digest, "lines": 888})
            with patch.object(plugins, "_run", return_value={"api": 1, "files": ["a.md"], "facts": [inflated]}):
                with self.assertRaises(plugins.PluginError):
                    plugins.document_preview(root, "a.md", raw)
            response = {"api": 1, "files": ["a.md"], "facts": [header, unit, future]}
            with patch.object(plugins, "_run", return_value=response):
                self.assertEqual(plugins.document_preview(root, "a.md", raw).facts[-1], future)

    def test_nested_imports_are_scoped_to_the_importer_and_rechecked(self):
        plugin = plugins.load_plugin(plugins.BUNDLED_PYTHON)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = [f"{name}/scripts/pkg/sub/main.py" for name in ("one", "two", "three")]
            for f in files:
                src = root / f
                src.parent.mkdir(parents=True)
                src.write_text("import helper\n")
                (src.parent / "__init__.py").touch()
                (src.parent.parent / "__init__.py").touch()
            for name in ("one", "two"):
                (root / name / "scripts/helper.py").touch()
            graph = plugins.extract(plugin, root, files)
            self.assertEqual([(d.src, d.dst) for d in graph.deps],
                             [(files[0], "one/scripts/helper.py"), (files[1], "two/scripts/helper.py")])
            self.assertEqual([e.src for e in graph.external], [files[2]])
            (root / "one/scripts/helper.py").unlink()
            (root / "three/scripts/helper.py").touch()
            again = plugins.extract(plugin, root, files)
            self.assertEqual([d.dst for d in again.deps], ["two/scripts/helper.py", "three/scripts/helper.py"])
            self.assertEqual([e.src for e in again.external], [files[0]])

    def test_reuses_fragments_and_rechecks_resolution_outside_selection(self):
        plugin = plugins.load_plugin(plugins.BUNDLED_PYTHON)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a.py").write_text("import dep\n")
            (root / "b.py").write_text("import a\n")
            (root / "src").mkdir()
            (root / "src/dep.py").touch()
            updates = []
            run = plugins._run

            def capture(*args):
                response = run(*args)
                updates.append(set(response["python_cache_updates"]))
                return response

            with patch.object(plugins, "_run", capture):
                first = plugins.extract(plugin, root, ["a.py", "b.py"])
                self.assertEqual([d.dst for d in first.deps], ["src/dep.py", "a.py"])
                again = plugins.extract(plugin, root, ["a.py", "b.py"])
                self.assertEqual(again, first)

                (root / "dep.py").touch()
                changed = plugins.extract(plugin, root, ["a.py", "b.py"])
                self.assertEqual([d.dst for d in changed.deps], ["dep.py", "a.py"])

                (root / "a.py").write_text("import missing\n")
                changed = plugins.extract(plugin, root, ["a.py"])
                self.assertEqual([e.name for e in changed.external], ["missing"])
                self.assertEqual(changed.files, {"a.py"})
                (root / "missing.py").touch()
                changed = plugins.extract(plugin, root, ["a.py"])
                self.assertEqual([d.dst for d in changed.deps], ["missing.py"])
                self.assertEqual(updates, [{"a.py", "b.py"}, set(), {"a.py"}, {"a.py"}, {"a.py"}])
