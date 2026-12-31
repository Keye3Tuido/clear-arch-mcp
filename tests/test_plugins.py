"""End-to-end tests of the bundled language plugins through core.service.

Each case builds a small layered project in a temporary git repository with one clean
dependency, one outward dependency (DEP-01), one forbidden library (DEP-05) and one
abstract type, then checks what the service reports.
"""
from __future__ import annotations

import os
import tempfile
import textwrap
import unittest
from pathlib import Path

from cleararch.core import ports, service
from cleararch.infra import plugin_results
from tests.test_core import git

LAYOUT = """\
version: 1
languages: [{langs}]
layers: [core, web]
components:
  - {{ name: core, layer: core, path: {core} }}
  - {{ name: web,  layer: web,  path: {web} }}
forbidden:
  core: [{forbidden}]
ignore: [{ignore}]
"""


class PluginResultsTest(unittest.TestCase):
    def test_malformed_graph_cannot_become_architecture_evidence(self):
        for field, value in [
            ("files", "a.py"), ("files", ["C:\\outside.py"]), ("files", ["."]),
            ("deps", [None]), ("symbols", [{"file": "a", "name": "A", "abstract": "false"}]),
            ("facts", [{"file": "a", "kind": "signature", "detail": {"types": [[]]}}]),
            ("facts", [{"file": "a", "kind": "branches", "detail": "bad"}]),
            ("uses", [{"from": "a", "external": [None]}]), ("external", {}),
            ("notes", [{"file": "a", "message": "x", "line": -1}]), ("api", True),
        ]:
            with self.subTest(field=field), self.assertRaises(ports.PluginError):
                plugin_results.parse_graph(Path.cwd(), {"api": 1, field: value})

    def test_invalid_checks_and_resolutions_use_plugin_error(self):
        for line in ("bad", None, True, 1.5, -1):
            with self.subTest(line=line), self.assertRaises(ports.PluginError):
                plugin_results.parse_checks(Path.cwd(), [
                    {"file": "a", "rule": "X", "message": "bad", "line": line}])
        for data in ({"external": False}, {"file": []}, {"ambiguous": [None, "x"]}):
            with self.subTest(data=data), self.assertRaises(ports.PluginError):
                plugin_results.parse_resolutions(Path.cwd(), {"results": [{"spec": "x", **data}]})

    def test_all_response_types_reject_escaping_paths(self):
        root = Path("/project")
        bad = "../foreign.py"
        for parser, data in [
            (plugin_results.parse_graph, {"api": 1, "files": [bad]}),
            (plugin_results.parse_checks, [{"file": bad, "rule": "X", "message": "unsafe"}]),
            (plugin_results.parse_resolutions, {"results": [{"spec": "x", "file": bad}]}),
        ]:
            with self.subTest(parser=parser.__name__), self.assertRaisesRegex(ports.PluginError, "escapes"):
                parser(root, data)


class PluginCase(unittest.TestCase):
    langs = ""
    core = "src/core"
    web = "src/web"
    forbidden = ""
    ignore = ""
    files: dict[str, str] = {}
    # (file, line) pairs expected per rule.
    expect_blocking: set[tuple[str, str, int]] = set()
    abstract: set[str] = set()
    concrete: set[str] = set()

    def setUp(self):
        if type(self) is PluginCase:
            self.skipTest("base class")
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self._env = os.environ.pop("CLEARARCH_PLUGIN_PATH", None)  # use bundled plugins only
        (self.root / "arch.yml").write_text(LAYOUT.format(langs=self.langs, core=self.core, web=self.web,
                                                          forbidden=self.forbidden, ignore=self.ignore))
        for rel, text in self.files.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(textwrap.dedent(text).lstrip("\n"))
        git(self.root, "init", "-q")

    def tearDown(self):
        if self._env is not None:
            os.environ["CLEARARCH_PLUGIN_PATH"] = self._env
        self._tmp.cleanup()

    def test_full_check(self):
        result = service.check(self.root, scope="full", include=["deps", "metrics"])
        got = {(v["rule"], v["file"], v["line"]) for v in result["blocking"]}
        self.assertEqual(got, self.expect_blocking)
        graph, _ = service.build_graph(self.root, service._load(self.root), None)
        kinds = {s.name: s.abstract for s in graph.symbols}
        for name in self.abstract:
            self.assertTrue(kinds.get(name), f"{name} should be abstract: {kinds}")
        for name in self.concrete:
            self.assertIs(kinds.get(name), False, f"{name} should be concrete: {kinds}")

    def test_incremental_matches_full_for_changed_file(self):
        bad = {f for _, f, _ in self.expect_blocking}
        result = service.check(self.root, scope="files", files=sorted(bad))
        got = {(v["rule"], v["file"], v["line"]) for v in result["blocking"]}
        self.assertEqual(got, self.expect_blocking)


