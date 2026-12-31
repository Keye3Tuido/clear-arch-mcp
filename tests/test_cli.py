"""CLI and pre-commit hook tests. The hook is exercised through real `git commit` runs."""
from __future__ import annotations

import io
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock

from cleararch import commands
from cleararch.adapters import cli
from cleararch.integrations import setup
from tests.test_core import ARCH_YML, ProjectCase, git, write

REPO = Path(__file__).resolve().parent.parent


def commit(root: Path, msg: str = "c") -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": str(REPO), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    return subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", msg], capture_output=True,
                          text=True, env=env)


class CliTest(ProjectCase):
    def test_mcp_launch_is_injected_and_lazy(self):
        launch = Mock(return_value=7)
        handler = commands.IntegrationCommands(launch)
        self.assertIsNone(handler.run(Mock(command="other", maintenance_handler=None), None))
        launch.assert_not_called()
        self.assertEqual(handler.run(Mock(command="mcp"), None), 7)
        launch.assert_called_once_with()

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(list(argv))
        finally:
            os.chdir(cwd)
        return code, out.getvalue(), err.getvalue()

    def test_missing_adapter_is_advisory(self):
        self.root = self.root / "rust"
        write(self.root, "src/main.rs", "fn main() {}")
        git(self.root, "init", "-q")
        for args in (("check",), ("context",), ("can-depend", "src/main.rs", "std")):
            code, text, err = self.run_cli(*args)
            self.assertEqual(code, 0, err)
            self.assertIn("Rust", text)
            self.assertIn("No reply means no adapter", text)

    def test_maintenance_dispatch_and_exit_codes(self):
        from unittest.mock import patch
        from cleararch.integrations import install, updates
        with patch.object(install, "status", return_value={"installed": True}):
            code, out, _ = self.run_cli("status")
            self.assertEqual(code, 0)
            self.assertIn('"installed": true', out)
        with patch.object(updates, "check", return_value={"status": "error"}) as check:
            code, out, _ = self.run_cli("update", "--check-only")
            self.assertEqual(code, 2)
            self.assertIn('"status": "error"', out)
            check.assert_called_once_with(force=True, apply=False)
        with patch.object(install, "install", side_effect=install.InstallError("cannot install")):
            code, _, err = self.run_cli("install", "--no-clients")
            self.assertEqual(code, 2)
            self.assertIn("cannot install", err)

    def test_check_exit_codes_and_agent_format(self):
        self.assertEqual(self.run_cli("check")[0], 0)
        write(self.root, "src/core/entities/order.toy", "class Order\nuse src/web/controller.toy\n")
        code, out, _ = self.run_cli("check", "--format", "agent")
        self.assertEqual(code, 1)
        first, second = out.splitlines()[:2]
        self.assertEqual(first, "FAILED: 1 blocking, 0 warnings")
        self.assertTrue(second.startswith("DEP-01 src/core/entities/order.toy:2 "), out)

    def test_json_and_agent_share_blocker_guidance(self):
        write(self.root, "src/core/entities/order.toy", "class Order\nuse src/web/controller.toy\n")
        for fmt in ("agent", "json"):
            code, out, _ = self.run_cli("check", "--format", fmt)
            self.assertEqual(code, 1)
            self.assertIn("ask the user", out)
            self.assertIn("recheck", out)

    def test_text_format_summary(self):
        code, out, _ = self.run_cli("check", "--scope", "full", "--include", "deps,cycles,metrics")
        self.assertEqual(code, 0)
        self.assertIn("cleararch passed", out)
        self.assertIn("component", out)

    def test_baseline_debt_visible_with_clean_worktree(self):
        path = "src/core/entities/order.toy"
        write(self.root, path, "class Order\nuse src/web/controller.toy\n")
        self.assertEqual(self.run_cli("baseline")[0], 0)
        git(self.root, "add", "-A", "-f", ".")
        git(self.root, "commit", "-qm", "existing debt")
        for fmt in ("text", "agent"):
            code, out, _ = self.run_cli("check", "--format", fmt)
            self.assertEqual(code, 0)
            self.assertIn("baseline: DEP-01 " + path + ":2", out)
            self.assertIn("standard: NOT met", out)
            self.assertIn("Non-blocking", out)
            self.assertNotIn("Action required", out)
        self.assertEqual(self.run_cli("check", "--require-standard")[0], 1)

    def test_can_depend(self):
        code, out, _ = self.run_cli("can-depend", "src/core/usecases/place.toy",
                                    "src/core/entities/order.toy", "sqlite3")
        self.assertEqual(code, 1)
        self.assertIn("src/core/entities/order.toy: allowed", out.replace(os.sep, "/"))
        self.assertIn("sqlite3: denied by DEP-05", out)

    def test_standard_failure_matches_exit_status_in_every_format(self):
        for fmt, marker in (("text", "cleararch FAILED"), ("agent", "FAILED:"), ("json", '"passed": false')):
            code, out, _ = self.run_cli("check", "--require-standard", "--format", fmt)
            self.assertEqual(code, 1)
            self.assertIn(marker, out)
            self.assertNotIn("cleararch passed", out)

    def test_dependency_fallback_is_visible_in_all_formats(self):
        from unittest.mock import patch
        from cleararch.core import service
        host = service.ports.plugins()
        with patch.object(host, "resolve", side_effect=service.ports.PluginError("missing resolver")):
            for fmt in ("text", "agent", "json"):
                code, out, _ = self.run_cli("can-depend", "--format", fmt, "src/web/controller.toy", "library")
                self.assertEqual(code, 0)
                self.assertIn("missing resolver", out)

    def test_errors_exit_2(self):
        (self.root / "arch.yml").write_text("version: 2\nlayers: [a]\n")
        code, _, err = self.run_cli("check")
        self.assertEqual(code, 2)
        self.assertIn("version must be 1", err)
        code, _, err = self.run_cli("check", "x.toy")
        self.assertEqual(code, 2)

    def test_finds_root_from_subdirectory(self):
        cwd = os.getcwd()
        os.chdir(self.root / "src" / "web")
        try:
            with redirect_stdout(io.StringIO()) as out:
                code = cli.main(["context", "controller.toy", "--format", "json"])
        finally:
            os.chdir(cwd)
        self.assertEqual(code, 0)
        self.assertIn('"component": "web"', out.getvalue())


