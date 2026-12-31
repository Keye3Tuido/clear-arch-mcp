"""Regression tests for problems found by the MCP evaluation sessions (C/C++, Python/Java, JS/TS)."""
from __future__ import annotations

import os
import tempfile
import textwrap
import unittest
from pathlib import Path

from cleararch.core import service
from tests.test_core import git

ARCH = """\
version: 1
languages: [{langs}]
layers: [core, web]
components:
  - {{ name: core, layer: core, path: {core} }}
  - {{ name: web,  layer: web,  path: {web} }}
forbidden:
  core: [{forbidden}]
"""


class Case(unittest.TestCase):
    def make(self, langs, files, core="src/core", web="src/web", forbidden=""):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = os.environ.pop("CLEARARCH_PLUGIN_PATH", None)
        if env is not None:
            self.addCleanup(os.environ.__setitem__, "CLEARARCH_PLUGIN_PATH", env)
        root = Path(self._tmp.name).resolve()
        (root / "arch.yml").write_text(ARCH.format(langs=langs, core=core, web=web, forbidden=forbidden))
        for rel, text in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(textwrap.dedent(text).lstrip("\n"))
        git(root, "init", "-q")
        return root

    def blocking(self, root, **kw):
        return {(v["rule"], v["file"], v["line"]) for v in service.check(root, scope="full", **kw)["blocking"]}

    def verdicts(self, root, src, targets):
        return [(r["allowed"], r.get("rule")) for r in service.can_depend(root, src, targets)["results"]]