class SourceReadTest(unittest.TestCase):
    def test_web_root_imports_keep_the_full_external_name(self):
        host = service.ports.plugins()
        available = host.discover()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for lang, file in (("typescript", "app.ts"), ("javascript", "app.js")):
                with self.subTest(language=lang):
                    (root / file).write_text('import "/vendor/mod.js";')
                    graph = host.extract(available[lang], root, [file])
                    self.assertEqual([ref.name for ref in graph.external], ["/vendor/mod.js"])

    def test_missing_source_is_not_silently_treated_as_empty(self):
        host = service.ports.plugins()
        plugins = host.discover()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            for name, suffix in (("c", "c"), ("cpp", "cpp"), ("java", "java"), ("python", "py"),
                                 ("javascript", "js"), ("typescript", "ts")):
                with self.subTest(language=name):
                    rel = "lost." + suffix
                    path = root / rel
                    path.touch()
                    self.assertFalse(host.extract(plugins[name], root, [rel]).notes)
                    path.unlink()  # file removed between listing and reading
                    failed = host.extract(plugins[name], root, [rel])
                    self.assertTrue(any(n["file"] == rel and "could not read" in n["message"]
                                        for n in failed.notes), failed.notes)
                    path.touch()
                    self.assertFalse(host.extract(plugins[name], root, [rel]).notes)


class CppTest(PluginCase):
    langs = "cpp"
    forbidden = '"sqlite3*", "QtWidgets*"'
    files = {
        "src/core/include/core/order_repo.h": """
            #pragma once
            #include <string>
            class OrderRepo {
            public:
                virtual ~OrderRepo() = default;
                virtual void save(const std::string& id) = 0;
            };
        """,
        "src/core/place_order.cpp": """
            #include "core/order_repo.h"
            #include "../web/view.hpp"
            #include <sqlite3.h>
            // #include "../web/ignored.hpp"
            class PlaceOrder { public: void run(); };
        """,
        "src/web/view.hpp": """
            #include "core/order_repo.h"
            class View : public OrderRepo { public: void save(const std::string&) override {} };
        """,
    }
    expect_blocking = {("DEP-01", "src/core/place_order.cpp", 2), ("DEP-05", "src/core/place_order.cpp", 3)}
    abstract = {"OrderRepo"}
    concrete = {"PlaceOrder", "View"}

    def test_cycle(self):
        # The outward include closes a core <-> web cycle; it is reported once, as DEP-01.
        result = service.check(self.root, scope="full", include=["cycles"])
        self.assertNotIn("DEP-02", {v["rule"] for v in result["blocking"]})
        # A cycle between directories of one component is DEP-02.
        (self.root / "src/web/a").mkdir()
        (self.root / "src/web/b").mkdir()
        (self.root / "src/web/a/x.hpp").write_text('#include "../b/y.hpp"\n')
        (self.root / "src/web/b/y.hpp").write_text('#include "../a/x.hpp"\n')
        result = service.check(self.root, scope="full", include=["cycles"])
        cycle = [v for v in result["blocking"] if v["rule"] == "DEP-02"]
        self.assertEqual([(v["file"], v["line"]) for v in cycle], [("src/web/a/x.hpp", 1)])
        self.assertIn("src/web/b/y.hpp:1 -> src/web/a/x.hpp", cycle[0]["message"])

    def test_header_lookup_cache_respects_relative_paths_and_angle_brackets(self):
        for folder in ("core", "web"):
            (self.root / f"src/{folder}/local.h").write_text("// local")
            (self.root / f"src/{folder}/a.cpp").write_text('#include "local.h"\n#include <local.h>\n')
        graph, _ = service.build_graph(self.root, service._load(self.root), None)
        self.assertEqual({(d.src, d.dst) for d in graph.deps if d.src.endswith("/a.cpp")},
                         {(f"src/{f}/a.cpp", f"src/{f}/local.h") for f in ("core", "web")})
        self.assertEqual(sum(e.name == "local.h" for e in graph.external), 2)

    def test_platform_macro(self):
        (self.root / "src/core/platform.cpp").write_text("#if defined(_WIN32)\nint x;\n#endif\n")
        result = service.check(self.root, scope="files", files=["src/core/platform.cpp"])
        self.assertEqual([(v["rule"], v["subject"]) for v in result["blocking"]], [("EMB-03", "_WIN32")])


class CTest(PluginCase):
    langs = "c"
    forbidden = '"windows.h", "sys/*"'
    files = {
        "src/core/storage.h": """
            typedef struct { int (*open)(const char *name); void (*close)(int fd); } Storage;
        """,
        "src/core/order.c": """
            #include "storage.h"
            #include "../web/page.h"
            #include <sys/socket.h>
            struct Order { int id; };
        """,
        "src/web/page.h": "struct Page { int n; };\n",
    }
    expect_blocking = {("DEP-01", "src/core/order.c", 2), ("DEP-05", "src/core/order.c", 3)}
    abstract = {"Storage"}
    concrete = {"Order", "Page"}


