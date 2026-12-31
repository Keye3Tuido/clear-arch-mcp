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
from cleararch.domain.model import Violation
from tests.test_core import ProjectCase, git, write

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
    def test_history_hotspots_keep_their_boundaries(self):
        graph, _ = service.build_graph(REPO, configstore.load(REPO), None)
        edges = {(dep.src, dep.dst) for dep in graph.deps}
        def imports(path):
            return {dst.removeprefix("cleararch/") for src, dst in edges if src == "cleararch/" + path}
        # CLI delegates maintenance through a command set. Only wiring starts the optional SDK.
        self.assertIn("integrations/mcp_server.py", imports("wiring.py"))
        self.assertEqual({f for f in imports("commands.py") if f.startswith("integrations/")},
                         {"integrations/maintenance.py"})
        self.assertIn("core/project.py", imports("core/service.py"))
        self.assertIn("core/preflight.py", imports("core/service.py"))
        self.assertIn("domain/assessment_report.py", imports("domain/assessment.py"))
        self.assertIn("domain/rules.py", imports("core/checks.py"))
        self.assertFalse(any(f.startswith("domain/") for f in imports("core/service.py")))
        self.assertIn("domain/assessment.py", imports("core/assess.py"))
        for path in ("adapters/output.py", "adapters/cli.py", "integrations/mcp_server.py",
                     "plugins/languages/python/extract.py"):
            self.assertFalse(imports(path) & {"core/service.py", "core/assess.py", "core/compliance.py",
                                              "domain/assessment.py"}, path)
        self.assertNotIn("domain/version.py", imports("integrations/mcp_server.py"))
        self.assertFalse(imports("core/service.py") & {"domain/assessment.py", "domain/metrics.py",
                                                       "plugins/languages/python/extract.py"})

    def test_transport_does_not_depend_on_cli_or_project_implementation(self):
        server = "cleararch/integrations/mcp_server.py"
        graph, _ = service.build_graph(REPO, configstore.load(REPO), [server])
        imports = {dep.dst for dep in graph.deps if dep.src == server}
        self.assertIn("cleararch/adapters/reports.py", imports)
        self.assertFalse(imports & {"cleararch/core/service.py", "cleararch/core/navigation.py",
                                    "cleararch/adapters/output.py", "cleararch/adapters/project_commands.py"})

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
    def test_verified_history_is_visible_and_staged_regression_reopens(self):
        from tests.test_assessment import mk, rules_of
        model, page = "src/domain/model.py", "src/web/a.py"
        root = mk({model: "class Order: pass", page: "class View: pass"})
        service.layout(root, confirm=True)
        for n in range(2):
            for path in (model, page):
                with (root / path).open("a") as stream:
                    stream.write(f"\n# change {n}\n")
            git(root, "add", "arch.yml", "src")
            git(root, "commit", "-qm", f"joint change {n}")

        async def exercise(client):
            async def call(tool, **params):
                result = await client.call_tool(tool, {"project_root": str(root), **params})
                self.assertFalse(result.is_error, result.content)
                return result
            active = rules_of((await call("arch_check")).structured_content)
            items = [{"rule": rid, "decision": "Checked the two independent classes",
                      "reason": "No shared implementation or dependency after split",
                      "review_token": active[rid]["review_token"]} for rid in ("CMP-02", "DEC-03")]
            await call("arch_record_decision", decisions=items)
            original = (root / page).read_text()
            write(root, page, "from domain.model import Order\n")
            git(root, "add", page)
            write(root, page, original)
            for scope in ("changed", "staged", "full"):
                result = await call("arch_check", scope=scope, full_assessment=scope == "full")
                rules = rules_of(result.structured_content)
                for rid in ("CMP-02", "DEC-03"):
                    self.assertEqual(rules[rid]["status"], "warn" if scope == "staged" else "info")
                    report = result.structured_content["user_report"]
                    self.assertEqual(f"- [{rid}]" in report, scope == "staged")
                    if scope == "staged":
                        self.assertIn(" — " + rules[rid]["summary"], report)
                    self.assertIn(("warning: " if scope == "staged" else "reviewed: ") + rid, result.content[0].text)
                    for line in rules[rid]["evidence"]:
                        self.assertIn(line, result.content[0].text)
        self.call(exercise)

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

    def test_facts_survive_compact_protocol_and_baseline(self):
        write(self.root, "src/core/entities/order.toy", "use src/web/controller.toy\n")
        service.write_baseline(self.root)
        for tool in ("arch_context", "arch_check"):
            r = self.call(lambda c: c.call_tool(tool, {"project_root": str(self.root)}))
            facts = r.structured_content["architecture"]
            self.assertEqual(facts["policy"]["debt"], 1)
            self.assertIn("1 baseline", r.content[0].text)
            self.assertIn("order-entities", facts["component_cycles"][0])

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

    def test_deletion_only_reports_index_debt_despite_unstaged_edits(self):
        path = "src/core/entities/order.toy"
        write(self.root, path, "use src/web/controller.toy\n")
        git(self.root, "add", path)
        git(self.root, "commit", "-qm", "existing debt")
        git(self.root, "rm", "-q", "src/main/main.toy")
        write(self.root, path, "class Order\n")
        write(self.root, "arch.yml", "unfinished: [\n")
        for full in (False, True):
            result = self.call(lambda c: c.call_tool("arch_check", {
                "project_root": str(self.root), "scope": "staged", "full_assessment": full}))
            self.assertFalse(result.is_error, result.content)
            data = result.structured_content
            self.assertTrue(data["passed"])
            self.assertEqual(data["files_checked"], 0)
            self.assertIn("report", data["guidance"])
            self.assertIn(f"DEP-01 {path}:1", result.content[0].text)
            self.assertIsNone(data["standard"]["assessment"]["adr"])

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

    def test_default_check_shows_every_candidate_and_long_evidence(self):
        from unittest.mock import patch
        long_path = "src/web/" + "nested/" * 38 + "last.toy"
        write(self.root, long_path, "class Last\n")
        paths = ["src/core/entities/order.toy", "src/core/usecases/place.toy", long_path, "src/main/main.toy"]
        with patch.object(service.ports.vcs(), "commits", return_value=[paths] * 3):
            for full in (False, True, False):
                result = self.call(lambda c: c.call_tool("arch_check", {
                    "project_root": str(self.root), "full_assessment": full, "refresh_adr": False}))
                data = result.structured_content
                self.assertTrue(data["passed"])
                self.assertIn("report", data["guidance"])
                alerts = {r["id"]: r for r in data["standard"]["assessment"]["rules"]}
                self.assertEqual(len(alerts["DEC-03"]["evidence"]), 4)
                self.assertEqual(len(alerts["CMP-02"]["evidence"]), 6)
                self.assertIn(long_path, result.content[0].text)
                for rule in ("DEC-03", "CMP-02"):
                    for item in alerts[rule]["evidence"]:
                        self.assertIn(item, result.content[0].text)

    def test_plugin_warnings_survive_clean_tree_and_compact_mode(self):
        from unittest.mock import patch
        path = "src/core/entities/order.toy"
        warnings = [Violation("CUSTOM", path, n, "shared", f"warning number {n}", severity="warning")
                    for n in range(1, 23)]
        with patch.object(service.ports.plugins(), "checks", return_value=warnings):
            for full in (False, True, False):
                result = self.call(lambda c: c.call_tool("arch_check", {
                    "project_root": str(self.root), "full_assessment": full, "refresh_adr": False}))
                data = result.structured_content
                self.assertTrue(data["passed"])
                self.assertEqual(data["files_checked"], 0)
                self.assertEqual(data["warnings"], [])
                self.assertIn("report", data["guidance"])
                rows = data["standard"]["findings"]
                self.assertEqual([r["line"] for r in rows if r["rule"] == "CUSTOM"], list(range(1, 23)))
                self.assertIn("title", data["guidance"]["report"])
                self.assertIn("summary", data["guidance"]["report"])
                for v in warnings:
                    self.assertIn(f"- [CUSTOM] Custom rule — {path}:{v.line} — {v.message}", data["user_report"])
                    self.assertIn(f"{path}:{v.line} {v.message}", result.content[0].text)

    def test_no_adapter_is_not_a_tool_error_or_approval(self):
        child = self.root / "ruby"
        write(child, "lib/demo.rb", "puts :hi")
        git(child, "init", "-q")
        for name, args in (("arch_context", {"query": "demo"}), ("arch_check", {}),
                           ("arch_can_depend", {"source": "lib/demo.rb", "targets": ["json"]})):
            response = self.call(lambda c: c.call_tool(name, {"project_root": str(child), **args}))
            self.assertFalse(response.is_error)
            self.assertIn("Ruby", response.content[0].text)
            self.assertIn("No reply means no adapter", response.content[0].text)
            data = response.structured_content
            if name == "arch_check":
                self.assertIsNone(data["passed"])
                self.assertEqual(data["blocking"], [])
            if name == "arch_can_depend":
                self.assertIsNone(data["results"][0]["allowed"])
        self.assertFalse((child / "arch.yml").exists())

    def test_unsupported_adapter_question_is_visible_in_context_and_check(self):
        write(self.root, "client/App.kt", "class App")
        for tool in ("arch_context", "arch_check"):
            result = self.call(lambda c: c.call_tool(tool, {"project_root": str(self.root)}))
            self.assertFalse(result.is_error)
            coverage = result.structured_content["architecture"]["coverage"]
            self.assertEqual(coverage["unsupported"][0]["examples"], ["client/App.kt"])
            self.assertIn("Kotlin", coverage["adapter_question"])
            self.assertIn(coverage["adapter_question"], result.content[0].text)
            if tool == "arch_check":
                self.assertIn("create adapters", result.structured_content["user_report"])
                self.assertNotIn("toy", coverage["adapter_question"])

    def test_large_result_keeps_exact_counts_and_bounded_evidence(self):
        from unittest.mock import patch
        path = "src/core/entities/order.toy"
        rows = [Violation("CUSTOM", path, n, "item", "a" * 250, severity="warning") for n in range(1, 501)]
        rows.append(Violation("LAST", path, 501, "late", "different risk", severity="warning"))
        with patch.object(service.ports.plugins(), "checks", return_value=rows):
            result = self.call(lambda c: c.call_tool("arch_check", {"project_root": str(self.root)}))
            data = result.structured_content
            self.assertIn("CUSTOM × 500", data["user_report"])
            self.assertIn(f"- [LAST] Custom rule — {path}:501 — different risk", data["user_report"])
            self.assertIn("(+499 other locations)", data["user_report"])
            self.assertIn(data["user_report"], result.content[0].text)
            self.assertGreaterEqual(data["detail_totals"]["$.standard.findings"], 500)
            self.assertLess(len(data["standard"]["findings"]), 500)
            self.assertLess(len(result.content[0].text), 10000)
            full = self.call(lambda c: c.call_tool("arch_check", {
                "project_root": str(self.root), "full_assessment": True, "refresh_adr": False}))
            self.assertEqual(len([v for v in full.structured_content["standard"]["findings"]
                                  if v["rule"] == "CUSTOM"]), 500)

    def test_preflight_fallback_reaches_mcp_text_and_data(self):
        from unittest.mock import patch
        host = service.ports.plugins()
        with patch.object(host, "resolve", side_effect=service.ports.PluginError("missing resolver")):
            r = self.call(lambda c: c.call_tool("arch_can_depend", {
                "project_root": str(self.root), "source": "src/web/controller.toy", "targets": ["library"]}))
        self.assertTrue(r.structured_content["results"][0]["allowed"])
        self.assertIn("missing resolver", r.content[0].text)
        self.assertIn("missing resolver", " ".join(r.structured_content["notes"]))

    def test_same_result_as_cli_service(self):
        write(self.root, "src/core/entities/order.toy", "lib sqlite3\nuse src/main/main.toy\n")
        direct = service.check(self.root)
        r = self.call(lambda c: c.call_tool("arch_check", {"project_root": str(self.root)}))
        self.assertEqual(r.structured_content["blocking"], direct["blocking"])

    def test_guidance_maintenance_is_deferred_and_failure_does_not_stop_checks(self):
        from unittest.mock import patch
        with patch.dict(mcp_server._UPDATE, clear=True), patch.dict(os.environ), \
                patch.object(mcp_server, "_GUIDANCE_NOTES", []), \
                patch.object(mcp_server.threading, "Thread") as worker, \
                patch.object(mcp_server.updates, "sync_guidance", side_effect=OSError("busy")) as sync:
            os.environ.pop("CLEARARCH_NO_UPDATE", None)
            self.assertEqual(mcp_server._update_note(), [])
            sync.assert_not_called()
            worker.call_args.kwargs["target"]()
            self.assertIn("busy", mcp_server._update_note()[0])
            self.assertEqual(mcp_server._update_note(), [])
            worker.return_value.start.assert_called_once()

    def test_context_includes_update_in_both_outputs(self):
        from unittest.mock import patch
        note = "Update installed. Restart to load it."
        with patch.object(mcp_server, "_update_note", return_value=[note]):
            result = self.call(lambda c: c.call_tool("arch_context", {
                "project_root": str(self.root), "paths": ["src/web/controller.toy"]}))
        self.assertFalse(result.is_error)
        self.assertEqual(result.content[0].text.count(note), 1)
        self.assertEqual(result.structured_content["notes"].count(note), 1)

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
