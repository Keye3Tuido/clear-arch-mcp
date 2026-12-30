from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from cleararch.core.navigation import locate
from tests.test_core import make_symlink


class NavigationTests(TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_finds_definition_use_test_and_readme(self):
        source = "def renew_lease():\n    return True\n"
        self.write("app/leases.py", source)
        self.write("package/app/leases.py", source)
        self.write("app/queue.py", "# renew_lease\nrenew_lease()\n")
        self.write("tests/test_leases.py", "def test_renew_lease_when_active():\n    pass\n")
        self.write("README.md", "Run renew-lease.\n\n## renew-lease\n")
        self.write("app/unrelated.py", "def renew_lease_other():\n    pass\n")
        self.write("src/worker.go", "func refresh() {}\n")
        hits = locate(self.root, "renew-lease refresh")
        self.assertEqual([hit.split("  ", 1)[0] for hit in hits], [
            "app/leases.py:1",
            "app/queue.py:2",
            "tests/test_leases.py:1",
            "README.md:3",
            "src/worker.go:1",
        ])

    def test_skips_secrets_and_non_source_files(self):
        self.write("dev.yaml", "fetch_records: ignored\n")
        self.write("secrets/env.py", "fetch_records()\n")
        self.write("dev.config.ts", "fetch_records()\n")
        self.write(".private/local.py", "fetch_records()\n")
        self.assertEqual(locate(self.root, "fetch_records"), [])
        self.assertEqual(locate(self.root, "./*"), [])

    def test_skips_symlinks(self):
        with TemporaryDirectory() as outside:
            external = Path(outside) / "external.py"
            external.write_text("fetch_records()\n", encoding="utf-8")
            make_symlink(self.root / "external.py", external)
            make_symlink(self.root / "external-dir", outside, directory=True)
            self.assertEqual(locate(self.root, "fetch_records"), [])

    def test_returns_bounded_output(self):
        for index in range(32):
            self.write(f"src/use{index}.py", f"execute_job({index})" + " " + "x" * 400 + "\n")
        hits = locate(self.root, "execute_job execute-job")
        self.assertTrue(hits)
        self.assertEqual(len(hits), len(set(hits)))
        self.assertLessEqual(len("\n".join(hits)), 1200)
        self.assertTrue(all("execute_job" in hit and hit.endswith("…") for hit in hits))