class PythonTest(PluginCase):
    langs = "python"
    core = "src/shop/core"
    web = "src/shop/web"
    forbidden = '"sqlalchemy*", "flask"'
    ignore = '"src/shop/__init__.py"'
    files = {
        "src/shop/__init__.py": "",
        "src/shop/core/__init__.py": "",
        "src/shop/core/ports.py": """
            from typing import Protocol
            class OrderRepo(Protocol):
                def save(self, order_id: str) -> None: ...
        """,
        "src/shop/core/place.py": """
            from .ports import OrderRepo
            from shop.web import views
            import sqlalchemy.orm
            class PlaceOrder:
                pass
        """,
        "src/shop/web/__init__.py": "",
        "src/shop/web/views.py": "from shop.core.ports import OrderRepo\n",
    }
    expect_blocking = {("DEP-01", "src/shop/core/place.py", 2), ("DEP-05", "src/shop/core/place.py", 3)}
    abstract = {"OrderRepo"}
    concrete = {"PlaceOrder"}


class JavaTest(PluginCase):
    langs = "java"
    core = "src/main/java/com/shop/core"
    web = "src/main/java/com/shop/web"
    forbidden = '"java.sql.*", "org.springframework*"'
    files = {
        "src/main/java/com/shop/core/OrderRepo.java": """
            package com.shop.core;

            public interface OrderRepo { void save(String id); }
        """,
        "src/main/java/com/shop/core/PlaceOrder.java": """
            package com.shop.core;

            import com.shop.web.OrderView;
            import java.sql.Connection;

            public class PlaceOrder {
                private final OrderRepo repo;
                PlaceOrder(OrderRepo repo) { this.repo = repo; }
            }
        """,
        "src/main/java/com/shop/web/OrderView.java": """
            package com.shop.web;

            import com.shop.core.OrderRepo;

            public class OrderView {}
        """,
    }
    expect_blocking = {("DEP-01", "src/main/java/com/shop/core/PlaceOrder.java", 3),
                       ("DEP-05", "src/main/java/com/shop/core/PlaceOrder.java", 4)}
    abstract = {"OrderRepo"}
    concrete = {"PlaceOrder", "OrderView"}


class TypeScriptTest(PluginCase):
    langs = "typescript"
    forbidden = '"express", "react*"'
    files = {
        "tsconfig.json": '{\n  // aliases\n  "compilerOptions": { "baseUrl": ".", "paths": { "@web/*": ["src/web/*"] } }\n}\n',
        "src/core/ports.ts": "export interface OrderRepo { save(id: string): void }\n",
        "src/core/place.ts": """
            import type { OrderRepo } from './ports.js';
            import { View } from '@web/view';
            import express from 'express';
            const note = `import x from 'not-real'`;
            export class PlaceOrder {}
        """,
        "src/web/view.ts": "import { OrderRepo } from '../core/ports';\nexport class View {}\n",
    }
    expect_blocking = {("DEP-01", "src/core/place.ts", 2), ("DEP-05", "src/core/place.ts", 3)}
    abstract = {"OrderRepo"}
    concrete = {"PlaceOrder", "View"}


class JavaScriptTest(PluginCase):
    langs = "javascript"
    forbidden = '"express", "pg"'
    files = {
        "src/core/place.js": """
            const { render } = require('../web/view');
            const pg = require('pg');
            const pattern = /require\\('fake'\\)/;
            class PlaceOrder {}
            module.exports = { PlaceOrder };
        """,
        "src/core/rules.mjs": "export const limit = 3;\n",
        "src/web/view.js": "import { limit } from '../core/rules.mjs';\nexport function render() {}\n",
    }
    expect_blocking = {("DEP-01", "src/core/place.js", 1), ("DEP-05", "src/core/place.js", 2)}
    concrete = {"PlaceOrder"}


class MixedLanguagesTest(unittest.TestCase):
    """C and C++ both claim *.h; the higher-priority cpp plugin must analyse it, once."""

    def test_header_claimed_once(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            (root / "arch.yml").write_text(LAYOUT.format(langs="c, cpp", core="src/core", web="src/web",
                                                         forbidden="", ignore=""))
            (root / "src/core").mkdir(parents=True)
            (root / "src/web").mkdir(parents=True)
            (root / "src/core/a.h").write_text('#include "../web/b.h"\n')
            (root / "src/core/main.c").write_text('#include "a.h"\n')
            (root / "src/web/b.h").write_text("struct B { int x; };\n")
            env = os.environ.pop("CLEARARCH_PLUGIN_PATH", None)
            try:
                result = service.check(root, scope="full")
            finally:
                if env is not None:
                    os.environ["CLEARARCH_PLUGIN_PATH"] = env
            self.assertEqual([(v["rule"], v["file"]) for v in result["blocking"]], [("DEP-01", "src/core/a.h")])


if __name__ == "__main__":
    unittest.main()