class HookTest(ProjectCase):
    def setup_project(self):
        lines = setup.run(self.root)
        self.assertTrue(any("Installed pre-commit hook" in l for l in lines), lines)

    def test_hook_blocks_new_violation_and_allows_clean_commit(self):
        self.setup_project()
        git(self.root, "add", "-A")
        self.assertEqual(commit(self.root).returncode, 0)

        write(self.root, "src/core/entities/order.toy", "class Order\nuse src/web/controller.toy\n")
        git(self.root, "add", "-A")
        blocked = commit(self.root)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("DEP-01 src/core/entities/order.toy:2", blocked.stdout + blocked.stderr)

        write(self.root, "src/core/entities/order.toy", "class Order\nclass LineItem\n")
        git(self.root, "add", "-A")
        ok = commit(self.root)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

    def test_hook_checks_index_not_work_tree(self):
        self.setup_project()
        git(self.root, "add", "-A")
        commit(self.root)
        # Stage a violation, then clean the work tree: the staged content must still be blocked.
        write(self.root, "src/core/entities/order.toy", "class Order\nuse src/web/controller.toy\n")
        git(self.root, "add", "-A")
        write(self.root, "src/core/entities/order.toy", "class Order\n")
        blocked = commit(self.root)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("DEP-01 src/core/entities/order.toy:2", blocked.stdout + blocked.stderr)
        # The reverse: clean index, dirty work tree must pass.
        write(self.root, "src/core/entities/order.toy", "class Order\nclass Line\n")
        git(self.root, "add", "-A")
        write(self.root, "src/core/entities/order.toy", "use src/web/controller.toy\n")
        ok = commit(self.root)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

    def test_hook_blocks_new_cycle(self):
        self.setup_project()
        git(self.root, "add", "-A")
        commit(self.root)
        write(self.root, "src/web/x/a.toy", "use src/web/y/b.toy\n")
        write(self.root, "src/web/y/b.toy", "use src/web/x/a.toy\n")
        git(self.root, "add", "-A")
        blocked = commit(self.root)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("DEP-02", blocked.stdout + blocked.stderr)

    def test_hook_ignores_unstaged_only_changes(self):
        self.setup_project()
        git(self.root, "add", "-A")
        commit(self.root)
        write(self.root, "README.txt", "x\n")
        write(self.root, "src/core/entities/order.toy", "use src/web/controller.toy\n")  # not staged
        git(self.root, "add", "README.txt")
        self.assertEqual(commit(self.root).returncode, 0)

    def test_project_in_subdirectory(self):
        sub = self.root / "svc"
        sub.mkdir()
        for p in ["arch.yml", "src"]:
            (self.root / p).rename(sub / p)
        git(self.root, "add", "-A")
        commit(self.root)
        setup.run(sub)
        write(sub, "src/core/entities/order.toy", "use src/web/controller.toy\n")
        git(self.root, "add", "-A")
        blocked = commit(self.root)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("DEP-01 src/core/entities/order.toy", blocked.stdout + blocked.stderr)

    def test_hook_reports_missing_cleararch(self):
        self.setup_project()
        git(self.root, "add", "-A")
        env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp"),
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        hook = (self.root / ".git" / "hooks" / "pre-commit").read_text()
        # Point the fallback interpreter at one that cannot import cleararch.
        (self.root / ".git" / "hooks" / "pre-commit").write_text(hook.replace(sys.executable, "/usr/bin/false"))
        r = subprocess.run(["git", "-C", str(self.root), "commit", "-q", "-m", "x"], capture_output=True, text=True, env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("cleararch: not found", r.stderr)

    def test_does_not_overwrite_foreign_hook(self):
        hook = self.root / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho mine\n")
        with self.assertRaises(setup.SetupError):
            setup.install_hook(self.root)
        self.assertEqual(hook.read_text(), "#!/bin/sh\necho mine\n")

    def test_hook_manager_left_alone(self):
        git(self.root, "config", "core.hooksPath", ".husky")
        msg = setup.install_hook(self.root)
        self.assertIn("core.hooksPath", msg)
        self.assertFalse((self.root / ".husky" / "pre-commit").exists())

    def test_agents_md_idempotent_and_preserves_content(self):
        (self.root / "AGENTS.md").write_text("# Team notes\n\nKeep this.\n")
        setup.write_agents_md(self.root)
        first = (self.root / "AGENTS.md").read_text()
        self.assertIn("Keep this.", first)
        self.assertIn("recheck", first)
        self.assertIn("ask the user", first)
        self.assertIn("without waiting", first)
        self.assertIn("By default, track `arch.yml` and `.cleararch/` in Git", first)
        self.assertIn(".cleararch/arch.lock", first)
        self.assertIn("`entities` -> `usecases`", first)
        self.assertIn("up to date", setup.write_agents_md(self.root))
        write(self.root, "arch.yml", ARCH_YML.replace("[entities, usecases, adapters, main]",
                                                      "[entities, usecases, adapters, frameworks, main]"))
        self.assertIn("Updated", setup.write_agents_md(self.root))
        text = (self.root / "AGENTS.md").read_text()
        self.assertEqual(text.count(setup.BEGIN), 1)
        self.assertIn("`frameworks`", text)


class ModuleEntryTest(ProjectCase):
    def test_python_dash_m(self):
        proc = subprocess.run([sys.executable, "-m", "cleararch", "check", "--root", str(self.root)],
                              capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(REPO)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("cleararch passed", proc.stdout)
