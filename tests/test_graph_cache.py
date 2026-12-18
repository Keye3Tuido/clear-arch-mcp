import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cleararch.infra import plugins


class PythonGraphCacheTests(unittest.TestCase):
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
