"""MCP protocol tests (in-process client) and exception-request tests.

MCP tests are skipped when the optional MCP SDK is not installed.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import subprocess
import sys
import unittest
from pathlib import Path

from cleararch.core import configstore, service, waivers
from cleararch.domain import config
from tests.test_core import ProjectCase, write

REPO = Path(__file__).resolve().parent.parent

try:
    from mcp import Client, StdioServerParameters

    from cleararch.integrations import mcp_server
    HAVE_MCP = True
except ImportError:
    HAVE_MCP = False

TOOLS = {"arch_context", "arch_can_depend", "arch_check", "arch_metrics", "arch_rule", "arch_request_exception",
         "arch_layout", "arch_record_decision"}


class PackagedRulesTest(unittest.TestCase):
    def test_packaged_copy_matches_docs(self):
        self.assertEqual((REPO / "cleararch" / "data" / "architecture-rules.md").read_text(),
                         (REPO / "docs" / "architecture-rules.md").read_text(),
                         "run: cp docs/architecture-rules.md cleararch/data/")

    def test_rule_lookup(self):
        self.assertEqual(service.rule("dep-07")["rules"][0]["id"], "DEP-07")
        self.assertGreater(len(service.rule("MET")["rules"]), 5)
        with self.assertRaises(service.ServiceError):
            service.rule("XYZ-99")


class WaiverTest(ProjectCase):
    TODAY = dt.date(2026, 12, 10)

    def test_request_then_approve(self):
        r = waivers.request(self.root, "DEP-01", "src/core/entities/order.toy",
                            "legacy call kept until the gateway lands", "2027-03-31", self.TODAY)
        self.assertEqual(r["status"], "pending")
        self.assertEqual(len(waivers.pending(self.root)), 1)
        before = (self.root / "arch.yml").read_text()
        waivers.approve(self.root, r["id"], "Alex", self.TODAY)
        cfg = configstore.load(self.root)
        self.assertEqual([(e.rule, e.path, e.owner) for e in cfg.exceptions],
                         [("DEP-01", "src/core/entities/order.toy", "Alex")])
        self.assertTrue((self.root / "arch.yml").read_text().startswith(before))
        self.assertEqual(waivers.pending(self.root), [])
        with self.assertRaises(waivers.WaiverError):
            waivers.approve(self.root, r["id"], "Alex", self.TODAY)

        # The approved exception now hides the violation.
        write(self.root, "src/core/entities/order.toy", "use src/web/controller.toy\n")
        self.assertEqual(service.check(self.root)["blocking"], [])

    def test_appends_to_existing_exception_list(self):
        write(self.root, "arch.yml", (self.root / "arch.yml").read_text()
              + "exceptions:\n  - {rule: DEP-05, path: src/web, reason: r, owner: o}\n")
        r = waivers.request(self.root, "DEP-01", "src/main", "temporary shortcut for the demo",
                            "2027-01-31", self.TODAY)
        waivers.approve(self.root, r["id"], "Sam", self.TODAY)
        self.assertEqual([e.rule for e in configstore.load(self.root).exceptions], ["DEP-05", "DEP-01"])

    def test_quoting_survives_round_trip(self):
        reason = 'needs "quotes", colons: and # hashes'
        r = waivers.request(self.root, "DEP-01", "src/main", reason, "2027-01-31", self.TODAY)
        waivers.approve(self.root, r["id"], "Li: ops", self.TODAY)
        e = configstore.load(self.root).exceptions[0]
        self.assertEqual((e.reason, e.owner), (reason, "Li: ops"))

    def test_rejects_bad_input(self):
        bad = [("DEP1", "src/main", "a good long reason", "2027-01-01"),
               ("DEP-01", "../x", "a good long reason", "2027-01-01"),
               ("DEP-01", "src/main", "short", "2027-01-01"),
               ("DEP-01", "src/main", "a good long reason", "2026-01-01"),
               ("DEP-01", "src/main", "a good long reason", "soon")]
        for args in bad:
            with self.subTest(args=args), self.assertRaises(waivers.WaiverError):
                waivers.request(self.root, *args, today=self.TODAY)
        with self.assertRaises(waivers.WaiverError):
            waivers.approve(self.root, "../../etc/passwd", "x", self.TODAY)

    def test_reject(self):
        r = waivers.request(self.root, "DEP-01", "src/main", "a good long reason", "2027-01-01", self.TODAY)
        waivers.reject(self.root, r["id"], "Kim")
        self.assertEqual(configstore.load(self.root).exceptions, [])
        self.assertEqual(waivers.pending(self.root), [])


@unittest.skipUnless(HAVE_MCP, "MCP SDK not installed (pip install 'cleararch[mcp]')")
class McpProtocolTest(ProjectCase):
    def call(self, coro_fn):
        async def go():
            async with Client(mcp_server.build()) as c:
                return await coro_fn(c)
        return asyncio.run(go())

    def test_tool_list_annotations_and_schemas(self):
        tools = self.call(lambda c: c.list_tools()).tools
        self.assertEqual({t.name for t in tools}, TOOLS)
        for t in tools:
            with self.subTest(tool=t.name):
                self.assertTrue(t.output_schema, "every tool declares an output schema")
                self.assertEqual(t.annotations.read_only_hint, t.name == "arch_rule")
                self.assertFalse(t.annotations.destructive_hint)
                self.assertTrue(t.description)

    def test_check_structured_and_text(self):
        write(self.root, "src/core/entities/order.toy", "class Order\nuse src/web/controller.toy\n")
        r = self.call(lambda c: c.call_tool("arch_check", {"project_root": str(self.root)}))
        self.assertFalse(r.is_error)
        self.assertFalse(r.structured_content["passed"])
        self.assertEqual(r.structured_content["blocking"][0]["rule"], "DEP-01")
        lines = r.content[0].text.splitlines()
        self.assertTrue(lines[0].startswith("FAILED: 1 blocking"))
        self.assertTrue(lines[1].startswith("DEP-01 src/core/entities/order.toy:2"))
        policy = r.structured_content["guidance"]["blocking"]
        self.assertIn(policy, r.content[0].text)
        for phrase in ("diff", "introduced by this task", "directly related", "recheck",
                       "pre-existing", "architecture", "ask the user", "repeated"):
            self.assertIn(phrase, policy)

    def test_check_summary_retains_review_and_offers_full_detail(self):
        write(self.root, "src/core/entities/order.toy", "class Order\n")
        def check(full):
            r = self.call(lambda c: c.call_tool("arch_check", {"project_root": str(self.root),
                                                              "full_assessment": full}))
            assessment = r.structured_content["standard"]["assessment"]
            if not full:
                self.assertIsNone(assessment["adr"])
                for rule in assessment["rules"]:
                    self.assertIn(rule["id"], r.content[0].text)
            return assessment

        compact, full = check(False), check(True)
        self.assertTrue(full["adr"])
        self.assertTrue(all(item in full["checklist"] for item in compact["checklist"]))
        for key in ("overview", "review", "settled"):
            self.assertEqual(compact[key], full[key])
        self.assertNotIn("evidence_files", compact)
        self.assertIn("evidence_files", full)
        self.assertLess(len(compact["rules"]), len(full["rules"]))
        self.assertEqual([r["id"] for r in compact["rules"]],
                         [r["id"] for r in full["rules"] if r["status"] in ("fail", "warn")])

    def test_repeated_check_keeps_failure_evidence_and_action(self):
        path = "src/core/entities/order.toy"
        write(self.root, path, "class Order\nuse src/web/controller.toy\n")
        service.write_baseline(self.root)
        for _ in range(2):
            r = self.call(lambda c: c.call_tool("arch_check", {"project_root": str(self.root)}))
            data = r.structured_content
            self.assertTrue(data["passed"])
            self.assertIn("baseline: DEP-01 " + path + ":2", r.content[0].text)
            self.assertEqual(set(data["guidance"]), {"report"})
            policy = data["guidance"]["report"]
            self.assertIn(policy, r.content[0].text)
            for phrase in ("Non-blocking", "report", "user", "location", "impact", "suggestion",
                           "without waiting", "refactor"):
                self.assertIn(phrase, policy)
            self.assertNotIn("Fix blockers", r.content[0].text)
            rules = data["standard"]["assessment"]["rules"]
            rule = next(item for item in rules if item["id"] == "DEP-01")
            self.assertNotEqual(rule["summary"], "unchanged")
            self.assertIn(path, rule["evidence"][0])

    def test_one_rule_can_require_both_blocker_triage_and_baseline_reporting(self):
        path = "src/core/entities/order.toy"
        write(self.root, path, "class Order\nuse src/web/controller.toy\n")
        service.write_baseline(self.root)
        write(self.root, path, "class Order\nuse src/web/controller.toy\nuse src/main/main.toy\n")
        r = self.call(lambda c: c.call_tool("arch_check", {"project_root": str(self.root)}))
        data = r.structured_content
        self.assertFalse(data["passed"])
        self.assertEqual([(v["rule"], v["line"]) for v in data["blocking"]], [("DEP-01", 3)])
        self.assertEqual(set(data["guidance"]), {"blocking", "report"})
        self.assertIn("baseline: DEP-01 " + path + ":2", r.content[0].text)
        for policy in data["guidance"].values():
            self.assertIn(policy, r.content[0].text)

    def test_same_result_as_cli_service(self):
        write(self.root, "src/core/entities/order.toy", "lib sqlite3\nuse src/main/main.toy\n")
        direct = service.check(self.root)
        r = self.call(lambda c: c.call_tool("arch_check", {"project_root": str(self.root)}))
        self.assertEqual(r.structured_content["blocking"], direct["blocking"])

    def test_context_can_depend_rule_metrics(self):
        root = str(self.root)

        async def go(c):
            return (await c.call_tool("arch_context", {"project_root": root, "paths": ["src/web/controller.toy"]}),
                    await c.call_tool("arch_can_depend", {"project_root": root, "source": "src/core/usecases/place.toy",
                                                          "targets": ["src/web/controller.toy", "json"]}),
                    await c.call_tool("arch_rule", {"rule_id": "DEP-02"}),
                    await c.call_tool("arch_metrics", {"project_root": root}))
        ctx, dep, rule, met = self.call(go)
        self.assertEqual(ctx.structured_content["paths"][0]["component"], "web")
        self.assertEqual([x["allowed"] for x in dep.structured_content["results"]], [False, True])
        self.assertEqual(rule.structured_content["rules"][0]["id"], "DEP-02")
        self.assertIn("web", met.structured_content["components"])

    def test_errors_are_tool_errors(self):
        async def go(c):
            return (await c.call_tool("arch_check", {"project_root": "relative"}),
                    await c.call_tool("arch_context", {"project_root": str(self.root), "paths": ["../x"]}),
                    await c.call_tool("arch_check", {"project_root": str(self.root), "scope": "bogus"}))
        for r in self.call(go):
            self.assertTrue(r.is_error)

    def test_request_exception_does_not_touch_config(self):
        before = (self.root / "arch.yml").read_text()
        r = self.call(lambda c: c.call_tool("arch_request_exception", {
            "project_root": str(self.root), "rule": "DEP-01", "path": "src/main",
            "reason": "needed for the migration window", "expires": "2099-01-01"}))
        self.assertFalse(r.is_error)
        self.assertEqual(r.structured_content["status"], "pending")
        self.assertEqual((self.root / "arch.yml").read_text(), before)

    def test_resources_and_prompt(self):
        async def go(c):
            return (await c.read_resource("cleararch://rules"),
                    await c.read_resource("cleararch://rules/MET-03"),
                    await c.get_prompt("arch_self_review"))
        doc, one, prompt = self.call(go)
        self.assertIn("DEP-01", doc.contents[0].text)
        self.assertIn("MET-03", one.contents[0].text)
        self.assertIn("CMP-01", prompt.messages[0].content.text)

    def test_stdio_subprocess(self):
        params = StdioServerParameters(command=sys.executable, args=["-m", "cleararch", "mcp"],
                                       env={**os.environ, "PYTHONPATH": str(REPO)})

        async def go():
            async with Client(params) as c:
                return await c.call_tool("arch_check", {"project_root": str(self.root)})
        r = asyncio.run(go())
        self.assertFalse(r.is_error)
        self.assertTrue(r.structured_content["passed"])


class CliExceptionTest(ProjectCase):
    def test_cli_list_and_approve(self):
        r = service.request_exception(self.root, "DEP-01", "src/main", "needed during migration", "2099-01-01")
        env = {**os.environ, "PYTHONPATH": str(REPO)}
        run = lambda *a: subprocess.run([sys.executable, "-m", "cleararch", "exception", *a, "--root", str(self.root)],
                                        capture_output=True, text=True, env=env)
        self.assertIn(r["id"], run("list").stdout)
        self.assertEqual(run("approve", r["id"]).returncode, 2)  # --owner missing
        ok = run("approve", r["id"], "--owner", "Pat")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(configstore.load(self.root).exceptions[0].owner, "Pat")