class HeaderSearchTest(Case):
    def test_suffix_lookup_in_preflight_and_incremental_check(self):
        src = "src/core/a.mm"
        root = self.make("cpp", {
            src: '#include "config/settings.hpp"\n#include "Cursor.h"\n#include <Cursor.h>\n',
            "src/web/config/settings.hpp": "", "src/web/Cursor.h": "",
            "src/core/other/settings.hpp": "",
        })
        self.assertEqual(self.verdicts(root, src, ["config/settings.hpp", "Cursor.h", "<Cursor.h>"]),
                         [(False, "DEP-01"), (False, "DEP-01"), (True, None)])
        result = service.check(root, scope="files", files=[src], include=["deps"])
        self.assertIn("inferred header path", result["blocking"][0]["message"])
        self.assertEqual([(v["line"], v["subject"]) for v in result["blocking"]],
                         [(1, "src/web/config/settings.hpp"), (2, "src/web/Cursor.h")])

    def test_build_header_is_an_ambiguity_without_build_evidence(self):
        src = "src/core/a.mm"
        root = self.make("cpp", {src: '#include "Cursor.h"', "src/web/Cursor.h": "", "build/old/Cursor.h": ""})
        verdict = service.can_depend(root, src, ["Cursor.h"])["results"][0]
        self.assertFalse(verdict["allowed"])
        self.assertIn("build/old/Cursor.h", verdict["reason"])
        self.assertIn("src/web/Cursor.h", verdict["reason"])

    def test_header_search_keeps_all_source_directories(self):
        src = "src/core/a.c"
        for folder in ("vendor", "third_party", "generated", "build", "bin"):
            header = f"{folder}/nested/api.h"
            root = self.make("c", {src: '#include "api.h"', header: ""}, web=folder)
            self.assertEqual(self.verdicts(root, src, ["api.h"]), [(False, "DEP-01")], folder)
            self.assertIn(header, {v["subject"] for v in service.check(root, scope="full")["blocking"]})

    def test_ambiguous_c_header_on_clean_tree_and_explicit_search_path(self):
        src = "src/core/a.c"
        root = self.make("c", {
            src: '#include "device.h"\n', "src/web/device.h": "", "src/core/local/device.h": "",
        })
        git(root, "add", ".")
        git(root, "commit", "-qm", "fixture")
        result = service.check(root, refresh_adr=False)
        self.assertFalse(result["blocking"])
        self.assertEqual(result["files_checked"], 0)
        self.assertIn("src/core/a.c:1: ambiguous", " ".join(result["notes"]))
        pre = service.can_depend(root, src, ["device.h"])["results"][0]
        self.assertFalse(pre["allowed"])
        for name in ("src/web/device.h", "src/core/local/device.h"):
            self.assertIn(name, pre["reason"])
        (root / "compile_commands.json").write_text(
            '[{"directory": ".", "file": "src/core/a.c", "arguments": ["cc", "-Isrc/web"]}]')
        self.assertEqual(self.verdicts(root, src, ["device.h"]), [(False, "DEP-01")])
        self.assertIn(("DEP-01", src, 1), self.blocking(root))
        (root / "src/core/device.h").write_text("")
        self.assertEqual(self.verdicts(root, src, ["device.h"]), [(True, None)])
        self.assertFalse(self.blocking(root))

    def test_compile_paths_are_specific_to_each_translation_unit(self):
        src = "src/core/prod.cpp"
        other = "src/core/probe.cpp"
        root = self.make("cpp", {
            src: '#include "device.h"\n', other: '#include "device.h"\n',
            "src/core/engine/device.h": "", "src/web/stubs/device.h": "",
            "compile_commands.json": (
                '[{"file":"src/core/probe.cpp","arguments":["cc","-Isrc/web/stubs"]},'
                '{"file":"src/core/prod.cpp","arguments":["cc","-Isrc/core/engine"]}]'),
        })
        self.assertEqual(self.verdicts(root, src, ["device.h"]), [(True, None)])
        self.assertEqual(self.verdicts(root, other, ["device.h"]), [(False, "DEP-01")])
        self.assertEqual(self.blocking(root), {("DEP-01", other, 1)})

    def test_sibling_header_follows_direct_consumers_and_discloses_conflict(self):
        src = "src/core/entry.h"
        root = self.make("cpp", {
            src: '#include "engine.h"\n', "src/web/fakes/engine.h": "", "src/core/real/engine.h": "",
            "src/core/actual.cpp": '#include "entry.h"\n', "src/core/other.cpp": '// #include "entry.h"\n',
            "compile_commands.json": (
                '[{"file":"src/core/other.cpp","arguments":["cc","-Isrc/web/fakes"]},'
                '{"file":"src/core/actual.cpp","arguments":["cc","-Isrc/core/real"]}]'),
        })
        self.assertEqual(service.can_depend(root, src, ["engine.h"])["results"][0]["resolved"],
                         "src/core/real/engine.h")
        (root / "src/core/other.cpp").write_text('#include "entry.h"\n')
        self.assertIn("ambiguous", service.can_depend(root, src, ["engine.h"])["results"][0]["reason"])

    def test_unattached_header_never_uses_quote_only_path_for_angle_include(self):
        src = "src/core/standalone.h"
        root = self.make("cpp", {
            src: '#include <device.h>\n', "src/web/quote/device.h": "", "src/core/other.cpp": "",
            "compile_commands.json": (
                '[{"file":"src/core/other.cpp","arguments":["cc","-iquotesrc/web/quote"]}]'),
        })
        # Exercise both cache orders. Quoted candidates must not leak into angle includes.
        for specs in (['"device.h"', '<device.h>'], ['<device.h>', '"device.h"']):
            answers = service.can_depend(root, src, specs)["results"]
            by_name = {a["target"]: a for a in answers}
            self.assertNotIn("resolved", by_name["<device.h>"])
            self.assertEqual(by_name['"device.h"']["resolved"], "src/web/quote/device.h")
        self.assertFalse(self.blocking(root))

    def test_quote_paths_and_conflicting_build_variants(self):
        src = "src/core/a.cpp"
        root = self.make("cpp", {
            src: '#include <device.h>\n', "src/web/stubs/device.h": "", "src/core/engine/device.h": "",
            "compile_commands.json": (
                '[{"file":"src/core/a.cpp","arguments":["cc","-Isrc/core/engine","-iquotesrc/web/stubs"]}]'),
        })
        self.assertEqual(self.verdicts(root, src, ['"device.h"', '<device.h>']), [(False, "DEP-01"), (True, None)])
        (root / "compile_commands.json").write_text(
            '[{"file":"src/core/a.cpp","arguments":["cc","-Isrc/core/engine"]},'
            '{"file":"src/core/a.cpp","arguments":["cc","-Isrc/web/stubs"]}]')
        self.assertIn("ambiguous", service.can_depend(root, src, ["device.h"])["results"][0]["reason"])
        self.assertFalse(self.blocking(root))
        self.assertFalse(service.check(root, scope="full")["standard"]["meets_standard"])

    def test_sdk_shadow_and_conflicting_local_target(self):
        src = "src/core/a.cpp"
        root = self.make("cpp", {src: '#include <device.h>\n', "src/web/device.h": ""})
        with tempfile.TemporaryDirectory() as sdk:
            (Path(sdk) / "device.h").touch()
            db = root / "compile_commands.json"
            external = '{"file":"src/core/a.cpp","arguments":["cc","-I' + Path(sdk).as_posix() + '","-Isrc/web"]}'
            local = '{"file":"src/core/a.cpp","arguments":["cc","-Isrc/web"]}'
            db.write_text('[' + external + ']')
            self.assertFalse(self.blocking(root))
            self.assertNotIn("resolved", service.can_depend(root, src, ["<device.h>"])["results"][0])
            db.write_text('[' + external + ',' + local + ']')
            result = service.check(root, scope="full")
            self.assertFalse(result["standard"]["meets_standard"])
            self.assertIn("ambiguous", service.can_depend(root, src, ["<device.h>"])["results"][0]["reason"])

    def test_two_inferred_include_dirs_do_not_pick_first(self):
        src = "src/core/a.cpp"
        root = self.make("cpp", {src: '#include "api.h"\n', "src/web/include/api.h": "",
                                 "src/core/include/api.h": ""})
        result = service.check(root, scope="full")
        self.assertFalse(result["blocking"])
        self.assertIn("ambiguous include api.h", " ".join(result["notes"]))

    def test_no_guess_for_external_relative_or_outside_files(self):
        src = "src/core/a.cpp"
        root = self.make("cpp", {src: "", "src/web/real.h": "", "src/web/windows.h": ""},
                         forbidden='"windows.h"')
        (root / "src/web/escape.h").symlink_to(Path(__file__).resolve())
        results = service.can_depend(root, src, ["<windows.h>", "missing/real.h", "escape.h"])["results"]
        self.assertEqual(results[0]["rule"], "DEP-05")
        self.assertTrue(all("resolved" not in r for r in results))


