"""arch.yml is created, refreshed and confirmed without any human command."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from cleararch.core import autoconfig, config, configstore, service
from cleararch.core.yamlsubset import loads as config_loads
from tests.test_core import git


class InferTest(unittest.TestCase):
    def test_layer_hints_do_not_exclude_sources(self):
        comps, ignore = autoconfig.infer([
            "include/app/Contracts/a.h", "include/app/Service/b.h", "include/app/Misc/c.h",
            "src/Platform/p.cpp", "src/MetaGameView/v.cpp", "src/Feature/f.cpp",
            "platform/mac/m.mm", "tests/t.cpp", "third_party/x/y.c"])
        got = {c["path"]: c["layer"] for c in comps}
        self.assertEqual(got["include/app/Contracts"], "entities")
        self.assertEqual(got["include/app/Service"], "usecases")
        self.assertEqual(got["include/app/Misc"], "unclassified")
        self.assertEqual(got["src/Platform"], "frameworks")
        self.assertEqual(got["src/MetaGameView"], "frameworks")
        self.assertEqual(got["platform"], "frameworks")
        self.assertEqual(ignore, [])
        self.assertIn("third_party/x", got)
        self.assertIn("tests", got)  # test code is not guessed from names; the agent marks it

    def test_refresh_legacy_source_ignores_once(self):
        files = ["src/external/InAppPurchase/iap_controller.cpp", "src/domain/model.cpp",
                 "tools/run.py", "src/vendor/a.h", ".feature/handler.py", "docs/manual.py"]
        data = autoconfig.generate([files[1]])
        data.update(confirmed=True, ignore=["src/external/**", "tools/**", "src/vendor/**",
                                            ".feature/**", "docs/manual.py", "**/fixtures/**"])
        new, notes = autoconfig.refresh(data, files)
        self.assertEqual(new["ignore"], ["docs/manual.py", "**/fixtures/**"])
        self.assertEqual(sum("removed legacy ignore" in n for n in notes), 4)
        cfg = config.parse(new, Path("/x"))
        for f in files[:-1]:
            self.assertIsNotNone(cfg.component_of(f), f)
        self.assertEqual(cfg.component_of(files[0]).layer, "unclassified")
        self.assertEqual(autoconfig.refresh(new, files), (new, []))
        data["auto"] = False
        self.assertEqual(autoconfig.refresh(data, files), (data, []))

    def test_non_git_project_uses_source_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "CMakeLists.txt").write_text("")
            paths = ["build/a.cpp", "target/b.cpp", "src/vendor/c.cpp", ".feature/d.cpp", "dist/e.cpp"]
            for path in paths + [".cleararch/plugins/demo/plugin.py", "env/lib/tool.py"]:
                (root / path).parent.mkdir(parents=True)
                (root / path).write_text("")
            (root / "env/pyvenv.cfg").write_text("home = /usr/bin")
            self.assertEqual(sorted(service.source_files(root)), sorted(paths))
            service.context(root)
            cfg = service._load(root)
            for path in paths:
                self.assertIsNotNone(cfg.component_of(path), path)

    def test_dump_round_trips(self):
        data = autoconfig.generate(["src/domain/a.py", "src/web/b.py"])
        cfg = config.parse(config_loads(autoconfig.dump(data)), Path("/x"))
        self.assertTrue(cfg.auto)
        self.assertFalse(cfg.confirmed)


class AutoProjectCase(unittest.TestCase):
    def setUp(self):
        self._env = os.environ.pop("CLEARARCH_PLUGIN_PATH", None)
        self._new_project()

    def _new_project(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for rel, text in {"src/domain/order.py": "from web import page\n", "src/domain/__init__.py": "",
                          "src/web/page.py": "x = 1\n", "src/web/__init__.py": ""}.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text)
        git(self.root, "init", "-q")
        self.commit()

    def commit(self):
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "c", "--allow-empty")

    def tearDown(self):
        if self._env is not None:
            os.environ["CLEARARCH_PLUGIN_PATH"] = self._env

    def _confirmed(self):
        service.check(self.root, scope="full")
        self.commit()
        service.layout(self.root, confirm=True)
        self.commit()


class AutoProjectTest(AutoProjectCase):
    def test_first_call_creates_config_and_baseline(self):
        r = service.check(self.root / "src", scope="full")  # any directory inside the project
        self.assertTrue((self.root / "arch.yml").is_file())
        self.assertTrue((self.root / ".cleararch" / "baseline.json").is_file())
        self.assertTrue(any("created arch.yml" in n for n in r["notes"]))
        self.assertEqual(r["blocking"], [])  # existing problem is in the baseline
        self.assertEqual(r["baseline_hits"], 1)

    def test_new_violation_warns_until_confirmed_then_blocks(self):
        service.check(self.root, scope="full")
        (self.root / "src/domain/more.py").write_text("from web import page\n")
        r = service.check(self.root, scope="full")
        self.assertEqual([w["rule"] for w in r["warnings"] if w["rule"] == "DEP-01"], ["DEP-01"])
        self.assertEqual(r["blocking"], [])
        self.commit()  # committed while only a warning
        service.layout(self.root, confirm=True)
        r = service.check(self.root, scope="full")
        # Added after arch.yml was created, so confirming does not accept it.
        self.assertEqual([(v["rule"], v["file"]) for v in r["blocking"]], [("DEP-01", "src/domain/more.py")])

    def test_layout_cannot_baseline_uncommitted_violation(self):
        service.check(self.root, scope="full")
        (self.root / "src/domain/sneaky.py").write_text("from web import page\n")  # agent's new, uncommitted
        service.layout(self.root, [{"component": "src-web", "layer": "frameworks"}], confirm=True)
        r = service.check(self.root, scope="full")
        self.assertEqual([(v["rule"], v["file"]) for v in r["blocking"]], [("DEP-01", "src/domain/sneaky.py")])
        self.assertTrue((self.root / ".cleararch" / "layout-log.jsonl").is_file())

    def test_root_file_does_not_swallow_new_directories(self):
        (self.root / "setup.py").write_text("x = 1\n")
        service.context(self.root)
        (self.root / "src/infra").mkdir()
        (self.root / "src/infra/db.py").write_text("x = 1\n")
        r = service.context(self.root, ["src/infra/db.py"])
        self.assertEqual(r["paths"][0]["component"], "src-infra")
        self.assertEqual(service.context(self.root, ["setup.py"])["paths"][0]["component"], "root")

    def test_nested_test_dirs_are_ignored(self):
        (self.root / "src/domain/tests").mkdir()
        (self.root / "src/domain/tests/test_a.py").write_text("x = 1\n")
        service.check(self.root, scope="full")
        (self.root / "src/domain/tests/test_b.py").write_text("x = 1\n")
        r = service.check(self.root, scope="full")
        self.assertEqual([v for v in r["blocking"] if v["rule"] == "STR-04"], [])

    def test_new_layer_is_inserted_in_order(self):
        data = autoconfig.generate(["src/web/a.py"])
        self.assertEqual(data["layers"], ["frameworks", "unclassified"])
        new, _ = autoconfig.refresh(data, ["src/web/a.py", "src/domain/b.py"])
        self.assertEqual(new["layers"], ["entities", "frameworks", "unclassified"])
        self.assertIn("entities", new["forbidden"])
        self.assertEqual(autoconfig.insert_layer(["hal", "frameworks"], "entities"), ["hal", "entities", "frameworks"])

    def test_parent_arch_yml_outside_repo_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            parent = Path(d).resolve()
            (parent / "arch.yml").write_text("version: 1\nlayers: [x]\n")
            repo = parent / "proj"
            (repo / "src/domain").mkdir(parents=True)
            (repo / "src/domain/a.py").write_text("x = 1\n")
            git(repo, "init", "-q")
            service.context(repo / "src")
            self.assertTrue((repo / "arch.yml").is_file())

    def test_staged_check_uses_refreshed_layout(self):
        service.check(self.root, scope="full")
        self.commit()
        (self.root / "src/feature").mkdir()
        (self.root / "src/feature/f.py").write_text("x = 1\n")
        git(self.root, "add", "src/feature/f.py")  # arch.yml not staged
        r = service.check(self.root, scope="staged")
        self.assertEqual([v for v in r["blocking"] if v["rule"] == "STR-04"], [])
        self.assertTrue(any("stage it" in n for n in r["notes"]), r["notes"])

    def test_confirmed_layout_adds_new_components_unclassified(self):
        service.check(self.root, scope="full")
        self.commit()
        service.layout(self.root, confirm=True)
        (self.root / "src/core").mkdir()
        (self.root / "src/core/k.py").write_text("x = 1\n")
        service.context(self.root)
        self.assertEqual(configstore.load(self.root).by_name("src-core").layer, "unclassified")

    def test_cycle_closed_in_uncommitted_file_is_not_baselined(self):
        (self.root / "src/web/page.py").write_text("x = 1\n")
        (self.root / "src/a").mkdir()
        (self.root / "src/b").mkdir()
        (self.root / "src/a/x.py").write_text("from b import y\n")
        (self.root / "src/b/y.py").write_text("x = 1\n")
        service.context(self.root)
        self.commit()
        (self.root / "src/b/y.py").write_text("from a import x\n")  # closes the cycle, uncommitted
        service.layout(self.root, confirm=True)
        r = service.check(self.root, scope="full")
        self.assertIn("DEP-02", {v["rule"] for v in r["blocking"]})

    def test_retired_component_keeps_reviewed_layer(self):
        service.context(self.root)
        service.layout(self.root, [{"component": "src-web", "layer": "adapters"}])
        (self.root / "src/web/page.py").unlink()
        (self.root / "src/web/__init__.py").unlink()
        service.context(self.root)
        self.assertIsNone(configstore.load(self.root).by_name("src-web"))
        (self.root / "src/web/page.py").write_text("x = 1\n")
        service.context(self.root)
        self.assertEqual(configstore.load(self.root).by_name("src-web").layer, "adapters")

    def test_superproject_with_only_submodules(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d).resolve()
            sub = base / "lib"
            (sub / "src/domain").mkdir(parents=True)
            (sub / "src/domain/a.py").write_text("x = 1\n")
            git(sub, "init", "-q"); git(sub, "add", "-A"); git(sub, "commit", "-qm", "s")
            top = base / "top"
            top.mkdir()
            git(top, "init", "-q")
            git(top, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "Libraries/code")
            with self.assertRaisesRegex(service.ServiceError, "submodules.*Libraries/code"):
                service.check(top)
            self.assertFalse((top / "arch.yml").exists())

    def test_relative_paths_follow_the_given_directory(self):
        service.check(self.root, scope="full")
        r = service.check(self.root / "src", scope="files", files=["domain/order.py"])
        self.assertEqual(r["files_checked"], 1)
        r = service.context(self.root / "src", ["domain/order.py"])
        self.assertEqual(r["paths"][0]["path"], "src/domain/order.py")

    def test_non_git_project_gets_initial_baseline(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            (root / "pyproject.toml").write_text("")
            for rel, text in {"src/domain/a.py": "from web import b\n", "src/web/b.py": "x = 1\n"}.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text)
            r = service.check(root, scope="full")
            self.assertEqual((r["blocking"], r["warnings"]), ([], []))
            self.assertEqual(r["baseline_hits"], 1)

    def test_unicode_directory_names(self):
        comps, _ = autoconfig.infer(["src/订单/a.py", "src/支付/b.py"])
        self.assertEqual(sorted(c["name"] for c in comps), ["src-支付", "src-订单"])
        cfg = config.parse(config_loads(autoconfig.dump(autoconfig.generate(["src/订单/a.py"]))), Path("/x"))
        self.assertTrue(cfg.components)

    def test_layer_change_cannot_hide_uncommitted_violation(self):
        service.check(self.root, scope="full")
        self.commit()
        service.layout(self.root, confirm=True)
        (self.root / "src/domain/new.py").write_text("from web import page\n")
        with self.assertRaisesRegex(service.ServiceError, "would hide problems"):
            service.layout(self.root, [{"component": "src-domain", "layer": "frameworks"}])
        self.assertEqual(configstore.load(self.root).by_name("src-domain").layer, "entities")

    def test_can_depend_target_relative_to_given_directory(self):
        service.check(self.root, scope="full")
        r = service.can_depend(self.root / "src", "web/page.py", ["domain/order.py"])
        self.assertEqual(r["results"][0]["target"], "domain/order.py")
        self.assertTrue(r["results"][0]["allowed"], r)

    def test_double_star_ignore_matches_root_level(self):
        cfg = config.parse(config_loads("version: 1\nlayers: [a]\nignore: [\"**/generated/**\"]\n"), Path("/x"))
        self.assertTrue(cfg.is_ignored("generated/x.py"))
        self.assertTrue(cfg.is_ignored("src/generated/x.py"))

    def test_public_change_cannot_hide_uncommitted_violation(self):
        # web (outer) may depend on domain (inner), but only through domain's public entry.
        (self.root / "src/domain/internal").mkdir()
        (self.root / "src/domain/internal/x.py").write_text("x = 1\n")
        service.context(self.root)
        service.layout(self.root, [{"component": "src-domain", "public": ["src/domain/order.py"]}])
        self.commit()
        (self.root / "src/web/use.py").write_text("from domain.internal import x\n")
        r = service.check(self.root, scope="full")
        self.assertIn("DEP-08", {v["rule"] for v in r["warnings"] + r["blocking"]})
        with self.assertRaisesRegex(service.ServiceError, "would hide problems"):
            service.layout(self.root, [{"component": "src-domain", "public": []}])

    def test_refresh_respects_glob_ignores(self):
        service.context(self.root)
        text = (self.root / "arch.yml").read_text().replace("\nauto: true\n", '\nauto: true\nignore: ["**/generated/**"]\n', 1)
        (self.root / "arch.yml").write_text(text)
        (self.root / "src/generated").mkdir()
        (self.root / "src/generated/g.py").write_text("x = 1\n")
        r = service.context(self.root)
        self.assertFalse(any("generated" in n for n in r["notes"]), r["notes"])

    def test_project_can_ignore_cleararch_state(self):
        (self.root / ".gitignore").write_text("/.cleararch/\n")
        service.context(self.root)
        self.assertTrue((self.root / ".cleararch/state.json").is_file())
        git(self.root, "check-ignore", "-q", ".cleararch/state.json")

    def test_project_state_is_tracked_by_default_without_runtime_lock(self):
        service.context(self.root)
        (self.root / ".cleararch/arch.lock").touch()
        self.commit()
        for path in ("arch.yml", ".cleararch/.gitignore", ".cleararch/baseline.json", ".cleararch/state.json"):
            git(self.root, "cat-file", "-e", "HEAD:" + path)
        git(self.root, "check-ignore", "-q", ".cleararch/arch.lock")

    def test_lock_serialises_writers(self):
        import threading
        service.context(self.root)
        names = [f"src/n{i}" for i in range(6)]
        for n in names:
            (self.root / n).mkdir()
            (self.root / n / "a.py").write_text("x = 1\n")
        errors = []
        def run():
            try:
                service.context(self.root)
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        ts = [threading.Thread(target=run) for _ in range(4)]
        [x.start() for x in ts]; [x.join() for x in ts]
        self.assertEqual(errors, [])
        got = {c.path for c in configstore.load(self.root).components}
        self.assertTrue(set(names) <= got)
        self.assertFalse((self.root / ".cleararch" / "arch.lock").exists())
        self.assertIn("arch.lock", (self.root / ".cleararch" / ".gitignore").read_text())

    def test_arch_yml_created_concurrently_does_not_deadlock(self):
        from unittest import mock
        def other_process_wins(root):
            (root / "arch.yml").write_text(autoconfig.dump(autoconfig.generate(["src/domain/order.py"])))
            return True
        with mock.patch.object(__import__("cleararch.infra.git", fromlist=["x"]), "is_project_root", other_process_wins):
            r = service.context(self.root)
        self.assertIn("src-web", {c["name"] for c in r["components"]})  # refreshed, not stuck

    def test_later_layout_change_does_not_accept_committed_violation(self):
        service.check(self.root, scope="full")
        self.commit()
        service.layout(self.root, confirm=True)
        (self.root / "src/domain/late.py").write_text("from web import page\n")
        self.commit()  # e.g. git commit --no-verify
        (self.root / "src/misc").mkdir()
        (self.root / "src/misc/m.py").write_text("x = 1\n")
        service.context(self.root)
        self.commit()
        service.layout(self.root, [{"component": "src-misc", "layer": "frameworks"}])
        r = service.check(self.root, scope="full")
        self.assertIn(("DEP-01", "src/domain/late.py"), {(v["rule"], v["file"]) for v in r["blocking"]})

    def test_lock_is_not_broken_while_owner_lives(self):
        import os
        from cleararch.core.service import _ConfigLock
        lock = self.root / ".cleararch" / "arch.lock"
        lock.parent.mkdir(exist_ok=True)
        import socket
        host = socket.gethostname()
        lock.write_text(f"{os.getpid()} {host} other-token")  # a live owner that is not us
        os.utime(lock, (0, 0))  # very old, but the owner is alive
        with self.assertRaises(service.ServiceError):
            with _ConfigLock(self.root, wait=0.2):
                pass
        self.assertEqual(lock.read_text(), f"{os.getpid()} {host} other-token")
        lock.write_text(f"999999999 {host} dead-token")  # owner gone: lock is taken over
        with _ConfigLock(self.root, wait=0.2):
            pass
        self.assertFalse(lock.exists())

    def test_existing_cleararch_gitignore_gets_lock_entry(self):
        (self.root / ".cleararch").mkdir()
        (self.root / ".cleararch" / ".gitignore").write_text("cache/\n")
        service.context(self.root)
        lines = (self.root / ".cleararch" / ".gitignore").read_text().splitlines()
        self.assertEqual(lines, ["cache/", "arch.lock"])

    def test_no_commit_repo_baselines_existing_problems(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            for rel, text in {"src/a/x.py": "from b import y\n", "src/b/y.py": "from a import x\n"}.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text)
            git(root, "init", "-q")
            r = service.check(root, scope="full")
            self.assertEqual(r["blocking"], [])
            self.assertGreaterEqual(r["baseline_hits"], 1)

    def test_user_comments_survive_refresh(self):
        service.context(self.root)
        p = self.root / "arch.yml"
        p.write_text(p.read_text().replace("version: 1", "# team note: keep\nversion: 1", 1))
        (self.root / "src/extra").mkdir()
        (self.root / "src/extra/e.py").write_text("x = 1\n")
        service.context(self.root)
        text = p.read_text()
        self.assertEqual(text.count("# team note: keep"), 1)
        self.assertIn("src-extra", text)

    def test_lock_from_other_host_is_not_broken_early(self):
        from cleararch.core.service import _ConfigLock
        lock = self.root / ".cleararch" / "arch.lock"
        lock.parent.mkdir(exist_ok=True)
        lock.write_text("1 some-other-host token")
        with self.assertRaises(service.ServiceError):
            with _ConfigLock(self.root, wait=0.2):
                pass
        self.assertTrue(lock.exists())

    def test_unparseable_python_is_reported(self):
        (self.root / "src/domain/bad.py").write_text("def broken(:\n")
        r = service.check(self.root, scope="full")
        self.assertTrue(any("bad.py" in n and "could not parse" in n for n in r["notes"]), r["notes"])

    def test_component_comment_survives_refresh(self):
        service.context(self.root)
        p = self.root / "arch.yml"
        lines = p.read_text().splitlines()
        i = next(n for n, l in enumerate(lines) if "path: src/web" in l)
        lines.insert(i, "  # owned by web team")
        p.write_text("\n".join(lines) + "\n")
        (self.root / "src/extra").mkdir()
        (self.root / "src/extra/e.py").write_text("x = 1\n")
        service.context(self.root)
        text = p.read_text().splitlines()
        j = next(n for n, l in enumerate(text) if "path: src/web" in l)
        self.assertEqual(text[j - 1], "  # owned by web team")

    def test_file_as_project_root(self):
        r = service.context(self.root / "src/domain/order.py")
        self.assertTrue(r["components"])

    def test_colliding_names_do_not_depend_on_order(self):
        a, _ = autoconfig.infer(["src/a-b/x.py", "src/a.b/z.py"])
        b, _ = autoconfig.infer(["src/a.b/z.py", "src/a-b/x.py", "src/a_b/y.py"])
        name = lambda cs, p: next(c["name"] for c in cs if c["path"] == p)
        self.assertEqual(name(a, "src/a.b"), name(b, "src/a.b"))

    def test_non_git_default_check_runs_full(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            (root / "pyproject.toml").write_text("")
            for rel in ("src/domain/a.py", "src/web/b.py"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text("x = 1\n")
            r = service.check(root)
            self.assertEqual(r["scope"], "full")
            self.assertTrue(any("not a git work tree" in n for n in r["notes"]))

    def test_directory_in_files_is_expanded(self):
        service.check(self.root, scope="full")
        (self.root / "src/domain/c.py").write_text("from web import page\n")
        r = service.check(self.root, scope="files", files=["src/domain"])
        self.assertIn(("DEP-01", "src/domain/c.py"), {(v["rule"], v["file"]) for v in r["warnings"] + r["blocking"]})

    def test_exception_request_from_subdirectory(self):
        service.context(self.root)
        r = service.request_exception(self.root / "src", "DEP-01", "domain", "migration window for web calls",
                                      "2099-01-01")
        self.assertTrue(Path(r["file"]).is_relative_to(self.root / ".cleararch"))
        self.assertEqual(service.pending_exceptions(self.root / "src")[0]["path"], "src/domain")

    def test_uncommitted_auto_config_keeps_incremental_scope(self):
        service.check(self.root, scope="full")  # arch.yml now exists and is untracked
        (self.root / "src/web/page.py").write_text("y = 2\n")
        r = service.check(self.root)
        self.assertEqual(r["files_checked"], 1)

    def test_layer_change_cannot_hide_violation_committed_past_hook(self):
        service.check(self.root, scope="full")
        self.commit()
        service.layout(self.root, confirm=True)
        self.commit()
        (self.root / "src/domain/x.py").write_text("from web import page\n")
        self.commit()  # e.g. --no-verify
        with self.assertRaisesRegex(service.ServiceError, "would hide problems"):
            service.layout(self.root, [{"component": "src-domain", "layer": "frameworks"}])

    def test_standard_met_on_clean_project(self):
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        self._confirmed()
        s = service.check(self.root)["standard"]
        self.assertTrue(s["meets_standard"], s)

    def test_standard_sees_baselined_debt(self):
        self._confirmed()  # the original outward import is baselined
        s = service.check(self.root)["standard"]
        self.assertFalse(s["meets_standard"])
        self.assertEqual((s["debt"], s["suspicious_debt"]), (1, []))

    def test_standard_detects_hand_edited_baseline(self):
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        self._confirmed()
        (self.root / "src/domain/late.py").write_text("from web import page\n")
        self.commit()  # past the hook
        b = self.root / ".cleararch" / "baseline.json"
        import json
        data = json.loads(b.read_text())
        data["entries"].append("DEP-01|src/domain/late.py|src/web/page.py")
        b.write_text(json.dumps(data))
        self.commit()
        r = service.check(self.root)
        self.assertEqual(r["blocking"], [])  # hidden from the incremental check...
        s = r["standard"]
        self.assertFalse(s["meets_standard"])  # ...but not from the standard
        self.assertIn(".cleararch/baseline.json", s["edited_outside_cleararch"])
        self.assertEqual([x["file"] for x in s["suspicious_debt"]], ["src/domain/late.py"])

    def test_standard_survives_rewritten_state(self):
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        self._confirmed()
        (self.root / "src/domain/late.py").write_text("from web import page\n")
        self.commit()
        st = self.root / ".cleararch" / "state.json"
        st.write_text("{}")  # someone erased cleararch's own record
        self.commit()
        s = service.check(self.root)["standard"]
        self.assertFalse(s["meets_standard"])
        self.assertGreaterEqual(s["blocking_total"], 1)

    def test_standard_requires_confirmed_layout(self):
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        s = service.check(self.root, scope="full")["standard"]
        self.assertFalse(s["meets_standard"])
        self.assertFalse(s["layout_confirmed"])

    def test_standard_flags_unlogged_layer_change(self):
        self._confirmed()  # src/domain/order.py imports web: old debt that a relabel would hide
        p = self.root / "arch.yml"
        p.write_text(p.read_text().replace("layer: entities, path: src/domain", "layer: frameworks, path: src/domain"))
        st = self.root / ".cleararch" / "state.json"
        st.write_text("{}")  # also erase the hashes
        self.commit()
        s = service.check(self.root)["standard"]
        self.assertFalse(s["meets_standard"])
        self.assertEqual([u["change"] for u in s["unlogged_config_changes"]], ["src-domain: entities -> frameworks"])

    def test_layout_tool_changes_are_not_flagged(self):
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        self._confirmed()
        service.layout(self.root, [{"component": "src-web", "layer": "adapters"}])
        self.commit()
        s = service.check(self.root)["standard"]
        self.assertEqual(s["unlogged_config_changes"], [])
        self.assertTrue(s["meets_standard"], s)

    def test_known_cycle_stays_known_when_its_anchor_moves(self):
        for i in range(3):
            (self.root / f"src/m{i}").mkdir()
            for k in range(2):
                (self.root / f"src/m{i}/f{k}.py").write_text(f"from m{(i + 1) % 3} import f{k}\n")
        self.commit()
        service.check(self.root, scope="full")
        self.commit()
        (self.root / "src/m0/f0.py").write_text("x = 1\n")  # the old anchor edge is gone; cycle remains
        r = service.check(self.root)
        self.assertEqual(r["blocking"], [])
        self.assertEqual(r["standard"]["unaccepted"], 0)

    def test_exceptions_never_meet_standard(self):
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        self._confirmed()
        (self.root / "src/domain/late.py").write_text("from web import page\n")
        r = service.request_exception(self.root, "DEP-01", "src/domain", "migration window for web calls",
                                      "2099-01-01")
        service.decide_exception(self.root, r["id"], True, "Pat")
        self.commit()
        res = service.check(self.root)
        self.assertEqual(res["blocking"], [])  # the approved exception applies to the gate
        s = res["standard"]
        self.assertFalse(s["meets_standard"])
        self.assertEqual([w["file"] for w in s["waived"]], ["src/domain/late.py"])

    def test_forged_layout_log_does_not_excuse_change(self):
        import json
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        self._confirmed()
        (self.root / "src/domain/late.py").write_text("from web import page\n")
        p = self.root / "arch.yml"
        p.write_text(p.read_text().replace("layer: entities, path: src/domain", "layer: frameworks, path: src/domain"))
        with (self.root / ".cleararch" / "layout-log.jsonl").open("a") as f:
            f.write(json.dumps({"changes": ["src-domain: entities -> frameworks"]}) + "\n")
        (self.root / ".cleararch" / "state.json").write_text("{}")
        self.commit()
        s = service.check(self.root)["standard"]
        self.assertFalse(s["meets_standard"])
        self.assertTrue(s["unlogged_config_changes"])

    def test_hand_weakened_settings_do_not_meet_standard(self):
        for extra in ("rules:\n  DEP-01: off\n", 'ignore: ["src/domain/**"]\n'):
            with self.subTest(extra=extra):
                self._new_project()
                (self.root / "src/domain/order.py").write_text("x = 1\n")
                self._confirmed()
                (self.root / "src/domain/late.py").write_text("from web import page\n")
                p = self.root / "arch.yml"
                text = p.read_text()
                if extra.startswith("ignore") and "\nignore:" in text:
                    text = text.replace("\nignore: [", '\nignore: ["src/domain/**", ', 1)
                else:
                    text += extra
                p.write_text(text)
                (self.root / ".cleararch" / "state.json").write_text("{}")
                self.commit()
                s = service.check(self.root)["standard"]
                self.assertFalse(s["meets_standard"])
                self.assertTrue(s["weakened_settings"])
                self.assertGreaterEqual(s["blocking_total"], 1)

    def test_committed_weakening_edits_are_detected(self):
        cases = {
            "forbidden": lambda x: x.replace("  entities: [", "  entities: [] #", 1),
            "order": lambda x: x.replace("layers: [entities, frameworks, unclassified]",
                                         "layers: [frameworks, entities, unclassified]"),
            "removed": lambda x: "\n".join(l for l in x.splitlines() if "path: src/domain }" not in l) + "\n",
            "auto": lambda x: x.replace("auto: true", "auto: false"),
        }
        for name, edit in cases.items():
            with self.subTest(name):
                self._new_project()
                (self.root / "src/domain/order.py").write_text("x = 1\n")
                self._confirmed()
                p = self.root / "arch.yml"
                before = p.read_text()
                p.write_text(edit(before))
                self.assertNotEqual(p.read_text(), before)
                (self.root / ".cleararch" / "state.json").write_text("{}")
                self.commit()
                s = service.check(self.root)["standard"]
                self.assertFalse(s["meets_standard"], name)
                self.assertTrue(s["unlogged_config_changes"], name)

    def test_uncommitted_weakening_detected_without_state(self):
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        self._confirmed()
        p = self.root / "arch.yml"
        p.write_text(p.read_text().replace("layers: [entities, frameworks, unclassified]",
                                           "layers: [frameworks, entities, unclassified]"))
        (self.root / ".cleararch" / "state.json").write_text("{}")
        s = service.check(self.root)["standard"]
        self.assertFalse(s["meets_standard"])
        self.assertEqual(s["unlogged_config_changes"][0]["commit"], "work tree")

    def test_harmless_hand_relabel_is_accepted(self):
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        self._confirmed()
        p = self.root / "arch.yml"
        text = p.read_text()
        p.write_text(text.replace("layer: frameworks, path: src/web", "layer: unclassified, path: src/web"))
        self.assertNotEqual(p.read_text(), text)
        (self.root / ".cleararch" / "state.json").write_text("{}")
        self.commit()
        s = service.check(self.root)["standard"]
        self.assertEqual(s["unlogged_config_changes"], [])  # nothing hidden by it

    def test_staged_standard_uses_repository_history(self):
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        self._confirmed()
        p = self.root / "arch.yml"
        p.write_text(p.read_text().replace("auto: true", "auto: false"))
        (self.root / ".cleararch" / "state.json").write_text("{}")
        self.commit()
        (self.root / "src/web/page.py").write_text("y = 1\n")
        git(self.root, "add", "-A")
        s = service.check(self.root, scope="staged")["standard"]
        self.assertFalse(s["meets_standard"])
        self.assertTrue(s["unlogged_config_changes"])

    def test_unclassified_components_do_not_meet_standard(self):
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        (self.root / "src/Feature").mkdir()
        (self.root / "src/Feature/f.py").write_text("import sqlite3\n")
        self._confirmed()
        s = service.check(self.root)["standard"]
        self.assertFalse(s["meets_standard"])
        self.assertEqual(s["unclassified_components"], ["src-feature"])

    def test_squashed_history_cannot_hide_reordered_layers(self):
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        self._confirmed()
        p = self.root / "arch.yml"
        p.write_text(p.read_text().replace("layers: [entities, frameworks, unclassified]",
                                           "layers: [frameworks, entities, unclassified]")
                     .replace("  entities: [", "  entities: [] #", 1))
        (self.root / "src/domain/z.py").write_text("from web import page\nimport sqlite3\n")
        (self.root / ".cleararch" / "state.json").write_text("{}")
        git(self.root, "checkout", "-q", "--orphan", "fresh")
        self.commit()
        s = service.check(self.root)["standard"]
        self.assertFalse(s["meets_standard"])
        self.assertEqual(s["by_rule"].get("DEP-01"), 1)
        self.assertEqual(s["by_rule"].get("DEP-05"), 1)
        self.assertTrue(s["weakened_settings"])

    def test_directory_hint_cannot_override_committed_layer(self):
        self._confirmed()  # src/domain/order.py imports web (baselined debt)
        p = self.root / "arch.yml"
        p.write_text(p.read_text().replace("layer: entities, path: src/domain", "layer: frameworks, path: src/domain"))
        import json
        b = self.root / ".cleararch" / "baseline.json"
        b.write_text(json.dumps({"format": 1, "entries": []}))
        (self.root / ".cleararch" / "state.json").write_text("{}")
        git(self.root, "checkout", "-q", "--orphan", "fresh")
        self.commit()
        s = service.check(self.root)["standard"]
        self.assertFalse(s["meets_standard"])
        self.assertTrue(any("one layer" in x for x in s["problems"]), s["problems"])
        self.assertFalse(any("name suggests" in x for x in s["problems"]))

    def test_relabel_during_review_meets_standard(self):
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        # Keep a real inward edge after relabelling. An isolated domain cannot verify order.
        (self.root / "src/web/page.py").write_text("from domain import order\n")
        (self.root / "src/core").mkdir()
        (self.root / "src/core/c.py").write_text("from web import page\n")
        self.commit()
        service.context(self.root)
        self.commit()
        service.layout(self.root, [{"component": "src-core", "layer": "frameworks"}], confirm=True)
        self.commit()
        s = service.check(self.root)["standard"]
        self.assertEqual(s["unlogged_config_changes"], [])
        self.assertTrue(s["meets_standard"], s["problems"])

    def test_confirm_does_not_return_stale_note(self):
        service.context(self.root)
        r = service.layout(self.root, confirm=True)
        self.assertFalse(any("not confirmed" in n for n in r["notes"]), r["notes"])

    def test_reverted_weakening_and_broken_commit_are_not_reported(self):
        (self.root / "src/domain/order.py").write_text("x = 1\n")
        self._confirmed()
        p = self.root / "arch.yml"
        good = p.read_text()
        for bad in (good.replace("auto: true", "auto: false"), good + "components: [oops\n"):
            p.write_text(bad)
            self.commit()
            p.write_text(good)
            self.commit()
        s = service.check(self.root)["standard"]
        self.assertEqual(s["unlogged_config_changes"], [])
        self.assertTrue(s["meets_standard"], s["problems"])

    def test_nested_tools_and_bin_are_real_code(self):
        comps, ignore = autoconfig.infer(["src/app/a.py", "src/tools/t.py", "src/bin/b.py", "src/tests/x.py"])
        self.assertEqual(ignore, [])
        self.assertEqual(sorted(c["path"] for c in comps), ["src/app", "src/bin", "src/tests", "src/tools"])

    def test_new_subpackages_of_existing_component_are_registered(self):
        (self.root / "app").mkdir()
        (self.root / "app/main.py").write_text("x = 1\n")
        (self.root / "app/core").mkdir()
        (self.root / "app/core/c.py").write_text("x = 1\n")
        service.context(self.root)
        (self.root / "app/domain").mkdir()
        (self.root / "app/domain/d.py").write_text("x = 1\n")
        service.context(self.root)
        comps = {c.name: c.layer for c in configstore.load(self.root).components}
        self.assertEqual(comps.get("app-domain"), "entities", comps)

    def test_refresh_adds_and_removes_components(self):
        service.context(self.root)
        (self.root / "src/infra").mkdir()
        (self.root / "src/infra/db.py").write_text("x = 1\n")
        r = service.context(self.root)
        self.assertTrue(any("added component" in n and "src/infra" in n for n in r["notes"]))
        self.assertIn("src-infra", {c["name"] for c in r["components"]})
        (self.root / "src/infra/db.py").unlink()
        r = service.context(self.root)
        self.assertTrue(any("retired component" in n for n in r["notes"]))

    def test_layout_changes_survive_refresh(self):
        service.context(self.root)
        service.layout(self.root, [{"component": "src-web", "layer": "adapters"}])
        (self.root / "src/extra").mkdir()
        (self.root / "src/extra/x.py").write_text("x = 1\n")
        service.context(self.root)
        cfg = configstore.load(self.root)
        self.assertEqual(cfg.by_name("src-web").layer, "adapters")
        with self.assertRaises(service.ServiceError):
            service.layout(self.root, [{"component": "nope", "layer": "entities"}])

    def test_hand_written_config_is_not_touched(self):
        text = ("version: 1\nlayers: [core, web]\ncomponents:\n  - { name: core, layer: core, path: src/domain }\n"
                "  - { name: web, layer: web, path: src/web }\n")
        (self.root / "arch.yml").write_text(text)
        (self.root / "src/new").mkdir()
        (self.root / "src/new/n.py").write_text("x = 1\n")
        service.check(self.root, scope="full")
        self.assertEqual((self.root / "arch.yml").read_text(), text)
        with self.assertRaises(service.ServiceError):
            service.layout(self.root, confirm=True)

    def test_not_a_project_root(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.py").write_text("x = 1\n")
            with self.assertRaisesRegex(service.ServiceError, "not a project root"):
                service.check(d)


if __name__ == "__main__":
    unittest.main()
