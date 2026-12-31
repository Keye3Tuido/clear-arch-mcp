"""Dependency evidence must survive relabelling, baselines and narrow scopes."""
import tempfile
import unittest
from pathlib import Path

from cleararch.adapters import reports
from cleararch.core import service
from tests.test_core import git, write


class ObservationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        git(self.root, "init", "-q")
        write(self.root, "left/a.cpp", '#include "../right/b.h"\n')
        write(self.root, "right/b.h", '#include "../left/a.cpp"\n')
        self.layout("outer")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "base")

    def layout(self, layer):
        write(self.root, "arch.yml", f"""version: 1
layers: [inner, outer]
components:
  - {{ name: A, path: left, layer: {layer} }}
  - {{ name: B, path: right, layer: outer }}
""")

    def test_flat_layout_needs_source_evidence_and_never_silently_passes(self):
        (self.root / "arch.yml").unlink()
        write(self.root, "right/b.h", "int read_value();")
        service.context(self.root)
        before = (self.root / "arch.yml").read_bytes()
        updates = [{"component": n, "layer": "frameworks"} for n in ("left", "right")]
        with self.assertRaisesRegex(service.ServiceError, "evidence"):
            service.layout(self.root, updates, confirm=True)
        self.assertEqual(before, (self.root / "arch.yml").read_bytes())
        for u, src in zip(updates, ["left/a.cpp", "right/b.h"]):
            u.update(source=src, reason="device entry" if src.endswith("cpp") else "driver API")
        updates[1]["source"] = "left/a.cpp"
        with self.assertRaisesRegex(service.ServiceError, "evidence"):
            service.layout(self.root, updates, confirm=True)
        updates[1]["source"] = "right/b.h"
        self.assertTrue(service.layout(self.root, updates, confirm=True)["confirmed"])
        d = service.check(self.root, scope="full")
        self.assertEqual(d["architecture"]["single_layer"], "frameworks")
        self.assertFalse(d["architecture"]["coverage"]["complete"])
        self.assertFalse(d["standard"]["meets_standard"])
        self.assertIn("driver API", (self.root / ".cleararch/layout-log.jsonl").read_text())

    def test_isolated_layer_does_not_verify_layer_order(self):
        (self.root / "arch.yml").unlink()
        write(self.root, "right/b.h", "int read_value();")
        write(self.root, "third/c.cpp", "int isolated;")
        service.context(self.root)
        updates = [{"component": n, "layer": "frameworks"} for n in ("left", "right")]
        updates.append({"component": "third", "layer": "entities"})
        with self.assertRaisesRegex(service.ServiceError, "evidence"):
            service.layout(self.root, updates, confirm=True)
        for u, src in zip(updates, ("left/a.cpp", "right/b.h")):
            u.update(source=src, reason="driver API")
        service.layout(self.root, updates, confirm=True)
        self.assertFalse(service.check(self.root, scope="full")["standard"]["meets_standard"])

    def test_inferred_test_header_is_not_a_verified_test_dependency(self):
        src = "left/a.cpp"
        write(self.root, src, '#include "engine.h"\n')
        write(self.root, "tests/fakes/engine.h", "struct Engine {};")
        with (self.root / "arch.yml").open("a") as f:
            f.write("tests: [tests/**]\n")
        for scope in ("full", "files"):
            data = service.check(self.root, scope=scope, files=[src])
            self.assertNotIn("TST-01", data["standard"]["by_rule"])
            self.assertFalse(data["standard"]["meets_standard"])
            coverage = data["architecture"]["coverage"]
            self.assertFalse(coverage["complete"])
            self.assertIn("tests/fakes/engine.h", str(coverage["diagnostics"]))
        verdict = service.can_depend(self.root, src, ["engine.h"])["results"][0]
        self.assertIsNone(verdict["allowed"])
        write(self.root, "compile_commands.json",
              '[{"file":"left/a.cpp","arguments":["cc","-Itests/fakes"]}]')
        self.assertEqual(service.check(self.root, scope="full")["standard"]["by_rule"]["TST-01"], 1)
        self.assertFalse(service.can_depend(self.root, src, ["engine.h"])["results"][0]["allowed"])

    def test_group_unclassified_by_owner_without_losing_file_details(self):
        (self.root / "arch.yml").unlink()
        for i in range(30):
            write(self.root, f"left/item{i}.cpp", "int data;")
        data, text = reports.check(self.root, scope="full", compact=True)
        self.assertEqual(data["standard"]["by_rule"]["STR-04"], 32)
        self.assertEqual(len([v for v in data["standard"]["findings"] if v["rule"] == "STR-04"]), 32)
        self.assertIn("left (31 files)", text)
        self.assertLess(text.count("which has no layer"), 4)
        self.assertIn("right/b.h", text)

    def test_layer_changes_do_not_change_observed_graph(self):
        flat, text = reports.check(self.root, compact=True)
        self.assertTrue(flat["passed"])
        self.assertFalse(flat["standard"]["meets_standard"])
        self.assertIn("project", text.splitlines()[0])
        a = flat["architecture"]
        self.assertEqual(a["single_layer"], "outer")
        self.assertEqual(a["file_cycles"], [["left/a.cpp", "right/b.h"]])
        self.assertEqual(a["component_cycles"], [["A", "B"]])
        self.assertIn("left/a.cpp:1", text)
        self.layout("inner")
        b = service.check(self.root, scope="full")["architecture"]
        self.assertIsNone(b["single_layer"])
        for key in ("file_cycles", "component_cycles", "component_edges"):
            self.assertEqual(a[key], b[key])

    def test_automatic_filter_runs_policy_and_identifies_unowned_source(self):
        (self.root / "arch.yml").unlink()
        src = "External/feature/entry.cpp"
        write(self.root, src, '#include "../../right/b.h"\n')
        data, text = reports.check(self.root, scope="files", files=[src], compact=True)
        self.assertEqual(data["files_checked"], 1)
        self.assertFalse(data["passed"])
        self.assertEqual(data["architecture"]["coverage"]["unowned"], [src])
        self.assertIn(("STR-04", src), [(v["rule"], v["file"]) for v in data["blocking"]])
        self.assertFalse(data["architecture"]["coverage"]["complete"])
        self.assertIn(src, text)
        self.assertIn("External/**", (self.root / "arch.yml").read_text())
        self.assertIn("report", data["guidance"])
        self.assertIn("right/b.h", [d["target"] for d in data["architecture"]["boundaries"]])
        self.assertIn(src, reports.context(self.root, [src])[1])
        git(self.root, "add", "arch.yml", src)
        write(self.root, src, "int changed_after_staging;\n")
        staged = service.check(self.root, scope="staged")["architecture"]
        self.assertTrue(any(d["file"] == src for d in staged["boundaries"]))

    def test_unidirectional_edges_are_evidence_not_a_guessed_layer_violation(self):
        write(self.root, "right/b.h", "// leaf")
        data, text = reports.check(self.root, scope="full")
        self.assertEqual(data["blocking"], [])
        self.assertEqual(data["architecture"]["file_cycles"], [])
        self.assertEqual(data["architecture"]["single_layer"], "outer")
        self.assertIn("A -> B: left/a.cpp:1 -> right/b.h", text)
        self.assertIn("report", data["guidance"])

    def test_inferred_header_is_labelled_in_both_outputs(self):
        write(self.root, "right/b.h", "// leaf")
        write(self.root, "left/a.cpp", '#include "b.h"\n')
        data, text = reports.check(self.root, scope="full")
        self.assertEqual(data["architecture"]["component_edges"][0]["kind"], "inferred_include")
        self.assertIn("right/b.h (inferred_include)", text)

    def test_same_directory_cycle_survives_merged_components_and_baseline(self):
        write(self.root, "left/x.h", '#include "a.cpp"\n')
        write(self.root, "left/a.cpp", '#include "x.h"\n')
        service.write_baseline(self.root)
        for data in (reports.check(self.root, compact=True)[0], reports.context(self.root, [])[0]):
            self.assertIn(["left/a.cpp", "left/x.h"], data["architecture"]["file_cycles"])

    def test_ordinary_non_source_change_is_not_a_coverage_failure(self):
        write(self.root, "banner.svg", "<svg/>")
        data = service.check(self.root)
        self.assertTrue(data["architecture"]["coverage"]["complete"])
        self.assertEqual(data["warnings"], [])

    def test_top_level_markdown_is_a_source_in_a_manual_layout(self):
        write(self.root, "README.md", "text")
        data = service.check(self.root)
        self.assertEqual(data["files_checked"], 1)
        self.assertEqual(data["architecture"]["documents"]["totals"]["file"], 1)
        self.assertIn(("STR-04", "README.md"), [(v["rule"], v["file"]) for v in data["blocking"]])

    def test_changed_gitlink_is_checked_without_writing_child_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp).resolve()
            git(sub, "init", "-q")
            write(sub, "x/a.h", '#include "../y/b.h"\n')
            write(sub, "y/b.h", '#include "../x/a.h"\n')
            git(sub, "add", "-A")
            git(sub, "commit", "-qm", "child")
            git(self.root, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "modules/lib")
        write(self.root, "left/a.cpp", '#include "../modules/lib/x/a.h"\n')
        data, text = reports.check(self.root, compact=True)
        a = data["architecture"]
        self.assertEqual(a["submodules"][0]["file_cycles"], [["x/a.h", "y/b.h"]])
        self.assertEqual(a["boundaries"][0]["target"], "modules/lib/x/a.h")
        self.assertIn("modules/lib", text)
        verdict = service.can_depend(self.root, "left/a.cpp", ["../modules/lib/x/a.h"])["results"][0]
        self.assertFalse(verdict["allowed"])
        self.assertIn("cannot be verified", verdict["reason"])
        self.assertFalse((self.root / "modules/lib/arch.yml").exists())
        self.assertFalse((self.root / "modules/lib/.cleararch").exists())
        write(self.root, "modules/lib/arch.yml", """version: 1
layers: [inner, outer]
components:
  - { name: X, path: x, layer: inner }
  - { name: Y, path: y, layer: outer }
""")
        child = service.check(self.root, scope="files", files=["modules/lib"])["architecture"]["submodules"][0]
        self.assertEqual(child["policy"]["blocking_total"], 1)
        caller = service.check(self.root, scope="files", files=["left/a.cpp"])
        self.assertEqual(caller["architecture"]["submodules"][0]["path"], "modules/lib")
        self.assertFalse((self.root / "modules/lib/.cleararch").exists())
        self.assertIn("staged", service.check(self.root, scope="staged")["architecture"]["submodules"][0]["reason"])

    def test_explicit_exclusion_is_still_respected(self):
        path = "External/entry.cpp"
        write(self.root, path, "int n;")
        with (self.root / "arch.yml").open("a") as f:
            f.write("ignore: [External/**]\n")
        result = service.check(self.root, scope="files", files=[path])
        self.assertEqual(result["files_checked"], 0)
        self.assertEqual(result["architecture"]["coverage"]["skipped"][0]["file"], path)

    def test_swift_script_project_without_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, "build.sh", "swiftc Sources/App.swift")
            write(root, "Sources/App.swift", "// import Fake\nimport Foundation\nprotocol Service {}")
            service.context(root)
            cfg = service._load(root.resolve())
            graph, _ = service.build_graph(root.resolve(), cfg, None)
            self.assertEqual([(e.name, e.line) for e in graph.external], [("Foundation", 2)])
            self.assertEqual([s.name for s in graph.symbols], ["Service"])
            result = service.check(root)
            self.assertEqual(result["files_checked"], 1)
            self.assertIn("implicit cross-file", result["architecture"]["coverage"]["diagnostics"][0])

    def test_scripts_only_and_legacy_auto_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            git(root, "init", "-q")
            write(root, "scripts/task.py", "import os")
            data = service.check(root)
            self.assertEqual(data["files_checked"], 1)
            self.assertIsNotNone(service._load(root).component_of("scripts/task.py"))
            with (root / "arch.yml").open("a") as f:
                f.write("ignore: [scripts/**]\n")
            legacy = service.check(root)
            self.assertEqual(legacy["architecture"]["coverage"]["included"], ["scripts/task.py"])
            self.assertEqual(legacy["files_checked"], 1)

    def test_restore_legacy_scripts_only_on_explicit_layer_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            git(root, "init", "-q")
            write(root, "domain/item.py", "value = 1")
            service.context(root)
            with (root / "arch.yml").open("a") as f:
                f.write("ignore: [scripts/**, private/**]\n")
            write(root, "scripts/build.py", "import os")
            git(root, "add", "-A")
            git(root, "commit", "-qm", "legacy layout")
            before = service.check(root, scope="full")
            self.assertEqual(before["files_checked"], 1)
            self.assertFalse(before["standard"]["meets_standard"])
            service.layout(root, updates=[{"component": "scripts", "layer": "main"}])
            after = service.check(root, scope="full")
            self.assertEqual(after["files_checked"], 2)
            cfg = service._load(root)
            self.assertEqual(cfg.component_of("scripts/build.py").layer, "main")
            self.assertTrue(cfg.is_ignored("private/x.py"))

    def test_static_plugin_paths_and_cached_resolution(self):
        root = self.root
        src = "left/lang/task.py"
        write(root, "left/shared.py", "value = 1")
        write(root, "left/before.py", "value = 2")
        write(root, "shared.py", "value = 3")
        write(root, src, "import sys, before\nfrom pathlib import Path\n"
              "sys.path.insert(0, str(Path(__file__).resolve().parent.parent))\n"
              "from shared import value\nraise RuntimeError('must not execute')\n")

        def targets():
            graph, _ = service.build_graph(root, service._load(root), None)
            return {d.dst for d in graph.deps if d.src == src}

        self.assertEqual(targets(), {"left/shared.py"})
        self.assertEqual(targets(), {"left/shared.py"})
        self.assertEqual(service.can_depend(root, src, ["shared"])["results"][0]["resolved"], "left/shared.py")
        (root / "left/shared.py").unlink()
        self.assertEqual(targets(), {"shared.py"})
        write(root, src, "import sys\nsys.path.insert(0, computed())\nimport before\n")
        graph, _ = service.build_graph(root, service._load(root), None)
        self.assertTrue(any("computed sys.path" in n["message"] for n in graph.notes))
        self.assertFalse(any(d.src == src for d in graph.deps))

    def test_unsupported_languages_use_plugin_ownership_and_real_paths(self):
        write(self.root, "backend/server.go", "package main")
        write(self.root, "backend/helper.go", "package main")
        write(self.root, "client/main.rs", "fn main() {}")
        write(self.root, "docs/readme.md", "Go")
        write(self.root, ".gitignore", "ignored.go\n")
        write(self.root, "ignored.go", "package main")
        for data, text in (reports.context(self.root, []), reports.check(self.root, compact=True)):
            coverage = data["architecture"]["coverage"]
            self.assertEqual([(g["language"], g["count"]) for g in coverage["unsupported"]],
                             [("Go", 2), ("Rust", 1)])
            self.assertIn("backend/helper.go", text)
            self.assertIn("Would you like me to create", text)
            self.assertFalse(coverage["complete"])
        self.assertFalse((self.root / ".cleararch/plugins").exists())
        git(self.root, "add", "backend/server.go")
        staged = service.check(self.root, scope="staged")
        self.assertEqual([g["language"] for g in staged["architecture"]["coverage"]["unsupported"]], ["Go"])

    def test_unsupported_only_does_not_create_a_passing_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            write(root, "Cargo.toml", "")
            write(root, "src/main.rs", "fn main() {}")
            for data, text in (reports.context(root, []), reports.check(root)):
                self.assertIn("No reply means no adapter", text)
                self.assertIn("Rust", text)
                self.assertFalse(data["architecture"]["coverage"]["complete"])
            self.assertIsNone(data["passed"])
            self.assertEqual(data["blocking"], [])
            self.assertFalse((root / "arch.yml").exists())

    def test_disabled_language_is_not_an_adapter_request(self):
        with (self.root / "arch.yml").open("a") as f:
            f.write("languages: [cpp]\n")
        write(self.root, "left/main.py", "print('ok')")
        data, text = reports.check(self.root)
        coverage = data["architecture"]["coverage"]
        self.assertIn("disabled by arch.yml languages: python", coverage["skipped"][0]["reason"])
        self.assertEqual(coverage["unsupported"], [])
        self.assertNotIn("create an adapter", text)

    def test_ambiguous_extension_needs_language_evidence(self):
        write(self.root, "client/main.m", "#import <UIKit/UIKit.h>")
        write(self.root, "math/matrix.m", "a = 1")
        groups = service.check(self.root)["architecture"]["coverage"]["unsupported"]
        self.assertEqual([g["language"] for g in groups], ["Objective-C", "Objective-C / MATLAB"])