class CFamilyTest(Case):
    def setUp(self):
        self.root = self.make("cpp", {
            "compile_commands.json": '[{"directory": ".", "file": "src/core/a.cpp", "command": "c++ -Isrc -c src/core/a.cpp"}]',
            "src/core/a.cpp": "int a;\n",
            "src/web/view.hpp": "struct View {};\n",
        }, forbidden='"windows.h"')

    def test_can_depend_include_spellings(self):
        self.assertEqual(self.verdicts(self.root, "src/core/a.cpp",
                                       ["web/view.hpp", '"../web/view.hpp"', "<windows.h>", "<Windows.h>",
                                        "<string>", "src/nope/x.h"]),
                         [(False, "DEP-01"), (False, "DEP-01"), (False, "DEP-05"), (False, "DEP-05"),
                          (True, None), (False, "STR-04")])

    def test_case_backslash_and_if0(self):
        (self.root / "src/core/b.cpp").write_text(
            '#include <Windows.h>\n#include "..\\web\\view.hpp"\n#if 0\n#include "../web/view.hpp"\n#endif\n')
        self.assertEqual(self.blocking(self.root), {("DEP-05", "src/core/b.cpp", 1), ("DEP-01", "src/core/b.cpp", 2)})

    def test_more_platform_macros(self):
        (self.root / "src/core/p.cpp").write_text("#ifdef WIN32\n#endif\n#if defined(ESP_PLATFORM)\n#endif\n")
        subjects = {v["subject"] for v in service.check(self.root, scope="full")["blocking"] if v["rule"] == "EMB-03"}
        self.assertEqual(subjects, {"WIN32", "ESP_PLATFORM"})


class JsTsTest(Case):
    def setUp(self):
        self.root = self.make("typescript", {
            "tsconfig.base.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"@web/*": ["src/web/*"]}}}',
            "tsconfig.json": '{ "extends": "./tsconfig.base.json" }',
            "src/core/a.ts": """
                const s = "import x from '../web/view'";
                const t = 'require("../web/view")';
                obj.require("express");
                export const ok = 1;
            """,
            "src/web/view.ts": "export class View {}\n",
        }, forbidden='"express"')

    def test_no_imports_from_strings_or_member_calls(self):
        self.assertEqual(self.blocking(self.root), set())

    def test_extends_alias_and_can_depend(self):
        (self.root / "src/core/b.ts").write_text("import { View } from '@web/view';\n")
        self.assertEqual(self.blocking(self.root), {("DEP-01", "src/core/b.ts", 1)})
        self.assertEqual(self.verdicts(self.root, "src/core/a.ts", ["@web/view", "../web/view", "./missing", "express"]),
                         [(False, "DEP-01"), (False, "DEP-01"), (True, None), (False, "DEP-05")])


class PythonTest(Case):
    def test_script_directory_and_nested_package_share_an_import_root(self):
        base = "my-tool/scripts"
        src = f"{base}/check.py"
        server = f"{base}/coordination/server.py"
        root = self.make("python", {
            src: "from coordination import server\nimport common\n",
            f"{base}/common.py": "class State: pass\n",
            f"{base}/coordination/__init__.py": "",
            server: "from common import State\nfrom . import control\nclass Store(State): pass\n",
            f"{base}/coordination/control.py": "import importlib\nimportlib.import_module('common')\n",
        }, core=base, web=f"{base}/coordination")
        graph, _ = service.build_graph(root, service._load(root), None)
        self.assertEqual({(d.src, d.dst) for d in graph.deps}, {
            (src, server), (src, f"{base}/common.py"), (server, f"{base}/common.py"),
            (server, f"{base}/coordination/control.py"),
            (f"{base}/coordination/control.py", f"{base}/common.py"),
        })
        self.assertIn((server, f"{base}/common.py"), {(u.src, u.dst) for u in graph.uses})
        self.assertEqual(self.verdicts(root, src, ["coordination.server"]), [(False, "DEP-01")])
        self.assertEqual(self.blocking(root), {("DEP-01", src, 1)})
        report = service.check(root, scope="files", files=[src])
        self.assertEqual([(v["rule"], v["line"]) for v in report["blocking"]], [("DEP-01", 1)])

    def test_case_insensitive_fs_and_tests_dependency(self):
        root = self.make("python", {
            "src/shop/__init__.py": "",
            "src/shop/core/__init__.py": "from .order import Order\n",
            "src/shop/core/order.py": "class Order: pass\n",
            "src/shop/core/use.py": "from . import Order\nfrom tests.helpers import fake\n",
            "src/shop/web/__init__.py": "",
            "tests/helpers.py": "fake = 1\n",
        }, core="src/shop/core", web="src/shop/web")
        (root / "arch.yml").write_text((root / "arch.yml").read_text()
                                       + 'ignore: ["src/shop/__init__.py"]\ntests: ["tests/**"]\n')
        self.assertEqual(self.blocking(root), {("TST-01", "src/shop/core/use.py", 2)})
        self.assertEqual(self.verdicts(root, "src/shop/core/use.py", ["tests.helpers", "tests/helpers.py"]),
                         [(False, "TST-01"), (False, "TST-01")])
        self.assertEqual(self.verdicts(root, "src/shop/core/use.py", ["shop.web", "..web", "requests"]),
                         [(False, "DEP-01"), (False, "DEP-01"), (True, None)])

    def test_test_files_nested_in_components_follow_the_same_policy_in_preflight_and_checks(self):
        root = self.make("python", {
            "src/core/tests/sample.py": "from web.view import page\n",
            "src/core/model.py": "from core.tests.sample import page\n",
            "src/web/view.py": "page = 1\n",
        })
        with (root / "arch.yml").open("a") as cfg:
            cfg.write('tests: ["src/core/tests/**"]\n')
        self.assertEqual(self.blocking(root), {("TST-01", "src/core/model.py", 1)})
        self.assertEqual(self.verdicts(root, "src/core/tests/sample.py", ["web.view"]), [(True, None)])
        self.assertEqual(self.verdicts(root, "src/core/model.py", ["core.tests.sample"]), [(False, "TST-01")])


class JavaTest(Case):
    def test_fully_qualified_references(self):
        root = self.make("java", {
            "src/main/java/com/shop/core/A.java": """
                package com.shop.core;

                public class A {
                    java.sql.Connection c;
                    Object v = new com.shop.web.View();
                    String s = "com.shop.web.View";
                }
            """,
            "src/main/java/com/shop/web/View.java": "package com.shop.web;\npublic class View {}\n",
        }, core="src/main/java/com/shop/core", web="src/main/java/com/shop/web", forbidden='"java.sql.*"')
        f = "src/main/java/com/shop/core/A.java"
        # new com.shop.web.View() is both an outward dependency and a construction (DEP-04).
        self.assertEqual(self.blocking(root), {("DEP-05", f, 4), ("DEP-01", f, 5), ("DEP-04", f, 5)})
        self.assertEqual(self.verdicts(root, f, ["com.shop.web.View", "java.sql.Connection"]),
                         [(False, "DEP-01"), (False, "DEP-05")])


class ServiceMessagesTest(Case):
    def test_unknown_rule_and_missing_metrics_version(self):
        root = self.make("python", {"src/core/a.py": ""})
        with self.assertRaisesRegex(service.ServiceError, "unknown rule"):
            service.request_exception(root, "FOO-99", "src/core", "a good long reason", "2099-01-01")
        with self.assertRaisesRegex(service.ServiceError, "saved versions: none"):
            service.metrics(root, compare_to="v9")


if __name__ == "__main__":
    unittest.main()


class UsesTest(Case):
    """DEP-04 (inner layer constructs an outer type) and DEP-10 (framework base or annotation)."""

    def test_python(self):
        root = self.make("python", {
            "src/web/__init__.py": "", "src/web/repo.py": "class Repo: pass\n",
            "src/core/__init__.py": "",
            "src/core/a.py": "from web.repo import Repo\nfrom sqlalchemy.orm import DeclarativeBase\n"
                             "class Order(DeclarativeBase):\n    pass\ndef f():\n    return Repo()\n",
            "src/core/d.py": "import importlib\nm = importlib.import_module(name)\n",
        }, forbidden='"sqlalchemy*"')
        got = self.blocking(root)
        self.assertIn(("DEP-04", "src/core/a.py", 6), got)
        self.assertIn(("DEP-10", "src/core/a.py", 3), got)
        notes = service.check(root, scope="full")["notes"]
        self.assertTrue(any("src/core/d.py:2" in n and "dynamic import" in n for n in notes), notes)

    def test_typescript(self):
        root = self.make("typescript", {
            "src/web/repo.ts": "export class Repo {}\n",
            "src/core/a.ts": "import { Repo } from '../web/repo';\nimport { Entity } from 'typeorm';\n"
                             "@Entity()\nexport class A { r = new Repo(); }\n",
        }, forbidden='"typeorm"')
        got = self.blocking(root)
        self.assertIn(("DEP-04", "src/core/a.ts", 4), got)
        self.assertIn(("DEP-10", "src/core/a.ts", 3), got)

    def test_java_same_package_and_annotation(self):
        root = self.make("java", {
            "src/core/A.java": "package shop.core;\nimport jakarta.persistence.Entity;\n@Entity\n"
                               "public class A { Helper h; }\n",
            "src/core/Helper.java": "package shop.core;\npublic class Helper {}\n",
            "src/web/V.java": "package shop.web;\npublic class V {}\n",
        }, forbidden='"jakarta.*"')
        self.assertIn(("DEP-10", "src/core/A.java", 3), self.blocking(root))
        graph, _ = service.build_graph(root, service._load(root), None)
        self.assertIn(("src/core/A.java", "src/core/Helper.java"), {(d.src, d.dst) for d in graph.deps})

    def test_cpp_new_and_macro_include_note(self):
        root = self.make("cpp", {
            "src/web/repo.hpp": "class Repo {};\n",
            "src/core/a.cpp": '#include "../web/repo.hpp"\n#include PLATFORM_H\nvoid f() { auto* r = new Repo(); }\n',
        })
        result = service.check(root, scope="full")
        self.assertIn(("DEP-04", "src/core/a.cpp", 3), {(v["rule"], v["file"], v["line"]) for v in result["blocking"]})
        self.assertTrue(any("PLATFORM_H" in n for n in result["notes"]))


class OutputDetailsTest(Case):
    def test_rule_examples_and_metric_component_field(self):
        r = service.rule("DEP-04")["rules"][0]
        self.assertTrue(r["example"] and r["how_to_fix"])
        root = self.make("python", {"src/core/a.py": "class A: pass\n",
                                    "src/web/b.py": "from core.a import A\n"})
        warnings = service.check(root, scope="full", include=["metrics"])["warnings"]
        met = [w for w in warnings if w["rule"].startswith("MET-0") and w["rule"] != "MET-01"]
        self.assertTrue(met)
        for w in met:
            self.assertTrue(w["component"])
            self.assertFalse(w["file"].startswith("component:"))
