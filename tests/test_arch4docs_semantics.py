"""Semantic evidence is scoped, reversible, and exposed by the same MCP use cases as code."""
import asyncio
import json
import os
import sys
import unittest
from unittest.mock import patch

from cleararch.adapters import reports
from cleararch.core import history, service
from cleararch.infra import plugins
from tests.test_arch4docs import Documents
from tests.test_core import git

try:
    from mcp import Client, StdioServerParameters
except ImportError:
    Client = None


def unit(view, name, line):
    row = next(x for x in view["units"] if x["file"] == name and x["line"] == line)
    return {k: row[k] for k in ("file", "line", "hash")}


def decision(src, dst, kind="uses", **kwargs):
    return {"rule": "CMP-06", "decision": "The example consumes the product limit.",
            "reason": "The quoted limit is defined by the policy.",
            "doc_relations": [{"source": src, "target": dst, "subject": "limit for basic plan",
                               "kind": kind, **kwargs}]}


class Semantics(Documents):
    def test_reference_in_a_sibling_section_is_part_of_the_source_evidence(self):
        body = "# Plan\n\n## Charge\n\nRequires: [policy][x]\n\n## Notes\n\n[x]: old.md\n\n[unused]: old.md\n"
        self.write("guide.md", body)
        self.write("old.md", "# Policy\n\nquota: 3\n")
        self.write("new.md", "# Policy\n\nquota: 7\n")
        view = self.view()
        item = decision(unit(view, "guide.md", 5), unit(view, "old.md", 3))
        service.record_decisions(self.root, [item])
        self.write("guide.md", body.replace("[unused]: old", "[unused]: new"))
        self.assertEqual(self.view()["relations"][0]["status"], "confirmed")
        self.write("guide.md", body.replace("[x]: old", "[x]: new"))
        self.assertEqual(self.view()["relations"][0]["status"], "stale")
        self.assertEqual([(e.kind, e.dst) for e in self.graph()[0].deps], [("doc_uses", "new.md")])
        self.assertIn("BND-05", self.check(scope="files", files=["guide.md"])["self_review"])
        with self.assertRaisesRegex(service.ServiceError, "stale"):
            service.record_decisions(self.root, [item])

    def test_blank_line_ending_a_quote_changes_paragraph_authority(self):
        body = "# Plan\n\n> A proposed plan\nquota defaults to 5.\n"
        self.write("policy.md", body)
        self.write("example.md", "Request number six.")
        view = self.view()
        point = next(u for u in view["units"] if u["file"] == "policy.md" and u["line"] <= 4 <= u["end"])
        service.record_decisions(self.root, [decision(unit(view, "example.md", 1),
                                                       unit(view, "policy.md", point["line"]))])
        self.write("policy.md", body.replace("\nquota", "\n\nquota"))
        self.assertEqual(self.view()["relations"][0]["status"], "stale")
        self.assertFalse(self.graph()[0].deps)

    def test_moved_identical_text_does_not_capture_a_different_paragraph(self):
        body = "# Users\n\nBasic.\n\nValid.\n\nPaid.\n\nValid.\n"
        self.write("plan.md", body)
        self.write("app.md", "Paid users only.")
        view = self.view()
        service.record_decisions(self.root, [decision(unit(view, "app.md", 1), unit(view, "plan.md", 9))])
        self.write("plan.md", body.replace("Users\n", "Users\n\n\n\n\n"))
        relation = self.view()["relations"][0]
        self.assertTrue(relation["status"] == "stale" or relation["target_line"] == 13, relation)

    def test_deleting_last_document_preserves_the_code_endpoint_for_retirement(self):
        self.write("app.py", "def send(timeout=3): pass\n")
        policy = self.write("plan.md", "# API\n\nRequest timeout.\n")
        view = self.view("app.py", "plan.md")
        src = {"file": "app.py", "line": 1, "hash": view["code"][0]["hash"]}
        service.record_decisions(self.root, [decision(src, unit(view, "plan.md", 3))])
        self.commit()
        policy.unlink()
        for scope in ("full", "changed"):
            with self.subTest(scope=scope):
                result = self.check(scope=scope)
                a = result["standard"]["assessment"]
                bnd = next(row for row in a["rules"] if row["id"] == "BND-05")
                self.assertEqual(bnd["arch4docs"]["count"], 1)
                self.assertEqual(a["evidence_files"]["BND-05"], ["app.py"])
                self.assertFalse(a["verification_errors"])
        stale = self.view()["relations"][0]
        self.assertEqual(stale["status"], "stale")
        self.assertFalse(self.graph()[0].deps)
        service.record_decisions(self.root, [{"rule": "BND-05", "decision": "Retire old policy.",
                                              "reason": "Spec removed.", "retire_doc_relations": [stale["key"]]}])
        self.assertNotIn("documents", self.check(scope="full")["architecture"])

    def test_dynamic_default_does_not_hide_an_ambiguous_declaration(self):
        self.write("guide.md", "send.timeout defaults to 7\n")
        self.write("a.py", "def send(timeout=5): pass\n")
        self.write("b.py", "def send(timeout=load_default()): pass\n")
        self.assertNotIn("candidates", self.view("guide.md"))
        self.assertFalse(self.graph()[0].deps)

    def test_one_pair_cannot_resolve_a_third_claim_even_if_values_match(self):
        self.write("a.md", "# Windows\n\nlimit defaults to 5\n")
        self.write("b.md", "# Linux\n\nlimit defaults to 7\n")
        self.write("z.md", "# Linux user guide\n\nlimit default: 5\n")
        data = self.view()
        item = decision(unit(data, "a.md", 3), unit(data, "b.md", 3),
                        "independent", subject="limit (default)")
        service.record_decisions(self.root, [item])
        lead, = self.view("z.md")["candidates"]
        self.assertEqual({lead["file"], lead["target"]}, {"z.md", "b.md"})
        self.assertEqual({lead["document_value"], lead["target_value"]}, {"5", "7"})
        self.assertIn("CMP-06", self.check(scope="files", files=["z.md"])["self_review"])

    def test_adjacent_defaults_have_distinct_evidence_and_propose_no_authority(self):
        text = "# 套餐\n额度默认值为 5 次。\n额度默认值为 10 次。\n"
        src = self.write("rules.md", text)
        v = self.view("rules.md", query=":2")
        pair, = v["candidates"]
        self.assertEqual((pair["value_line"], pair["document_value"], pair["target_value_line"],
                          pair["target_value"]), (3, "10 次", 2, "5 次"))
        self.assertEqual(self.view("rules.md", query=":3")["candidates"], [pair])
        self.assertFalse(self.graph()[0].deps)
        service.record_decisions(self.root, [decision(unit(v, "rules.md", 3), unit(v, "rules.md", 2),
                                                      "conflict", subject=pair["subject"])])
        self.assertNotIn("candidates", self.view())
        self.assertEqual(self.view("rules.md", query=":2")["relations"][0]["role"], "conflict")
        self.assertEqual(src.read_bytes(), text.encode())
        self.assertFalse(self.graph()[0].deps)

    def test_compared_value_line_is_distinct_from_the_enclosing_unit(self):
        self.write("a.md", "limit: 5\ntimeout: 1s\n")
        self.write("b.md", "limit: 5\ntimeout: 2s\n")
        first = self.view("a.md", query=":2")
        other = self.view("b.md", query=":2")
        self.assertEqual(first["candidates"], other["candidates"])
        pair, = first["candidates"]
        self.assertEqual((pair["line"], pair["target_line"]), (1, 1))
        self.assertEqual((pair["value_line"], pair["target_value_line"]), (2, 2))
        self.assertEqual({pair["document_value"], pair["target_value"]}, {"1s", "2s"})

    def test_relation_pages_survive_rotation_rebuild_and_retry_on_another_date(self):
        src, dst = self.example()
        journal = self.root / ".cleararch/decisions.jsonl"
        entry = service._assess.decision_entry

        def dated(*args, **kw):
            return {**entry(*args, **kw), "date": "2022-05-07"}

        def page(offset):
            ctx, _ = reports.context(self.root, [], doc_offset=offset)
            return ctx["architecture"]["documents"]["relations"]

        first = [decision(src, dst, subject=f"claim {n}") for n in range(8)]
        second = [decision(src, dst, subject=f"claim {n}") for n in range(8, 15)]
        with patch.object(history, "PAGE_BYTES", 2048), patch.object(service._assess, "decision_entry", dated):
            service.record_decisions(self.root, first)
            service.record_decisions(self.root, second)
            service.record_decisions(self.root, [decision(src, dst, "sync", subject="claim 14")])
        self.assertGreater(len(list((journal.parent / "archive/decisions").glob("*.jsonl"))), 1)
        before = journal.read_bytes()
        self.assertFalse(service.record_decisions(self.root, first)["written"])
        self.assertEqual(journal.read_bytes(), before)
        pages = [page(0), page(12)]
        self.assertEqual([len(p) for p in pages], [12, 3])
        self.assertEqual([r["subject"] for p in pages for r in p if r["role"] == "sync"], ["claim 14"])
        history._DECISION_INDEX_CACHE.clear()
        history._index_path(journal).unlink(missing_ok=True)
        self.assertEqual([page(0), page(12)], pages)
        self.assertTrue(service.record_decisions(self.root, first, by="reviewer")["written"])

    def test_a_move_suggests_one_relocation_but_never_restores_authority_by_itself(self):
        src, dst = self.example()
        service.record_decisions(self.root, [decision(src, dst)])
        path = self.root / dst["file"]
        path.rename(self.root / "terms.md")
        relation = self.view("terms.md")["relations"][0]
        self.assertEqual(relation["status"], "stale")
        self.assertEqual(relation["target_candidate"], {**dst, "file": "terms.md"})
        self.assertFalse(self.graph()[0].deps)
        affected = self.check(scope="files", files=["terms.md"])["standard"]["assessment"]["evidence_files"]
        self.assertEqual(affected["BND-05"], ["example.md", "terms.md"])
        extra = self.write("copy.md", (self.root / "terms.md").read_bytes())
        self.assertNotIn("target_candidate", self.view()["relations"][0])
        extra.unlink()
        item = decision(src, relation["target_candidate"], replaces=relation["key"])
        service.record_decisions(self.root, [item])
        self.assertEqual([(e.src, e.dst) for e in self.graph()[0].deps], [("example.md", "terms.md")])
        self.assertEqual(self.view()["relations"][0]["key"], relation["key"])

    def test_native_and_java_declarations_stay_distinct_from_verified_uses(self):
        self.write("core/rate.h", "struct RateLimit {};\n")
        self.write("core/BillingRule.java", "public class BillingRule {}\n")
        self.write("web/notes.md", "# Policy\n\nRead `RateLimit` and `BillingRule`.\n\n"
                   "Uses: [contract](../core/rate.h#L1)\n")
        view = self.view("core/rate.h", "core/BillingRule.java", "web/notes.md")
        for path, term in [("core/rate.h", "RateLimit"), ("core/BillingRule.java", "BillingRule")]:
            hits = self.view(path, query=":1")["occurrences"]
            self.assertEqual([(h["file"], h["matches"][0]["term"]) for h in hits], [("web/notes.md", term)])
        self.assertEqual([(m["target"], m["status"]) for m in view["mentions"]],
                         [("core/rate.h", "candidate"), ("core/BillingRule.java", "candidate")])
        self.assertEqual([(d.src, d.dst) for d in self.graph()[0].deps], [("web/notes.md", "core/rate.h")])
        impl = {"file": "core/BillingRule.java", "line": 1, "hash": view["code"][1]["hash"]}
        service.record_decisions(self.root, [decision(impl, unit(view, "web/notes.md", 3))])
        self.assertEqual(self.view("web/notes.md", query=":3")["unit_impact"]["dependencies"], 1)
        self.write("core/BillingRule.java", "public class BillingRule { int rate; }\n")
        self.assertEqual(self.view("web/notes.md", query=":3")["unit_impact"]["dependencies"], 0)

    def test_line_lookup_finds_possible_plain_uses_without_inventing_edges(self):
        self.write("glossary.md", "# Terms\n额度默认值为 5 次。\n\ntimeout: 1 s\n")
        self.write("other.md", "额度默认值为 1 次。\n\n超出额度后仍可查询账单。\n")
        self.write("intro.txt", "Reset the timeout.\n\nInvalid timeout_seconds, notimeout.\n\n"
                   "额度按月刷新。\n\n`额度`\n\n[额度](glossary.md)\n\n~~~\n额度\n~~~")
        self.write("secrets/note.md", "额度")
        data = self.view("glossary.md", query=":2")
        self.assertEqual(data["search"]["kind"], "possible_usage")
        self.assertEqual(data["search"]["definitions"], 2)
        self.assertTrue(data["search"]["limited"])
        self.assertCountEqual([(r["file"], r["line"]) for r in data["occurrences"]],
                              [("other.md", 3), ("intro.txt", 5)])
        self.assertEqual(data["unit_impact"]["dependencies"], 0)
        self.assertFalse(self.graph()[0].deps)
        en = self.view("glossary.md", query=":4")
        self.assertEqual([(r["file"], r["line"]) for r in en["occurrences"]], [("intro.txt", 1)])
        self.assertNotIn("search", self.view("glossary.md", query=":1"))

    def test_journal_only_conflict_is_reviewed_and_a_retry_is_idempotent(self):
        src, dst = self.example()
        self.write("unrelated.md", "# Other\n")
        self.commit()
        item = decision(src, dst, "conflict")
        item.update(decision="The example disagrees with the policy.", reason="Same release and plan.")
        self.assertTrue(service.record_decisions(self.root, [item])["written"])
        path = self.root / ".cleararch/decisions.jsonl"
        git(self.root, "add", ".cleararch/decisions.jsonl")
        for scope in ("changed", "staged"):
            result = self.check(scope=scope)
            self.assertEqual(result["files_checked"], 2)
            self.assertEqual(result["architecture"]["documents"]["selected"]["relation"], 1)
            self.assertIn("CMP-06", result["self_review"])
        git(self.root, "commit", "-qm", "conflict")
        service.record_decision(self.root, "BND-02", "Independent assessment.")
        self.assertEqual(self.check()["files_checked"], 0)
        before = path.read_bytes()
        history._DECISION_INDEX_CACHE.clear()
        history._index_path(path).unlink(missing_ok=True)
        self.assertFalse(service.record_decisions(self.root, [item])["written"])
        self.assertEqual(before, path.read_bytes())
        self.assertTrue(service.record_decisions(self.root, [{**item, "reason": "Extra evidence."}])["written"])
        self.assertEqual(self.check()["files_checked"], 2)
        path.unlink()
        self.assertEqual(self.check()["files_checked"], 2)
        self.assertNotIn("relations", self.view())

    def test_staging_a_conflict_keeps_the_index_separate_from_a_later_resolution(self):
        src, dst = self.example()
        self.commit()
        service.record_decisions(self.root, [decision(src, dst, "conflict")])
        git(self.root, "add", ".cleararch/decisions.jsonl")
        service.record_decisions(self.root, [decision(src, dst, "independent")])
        self.assertIn("CMP-06", self.check(scope="staged")["self_review"])
        self.assertNotIn("CMP-06", self.check()["self_review"])

    def test_unit_impact_follows_local_chains_without_importing_unrelated_sections(self):
        self.write("plan.md", "# Plan\n## Quota\nQuota: 5\n\n## Billing\nRequires: [quota](#quota)\n"
                   "## Receipts\nUses: [billing](#billing)\n\n## Privacy\nSee [quota](#quota).\n")
        self.write("guide.md", "# Guide\n## Invoice\nRequires: [receipt](plan.md#receipts)\n"
                   "## Other\nTerms: 30 days\n")
        self.write("client.md", "Uses: [example](guide.md#invoice)")
        self.write("other.md", "Uses: [other](guide.md#other)")
        self.write("legal.md", "Uses: [privacy](plan.md#privacy)")
        impact = self.view("plan.md", query=":3")
        self.assertEqual(impact["impact"]["dependencies"], 4)
        local = impact["unit_impact"]
        self.assertEqual(local["local_units"], 2)
        self.assertEqual(local["dependencies"], 2)
        self.assertEqual({(e["file"], e["line"]) for e in local["examples"] if e["propagates"]},
                         {("plan.md", 6), ("plan.md", 8), ("guide.md", 3), ("client.md", 1)})
        self.assertFalse(self.view("plan.md", query=":11")["unit_impact"]["local_units"])

    def test_same_document_relation_cycle_is_bounded_and_has_no_file_self_edge(self):
        self.write("manual.md", "# Manual\n## A\nFact A\n## B\nFact B\n")
        self.write("other.md", "Uses: [b](manual.md#b)\n")
        view = self.view("manual.md")
        a, b = unit(view, "manual.md", 3), unit(view, "manual.md", 5)
        service.record_decisions(self.root, [decision(a, b), decision(b, a)])
        impact = self.view("manual.md", query=":3")["unit_impact"]
        self.assertEqual((impact["dependencies"], impact["local_units"]), (1, 1))
        self.assertEqual([(e.src, e.dst) for e in self.graph()[0].deps], [("other.md", "manual.md")])

    def test_context_pages_all_incoming_references_and_occurrences(self):
        self.write("spec.md", "# Limit\nQuota: 5\n")
        callers = [f"guide-{n:02}.md" for n in range(27)]
        for caller in callers:
            self.write(caller, f"Uses: [quota for {caller}](spec.md#limit)\n")

        def pages(*paths, query=""):
            offset = 0
            for _ in range(3):
                data, _ = reports.context(self.root, paths, query=query, doc_offset=offset)
                view = data["architecture"]["documents"]
                self.assertEqual(view["offset"], offset)
                yield view
                if "next_offset" not in view:
                    return
                offset = view["next_offset"]
            self.fail("pagination did not terminate")

        views = list(pages("spec.md"))
        self.assertEqual([v["offset"] for v in views], [0, 12, 24])
        self.assertEqual([row["file"] for v in views for row in v["links"]], callers)
        for view in views:
            self.assertEqual(view["impact"]["dependencies"], len(callers))
        self.assertEqual([row["file"] for v in pages("spec.md", query=":2")
                          for row in v["unit_impact"]["examples"]], callers)
        hits = [row["file"] for v in pages(query="quota") for row in v["occurrences"]]
        self.assertEqual(hits, [*callers, "spec.md"])
        with self.assertRaisesRegex(service.ServiceError, "doc_offset"):
            service.context(self.root, doc_offset=-1)

    def test_new_conflict_reopens_a_review_of_the_same_files(self):
        self.write("one.md", "timeout defaults to 5 ms")
        self.write("two.md", "timeout defaults to 10 ms")
        v = self.view()
        old = service.record_decision(self.root, "CMP-06", "The examples have different release scopes.")
        self.assertIn("document_review", old["recorded"])
        self.assertIn("CMP-06", self.check()["standard"]["assessment"]["settled"])
        item = decision(unit(v, "one.md", 1), unit(v, "two.md", 1), "conflict")
        item["doc_relations"][0]["subject"] = "timeout (default)"
        item.update(decision="The values conflict.", reason="Both describe the same release.")
        service.record_decisions(self.root, [item])
        after = self.check()["standard"]["assessment"]
        self.assertNotIn("CMP-06", after["settled"])
        row = next(r for r in after["review"] if r["rule"] == "CMP-06")
        self.assertEqual(row["files"], ["one.md", "two.md"])
        self.assertIn("confirmed conflict", row["evidence"][0])

    def test_impact_crosses_source_imports_and_distinguishes_independent_sections(self):
        self.write("spec.md", "# Policy\n## Timing\nTimeout is per request.\n\n## Size\nLimit: 5\n")
        self.write("duration.py", "TIMEOUT = 3\n")
        self.write("client.py", "from duration import TIMEOUT\n")
        self.write("guide.md", "Requires: [client](client.py#L1)")
        self.write("sizes.md", "Requires: [Size](spec.md#size)")
        self.write("timing.md", "Requires: [Time](spec.md#timing)")
        self.write("all.md", "Requires: [Policy](spec.md)")
        self.write("optional.md", "[See also](guide.md)")
        self.write("unrelated.md", "Requires: [other](optional.md)")
        v = self.view("spec.md", "duration.py")
        impl = {"file": "duration.py", "line": 1, "hash": v["code"][0]["hash"]}
        service.record_decisions(self.root, [decision(impl, unit(v, "spec.md", 3))])
        result = self.view("spec.md", query=":3")
        self.assertEqual(result["impact"]["dependencies"], 6)
        specific = result["unit_impact"]
        self.assertEqual(specific["dependencies"], 5)
        self.assertEqual(specific["documents"], 3)
        self.assertEqual({s["file"] for s in specific["examples"] if s["propagates"]},
                         {"duration.py", "client.py", "guide.md", "all.md", "timing.md"})
        self.assertIn("optional.md", {s["file"] for s in specific["examples"]})
        sizes = self.view("spec.md", query=":6")["unit_impact"]
        self.assertEqual(sizes["dependencies"], 2)
        self.assertEqual(self.view("spec.md", query=":2")["unit_impact"]["dependencies"], 5)
        self.assertNotIn("unit_impact", self.view("spec.md", query=":999"))

    def test_removed_endpoints_can_be_retired_without_erasing_history(self):
        src, dst = self.example()
        item = decision(src, dst)
        service.record_decisions(self.root, [item])
        v = self.view()["relations"][0]
        self.assertEqual(v["reason"], item["reason"])
        obsolete = {"rule": "BND-05", "decision": "This policy no longer exists.",
                    "reason": "Both the example and its policy were removed.", "retire_doc_relations": [v["key"]]}
        journal = self.root / ".cleararch/decisions.jsonl"
        before = journal.read_bytes()
        with self.assertRaisesRegex(service.ServiceError, "stale"):
            service.record_decisions(self.root, [obsolete])
        self.assertEqual(journal.read_bytes(), before)
        self.write("other.md", "Remaining knowledge.")
        for point in (src, dst):
            (self.root / point["file"]).unlink()
        self.assertEqual(self.view()["relations"][0]["status"], "stale")
        self.assertFalse(self.check()["standard"]["assessment"]["verification_errors"])
        with self.assertRaisesRegex(service.ServiceError, "one conclusion"):
            service.record_decisions(self.root, [obsolete, obsolete])
        self.assertEqual(journal.read_bytes(), before)
        service.record_decisions(self.root, [obsolete])
        self.assertTrue(journal.read_bytes().startswith(before))
        self.assertNotIn("relations", self.view())
        history._DECISION_INDEX_CACHE.clear()
        history._index_path(journal).unlink(missing_ok=True)
        self.assertNotIn("relations", self.view())
        self.example()
        self.assertFalse(self.graph()[0].deps)
        service.record_decisions(self.root, [item])
        history._DECISION_INDEX_CACHE.clear()
        history._index_path(journal).unlink(missing_ok=True)
        self.assertEqual(self.view()["relations"][0]["status"], "confirmed")

    def view(self, *paths, query=""):
        data, _ = reports.context(self.root, paths, query=query)
        return data["architecture"]["documents"]

    def example(self):
        self.write("policy.md", "# Plan\nlimit defaults to 5\n")
        self.write("example.md", "# Basic\nTry a sixth request.\n")
        v = self.view()
        return unit(v, "example.md", 2), unit(v, "policy.md", 2)

    def test_unicode_lookup_incoming_mentions_and_explicit_uses(self):
        self.write("policy.md", "# 概念\n额度默认值为 5 次。\n")
        self.write("api.md", "依据：[限制](policy.md#概念)\n操作 `额度`\n")
        self.write("start.md", "![[api]]")
        self.write("other.md", "[可选](start.md)")
        self.write("index.md", "[可选](other.md)")
        v = self.view(query="额度")
        self.assertEqual(len(v["definitions"]), 1)
        self.assertEqual(v["definitions"][0]["value"], "5 次")
        self.assertEqual(v["mentions"][0]["target"], "policy.md")
        self.assertFalse(v.get("links"))
        unit(v, "policy.md", 2)
        impact = self.view("policy.md")["impact"]
        self.assertEqual(impact["dependencies"], 2)
        self.assertEqual(impact["edges"], 4)
        self.assertNotIn("index.md", {e["file"] for e in impact["examples"]})

    def test_line_lookup_and_context_use_one_extraction(self):
        self.write("notes.txt", "# Record\n" + "\n\n".join(f"Example {i}\ncontinued." for i in range(80)))
        service.prepare(self.root)
        with patch.object(plugins, "_FRAGMENTS", plugins._FragmentCache()), \
                patch.object(plugins, "_run", wraps=plugins._run) as run:
            v = self.view("notes.txt", query=":120")
            self.assertEqual([r["line"] for r in v["units"]], [119])
            self.assertEqual(v["units"][0]["end"], 120)
            self.assertEqual(sum("arch4docs_cache" in c.args[1] for c in run.call_args_list), 1)
        self.assertLessEqual(len(self.view()["units"]), 24)

    def test_unmarked_text_search_is_local_and_does_not_create_a_dependency(self):
        self.write("notes/one.txt", "这是普通叙述。\n额度只适用于当前账户。\n")
        self.write("notes/two.md", "~~~\n当前账户\n~~~\n")
        self.write("passwords.md", "当前账户")
        v = self.view(query="当前账户")
        self.assertEqual([(o["file"], o["line"], o["match_line"]) for o in v["occurrences"]],
                         [("notes/one.txt", 1, 2)])
        self.assertTrue(v["search"]["limited"])
        self.assertFalse(self.graph()[0].deps)
        self.assertFalse(self.view("notes/two.md", query="当前账户")["occurrences"])

    def test_journal_relocation_supersession_and_cache_rebuild(self):
        src, dst = self.example()
        a = service.record_decisions(self.root, [decision(src, dst)])
        relation = a["recorded"]["doc_relations"][0]
        journal = self.root / ".cleararch/decisions.jsonl"
        before = journal.read_bytes()
        service.record_decisions(self.root, [decision(src, dst)])
        self.assertEqual(journal.read_bytes(), before)
        self.assertFalse(a["recorded"]["files"])
        self.assertEqual([d.kind for d in self.graph()[0].deps], ["doc_semantic"])
        self.write("example.md", "# Basic\n\n\nTry a sixth request.\n")
        view = self.view()
        self.assertEqual(view["relations"][0]["line"], 4)
        self.assertEqual(view["relations"][0]["status"], "confirmed")
        src = unit(view, "example.md", 4)
        service.record_decisions(self.root, [decision(src, dst, "independent")])
        history._DECISION_INDEX_CACHE.clear()
        path = self.root / ".cleararch/decisions.jsonl"
        history._index_path(path).unlink(missing_ok=True)
        after = self.view()
        self.assertEqual([e["role"] for e in after["relations"]], ["independent"])
        self.assertEqual(after["relations"][0]["key"], relation["key"])
        self.assertFalse(self.graph()[0].deps)

    def test_broken_journal_is_not_applied_or_overwritten(self):
        src, dst = self.example()
        journal = self.root / ".cleararch/decisions.jsonl"
        row = decision(src, dst)
        row["doc_relations"] = [{"key": "broken"}]
        before = json.dumps(row).encode()
        journal.write_bytes(before)
        result = self.check()
        self.assertFalse(result["standard"]["meets_standard"])
        self.assertTrue(any("invalid document relation" in n for n in result["notes"]))
        with self.assertRaisesRegex(service.ServiceError, "invalid document relation"):
            service.record_decisions(self.root, [decision(src, dst)])
        self.assertEqual(before, journal.read_bytes())

    def test_staging_only_the_journal_activates_the_policy_for_unchanged_files(self):
        self.write("domain/a.md", "# A\nFact A.")
        self.write("web/b.md", "# B\nFact B.")
        self.graph()
        self.commit()
        v = self.view()
        a, b = unit(v, "domain/a.md", 2), unit(v, "web/b.md", 2)
        service.record_decisions(self.root, [decision(a, b)])
        self.assertIn("DEP-01", {w["rule"] for w in self.check()["warnings"]})
        git(self.root, "add", ".cleararch/decisions.jsonl")
        service.record_decisions(self.root, [decision(a, b, "independent")])
        self.assertNotIn("DEP-01", {w["rule"] for w in self.check()["warnings"]})
        self.assertIn("DEP-01", {w["rule"] for w in self.check(scope="staged")["warnings"]})

    def test_no_authority_from_equality_old_evidence_is_rejected(self):
        src, dst = self.example()
        service.record_decisions(self.root, [decision(src, dst)])
        self.write("policy.md", "# Different\nlimit defaults to 5\n")
        self.assertEqual(self.view()["relations"][0]["status"], "stale")
        self.assertFalse(self.graph()[0].deps)
        journal = self.root / ".cleararch/decisions.jsonl"
        before = journal.read_bytes()
        with self.assertRaisesRegex(service.ServiceError, "stale"):
            service.record_decisions(self.root, [decision(src, dst)])
        self.assertEqual(journal.read_bytes(), before)
        self.write("example.md", "# Basic\nSix may now work.\n")
        v = self.view()
        self.assertEqual(v["relations"][0]["status"], "stale")
        service.record_decisions(self.root, [decision(unit(v, "example.md", 2), unit(v, "policy.md", 2),
                                                    "sync", replaces=v["relations"][0]["key"])])
        self.assertEqual([e["role"] for e in self.view()["relations"]], ["sync"])

    def test_mixed_journal_preserves_dependencies_for_readers_without_scopes(self):
        src, dst = self.example()
        assignment = decision(dst, unit(self.view(), "policy.md", 1), "scope",
                              subject="limit (default)", partition="service")
        entry = decision(src, dst)
        entry["doc_relations"][:0] = assignment["doc_relations"]
        result = service.record_decisions(self.root, [entry])
        scoped, dependency = result["recorded"]["doc_relations"]
        path = self.root / ".cleararch/decisions.jsonl"
        raw = json.loads(path.read_bytes())
        self.assertEqual(raw["doc_relations"], [dependency])
        self.assertEqual(raw["doc_scopes"], [scoped])
        self.assertNotIn("doc_scopes", result["recorded"])

        # Simulate the previous reader rebuilding its derived index on this exact head.
        with patch.object(history, "_INDEX_FORMAT", 7):
            previous = {}
            history.add_evidence(previous, [{k: v for k, v in raw.items() if k != "doc_scopes"}])
            history.save_decision_index(path, path.read_bytes(), previous)
        history._DECISION_INDEX_CACHE.clear()
        self.assertEqual(sorted(r["role"] for r in self.view()["relations"]), ["scope", "uses"])
        self.assertFalse(service.record_decisions(self.root, [entry])["written"])
        latest = service._assess._decision_summary(self.root, self.root, {})[0][0]
        self.assertFalse({"doc_scopes", "doc_relations"} & latest.keys())

    def test_scopes_survive_paging_and_withdrawal_without_rewriting_prior_records(self):
        _, dst = self.example()
        assignment = decision(dst, unit(self.view(), "policy.md", 1), "scope",
                              subject="limit (default)", partition="service")
        scoped = service.record_decisions(self.root, [assignment])["recorded"]
        path = self.root / ".cleararch/decisions.jsonl"
        self.assertNotIn("doc_relations", json.loads(path.read_bytes()))
        # Early writers used the logical representation in the journal as well.
        path.write_bytes((json.dumps(scoped) + "\n").encode())
        self.assertFalse(service.record_decisions(self.root, [assignment])["written"])
        with patch.object(history, "PAGE_BYTES", 1024):
            history.append(path, [{"rule": "DEP-11", "decision": "note " * 300}])
            service.record_decisions(self.root, [{"rule": "CMP-06", "decision": "Withdraw this grouping.",
                                                  "reason": "Limits are now shared.",
                                                  "retire_doc_relations": [scoped["doc_relations"][0]["key"]]}])
            self.assertNotIn("relations", self.view())
            service.record_decisions(self.root, [assignment])
            history.append(path, [{"rule": "DEP-11", "decision": "note " * 300}])
        self.assertEqual([r["role"] for r in self.view()["relations"]], ["scope"])
        self.assertFalse(service.record_decisions(self.root, [assignment])["written"])

    def test_invalid_scope_extensions_fail_closed_before_appending(self):
        src, dst = self.example()
        saved = service.record_decisions(self.root, [decision(src, dst)])["recorded"]
        path = self.root / ".cleararch/decisions.jsonl"
        link = saved["doc_relations"][0]
        scoped = {**link, "kind": "scope", "partition": "service"}
        for extensions in (None, "scope", [{}], [link], [scoped],
                           [{**scoped, "key": f"{i:064x}"} for i in range(64)]):
            before = json.dumps({**saved, "doc_scopes": extensions}).encode()
            path.write_bytes(before)
            with self.assertRaisesRegex(service.ServiceError, "document relation"):
                service.record_decisions(self.root, [decision(src, dst)])
            self.assertEqual(path.read_bytes(), before)

    def test_merged_scope_assignments_fail_open_and_can_be_resolved(self):
        self.write("a.md", "# A\n\ntimeout defaults to 3\n")
        self.write("b.md", "# B\n\ntimeout defaults to 4\n")
        v = self.view()
        rows = [decision(unit(v, p, 3), unit(v, p, 1), "scope", partition="service") for p in ("a.md", "b.md")]
        for row in rows:
            row["doc_relations"][0]["subject"] = "timeout (default)"
        entry = service.record_decisions(self.root, rows)["recorded"]
        self.assertFalse(self.view().get("candidates"))
        # Simulate importing another independently issued judgement in the same journal.
        competing = {**entry["doc_relations"][0], "key": "f" * 64, "partition": "platform"}
        history.append(self.root / ".cleararch/decisions.jsonl", [{**entry, "doc_relations": [competing]}])
        merged = self.view()
        self.assertEqual([r["status"] for r in merged["relations"] if r["file"] == "a.md"], ["stale", "stale"])
        self.assertEqual(len(merged["candidates"]), 1)
        service.record_decisions(self.root, [{"rule": "CMP-06", "decision": "Withdraw the platform assumption.",
                                              "reason": "Only service boundaries apply.",
                                              "retire_doc_relations": [competing["key"]]}])
        self.assertFalse(self.view().get("candidates"))

    def test_candidate_values_units_qualifiers_and_intentional_repetition(self):
        self.write("one.md", "timeout defaults to 5 ms\n\nRepeat this statement.\n")
        self.write("two.md", "timeout defaults to 5 s\n\nRepeat this statement.\n")
        self.write("other.md", "timeout defaults to 6 s in v1.\n\ntimeout: 8\n")
        v = self.view()
        self.assertEqual(sorted(c["role"] for c in v["candidates"]), ["compare", "duplicate"])
        self.assertFalse(self.graph()[0].deps)
        src, dst = unit(v, "one.md", 3), unit(v, "two.md", 3)
        item = decision(src, dst, "sync")
        item["doc_relations"][0]["subject"] = "identical paragraph"
        service.record_decisions(self.root, [item])
        self.assertEqual([c["role"] for c in self.view()["candidates"]], ["compare"])
        for path in ("one.md", "two.md"):
            self.assertIn("sync", {e["role"] for e in self.view(path)["impact"]["examples"]})
        self.assertFalse(self.graph()[0].deps)

    def test_code_can_consume_a_spec_and_invalidates_on_change(self):
        self.write("domain/spec.md", "# Timing\nTimeout defaults to 3s.\n")
        self.write("web/driver.py", "def send(timeout=3): pass\n")
        v = self.view("web/driver.py", "domain/spec.md")
        src = {"file": "web/driver.py", "line": 1, "hash": v["code"][0]["hash"]}
        dst = unit(v, "domain/spec.md", 2)
        service.record_decisions(self.root, [decision(src, dst)])
        e = self.graph()[0].deps[0]
        self.assertEqual((e.src, e.dst), ("web/driver.py", "domain/spec.md"))
        self.write("web/driver.py", "def send(timeout=5): pass\n")
        self.assertEqual(self.view()["relations"][0]["status"], "stale")
        self.assertFalse(self.graph()[0].deps)

    def test_verifying_a_source_does_not_settle_a_value_comparison(self):
        self.write("contract.md", "timeout defaults to 10 s\n")
        self.write("guide.md", "timeout defaults to 5 s\n")
        v = self.view()
        pair, = v["candidates"]
        src, dst = unit(v, "guide.md", 1), unit(v, "contract.md", 1)
        for role in ("reference", "uses"):
            service.record_decisions(self.root, [decision(src, dst, role, subject=pair["subject"])])
            self.assertEqual(self.view()["candidates"], [pair])
            self.assertIn("CMP-06", self.check(scope="full")["self_review"])
        self.assertEqual(self.view("contract.md")["impact"]["dependencies"], 1)

    def test_accidental_conflict_reclassification_cannot_erase_either_judgement(self):
        src, dst = self.example()
        path = self.root / ".cleararch/decisions.jsonl"
        first = service.record_decisions(self.root, [decision(src, dst)])["recorded"]
        key = first["doc_relations"][0]["key"]
        for role in ("conflict", "reference", "conflict", "uses"):
            before = path.read_bytes()
            with self.assertRaisesRegex(service.ServiceError, "different subject.*replaces"):
                service.record_decisions(self.root, [decision(src, dst, subject="Other fact"),
                                                      decision(src, dst, role)])
            self.assertEqual(path.read_bytes(), before)
            replacement = decision(src, dst, role, replaces=key)
            self.assertTrue(service.record_decisions(self.root, [replacement])["written"])
            self.assertFalse(service.record_decisions(self.root, [replacement])["written"])
            self.assertEqual([(r["key"], r["role"]) for r in self.view()["relations"]], [(key, role)])

    def test_code_can_depend_on_a_contract_and_violate_it_at_the_same_time(self):
        self.write("contract.md", "# Download\n\ndownload.timeout defaults to 10\n")
        self.write("client.py", "def download(timeout=5): pass\n")
        v = self.view("contract.md", "client.py")
        pair, = v["candidates"]
        contract = unit(v, "contract.md", 3)
        source = {"file": "client.py", "line": 1, "hash": v["code"][0]["hash"]}
        applies = decision(source, contract, "uses", subject="Download implementation contract")
        applies.update(decision="The function implements the download contract.",
                       reason="The function is the public download entry point for this version.")
        mismatch = decision(source, contract, "conflict", subject=pair["subject"])
        mismatch.update(decision="The default is inconsistent.", reason="The contract specifies 10, the code uses 5.")
        service.record_decisions(self.root, [applies, mismatch])
        self.assertFalse(service.record_decisions(self.root, [applies, mismatch])["written"])
        history._DECISION_INDEX_CACHE.clear()
        history._index_path(self.root / ".cleararch/decisions.jsonl").unlink(missing_ok=True)
        v = self.view("contract.md")
        self.assertEqual(v["impact"]["dependencies"], 1)
        self.assertNotIn("candidates", v)
        self.assertCountEqual([r["role"] for r in v["relations"]], ["uses", "conflict"])
        self.assertIn("CMP-06", self.check(scope="full")["self_review"])
        self.write("client.py", "def download(timeout=10): pass\n")
        v = self.view("contract.md")
        self.assertEqual([r["status"] for r in v["relations"]], ["stale", "stale"])
        self.assertEqual(v["impact"]["dependencies"], 0)
        self.assertEqual(v["impact"]["review"]["files"], 1)
        self.assertEqual(v["candidates"][0]["code_value"], "10")

    def test_document_and_implementation_defaults_are_candidates_even_if_they_agree(self):
        self.write("reference.md", "`send.timeout` defaults to 5\n\nLIMIT: 3\n\nCall `send`.")
        self.write("network/client.py", "LIMIT = 3\nSECRET = 'not indexable'\n"
                   "def send(*, timeout=10, other=get_default()): pass\n")
        v = self.view("reference.md", "network/client.py")
        pairs = {(r["subject"], r["document_value"], r["code_value"]) for r in v["candidates"]}
        self.assertEqual(pairs, {("send.timeout (default)", "5", "10"), ("LIMIT (definition)", "3", "3")})
        self.assertEqual(v["mentions"][0]["target_line"], 3)
        graph, _ = self.graph()
        self.assertNotIn("not indexable", str(graph.facts))
        self.assertFalse(graph.deps)
        self.assertFalse(graph.symbols)
        self.write("network/mock.py", "def send(timeout=1): pass\n")
        current = self.view()
        self.assertEqual(current["mentions"][0]["status"], "ambiguous")
        self.assertEqual([r["subject"] for r in current["candidates"]], ["LIMIT (definition)"])

    def test_evidence_inherits_conditions_but_is_independent_of_sibling_text(self):
        self.write("policy.md", "# Plan\n## Pricing\nOnly in v1.\n\nlimit: 5\n## Names\nName: Alpha\n")
        self.write("example.md", "Limit the first batch.")
        view = self.view()
        src, dst = unit(view, "example.md", 1), unit(view, "policy.md", 5)
        service.record_decisions(self.root, [decision(src, dst)])
        self.write("policy.md", "# Plan\n## Pricing\nOnly in v1.\n\nlimit: 5\n## Names\nName: Beta\n")
        self.assertEqual(self.view()["relations"][0]["status"], "confirmed")
        self.write("policy.md", "# Plan\n## Pricing\nOnly in v2.\n\nlimit: 5\n## Names\nName: Beta\n")
        self.assertEqual(self.view()["relations"][0]["status"], "stale")
        self.assertFalse(self.graph()[0].deps)

    def test_independent_judgements_for_two_facts_on_one_pair_of_units(self):
        self.write("a.md", "limit: 5\ntimeout: 1s\n")
        self.write("b.md", "limit: 6\ntimeout: 2s\n")
        view = self.view()
        self.assertEqual(len(view["candidates"]), 2)
        item = decision(unit(view, "a.md", 1), unit(view, "b.md", 1), "independent")
        item["doc_relations"][0]["subject"] = "limit (definition)"
        service.record_decisions(self.root, [item])
        self.assertEqual([r["subject"] for r in self.view()["candidates"]], ["timeout (definition)"])

    def test_bad_batch_writes_no_decisions(self):
        src, dst = self.example()
        good = decision(src, dst)
        for bad in (decision(src, src), decision(src, dst, "guess"), decision(src, dst, "conflict"),
                    decision(src, {**dst, "hash": "stale"}), decision(src, dst, replaces="unknown"),
                    {**good, "reason": ""}, {**good, "rule": "CMP-02"}):
            with self.subTest(bad=bad), self.assertRaises(service.ServiceError):
                service.record_decisions(self.root, [good, bad])
            self.assertFalse((self.root / ".cleararch/decisions.jsonl").exists())

    def test_all_standards_have_a_basis_and_only_live_evidence_is_reviewable(self):
        self.write("a.md", "# A\nlimit defaults to 5\n\nShared text.\n")
        self.write("b.md", "# B\nlimit defaults to 6\n\nShared text.\n")
        result = self.check(scope="full")
        a = result["standard"]["assessment"]
        rows = {r["id"]: r for r in a["rules"]}
        self.assertEqual(len(rows), 52)
        self.assertEqual(set(rows), service.rule_ids())
        for row in rows.values():
            self.assertIn(row["arch4docs"]["basis"], {"shared", "review", "unavailable", "n/a"})
            self.assertTrue(row["arch4docs"]["detail"])
            if row["arch4docs"]["basis"] == "n/a":
                self.assertEqual(row["status"], "n/a")
            if row["arch4docs"]["basis"] == "unavailable":
                self.assertNotEqual(row["status"], "pass")
        self.assertEqual(rows["CMP-06"]["arch4docs"]["count"], 2)
        self.assertEqual(a["evidence_files"]["CMP-06"], ["a.md", "b.md"])
        self.assertEqual(rows["MET-02"]["status"], "n/a")
        self.assertEqual(rows["DEP-02"]["arch4docs"]["basis"], "shared")
        self.assertEqual(rows["DEP-04"]["arch4docs"]["basis"], "n/a")
        self.assertEqual(rows["DEC-03"]["arch4docs"]["basis"], "unavailable")

    def test_mixed_project_does_not_replace_code_results(self):
        self.write("domain/inner.py", "from web.db import DB\nDB()\n")
        self.write("web/db.py", "class DB: pass\n")
        self.write("web/howto.md", "Requires: [implementation](db.py)\n")
        a = self.check(scope="full")["standard"]["assessment"]
        rows = {r["id"]: r for r in a["rules"]}
        self.assertEqual(rows["DEP-01"]["status"], "fail")
        self.assertEqual(rows["DEP-04"]["status"], "fail")
        self.assertEqual(rows["DEP-04"]["arch4docs"]["basis"], "n/a")
        self.assertIn("web/howto.md", a["evidence_files"]["DEP-06"])

    def test_stale_decision_exposes_surviving_file_only_and_never_suppresses_a_review(self):
        src, dst = self.example()
        service.record_decisions(self.root, [decision(src, dst)])
        (self.root / "policy.md").unlink()
        a = self.check()["standard"]["assessment"]
        self.assertEqual(a["evidence_files"]["BND-05"], ["example.md"])
        self.assertFalse(a["verification_errors"])

    @unittest.skipUnless(Client, "requires the optional MCP SDK")
    def test_stdio_context_decision_check(self):
        self.example()
        sample = self.write("draft.md", "# Scope\n\nSame.\n\nSame.\n")

        async def exercise():
            params = StdioServerParameters(command=sys.executable, args=["-m", "cleararch", "mcp"],
                                           env={**os.environ, "CLEARARCH_NO_UPDATE": "1"})
            async with Client(params) as client:
                async def call(tool, **kw):
                    r = await client.call_tool(tool, {"project_root": str(self.root), **kw})
                    self.assertFalse(r.is_error, str(r.content)[:512])
                    return r.structured_content

                instructions = client.instructions
                self.assertIn("Maintain directly affected code and documentation together by default", instructions)
                v = (await call("arch_context"))["architecture"]["documents"]
                more = (await call("arch_context", doc_offset=12))["architecture"]["documents"]
                self.assertEqual(more["offset"], 12)
                self.assertFalse(more["units"])
                entry = decision(unit(v, "example.md", 2), unit(v, "policy.md", 2))
                data = await call("arch_record_decision", decisions=[entry])
                self.assertEqual(data["recorded"]["doc_relations"][0]["kind"], "uses")
                result = await call("arch_check", scope="full", full_assessment=True)
                self.assertEqual(result["architecture"]["documents"]["relations"][0]["status"], "confirmed")
                self.assertEqual(result["standard"]["assessment"]["overview"]["rules"], 52)
                prompt = await client.get_prompt("arch4docs", arguments={"instructions": "Keep legal terms."})
                self.assertIn("Keep legal terms.", prompt.messages[0].content.text)
                plan = await call("arch_organize", path="draft.md")
                self.assertEqual(plan["status"], "preview")
                self.assertEqual(sample.read_bytes().count(b"Same."), 2)
                applied = await call("arch_organize", path="draft.md", apply_token=plan["apply_token"])
                self.assertEqual(applied["status"], "applied")
                self.assertEqual(sample.read_bytes().count(b"Same."), 1)
                self.assertEqual((await call("arch_organize", path="draft.md"))["status"], "unchanged")
                final = await call("arch_check", scope="files", files=["draft.md"])
                self.assertEqual(final["files_checked"], 1)
                paths = ["north.md", "south.md"]
                for value, path in enumerate(paths, 1):
                    self.write(path, f"# {path}\n\n## Network\n\ntimeout defaults to {value} s\n\nquota: 3\n")
                docs = (await call("arch_context", paths=paths))["architecture"]["documents"]
                assignments = []
                for path in paths:
                    claim = next(u for u in docs["units"] if u["file"] == path and u["line"] == 5)
                    assignments.append({"kind": "scope", "partition": "separate deployments",
                                        "subject": "timeout (default)", "target": unit(docs, path, 1),
                                        "source": {"file": path, "line": 5, "context": "field",
                                                   "hash": claim["field_hash"]}})
                review = {"rule": "CMP-06", "decision": "Each deployment has its own timeout.",
                          "reason": "Each region sets its time limit independently of quotas and other regions.",
                          "doc_relations": assignments}
                self.assertTrue((await call("arch_record_decision", decisions=[review]))["written"])
                north = self.root / paths[0]
                north.write_bytes(north.read_bytes().replace(b"quota: 3", b"quota: 4"))
                docs = (await call("arch_context", paths=paths))["architecture"]["documents"]
                self.assertEqual([r["status"] for r in docs["relations"]], ["confirmed", "confirmed"])
                self.assertEqual([r["subject"] for r in docs["candidates"]], ["quota (definition)"])
                self.assertFalse((await call("arch_record_decision", decisions=[review]))["written"])
                self.write("help.md", "免费账号每天不能下载上月的账单。\n")
                terms = [["免费用户", "免费账号"], ["下载", "导出"]]
                docs = (await call("arch_context", doc_terms=terms))["architecture"]["documents"]
                self.assertEqual([r["file"] for r in docs["occurrences"]], ["help.md"])
                self.assertEqual(docs["search"]["kind"], "grouped_terms")
                self.write("cli.md", "只允许管理员修改 `job.limit`。\n")
                fields = [["`job.limit`"], ["管理员"]]
                docs = (await call("arch_context", doc_terms=fields))["architecture"]["documents"]
                self.assertEqual([r["file"] for r in docs["occurrences"]], ["cli.md"])
                self.assertEqual(docs["occurrences"][0]["matches"][0]["kind"], "inline_code")
                self.write("jobs.py", "def job(limit=8): pass\n")
                args = {"paths": ["jobs.py"], "query": ":1"}
                docs = (await call("arch_context", **args))["architecture"]["documents"]
                self.assertEqual(docs["search"]["kind"], "possible_code_usage")
                self.assertEqual(docs["occurrences"][0]["matches"][0]["term"], "job.limit")
                self.assertIn("derive doc_terms", instructions)
                self.write("client.md", "使用 `.fetch()` 时，只有管理员可传 `--all`。\n\n"
                           "```js\nclient.fetch(arg);\n```\n")
                docs = (await call("arch_context", paths=["jobs.py"],
                                   doc_terms=[["`.fetch()`"], ["`--all`"]]))["architecture"]["documents"]
                self.assertEqual(docs["search"]["scope"], "project_documents")
                self.assertEqual([r["file"] for r in docs["occurrences"]], ["client.md"])
                self.assertEqual(docs["occurrences"][0]["example_context"], {"line": 3, "end": 5})
                self.write("topics.md", "- [First](#first)\n- [Second](#second)\n- [Last](#last)\n\n"
                           "## First\n\n## Second\n\nCheck invoices.\n\n## Last\n")
                docs = (await call("arch_context", paths=["topics.md"],
                                   doc_terms=[["invoices"]]))["architecture"]["documents"]
                self.assertEqual(docs["sections"], [{"file": "topics.md", "hits": [9], "heading_line": 7,
                                                      "toc_line": 2, "next_heading_line": 11}])
                self.write("limits.md", "Members may borrow 3 books daily.\n")
                self.write("terms.md", "Guests may reserve 3 books every 24 hours.\n")
                args = {"paths": ["limits.md"], "query": ":1"}
                docs = (await call("arch_context", **args))["architecture"]["documents"]
                parallel, = docs["quantity_review"]["items"]
                self.assertEqual((parallel["file"], parallel["window"]), ("terms.md", "every 24 hours"))
                self.assertEqual(docs["totals"]["relation"], 3)
                self.write("exports.md", "会员每天最多导出三份报表，访客除外。\n")
                self.write("manual.md", "会员每个自然日最多导出5份报表。\n")
                docs = (await call("arch_context", paths=["exports.md"], query=":1"))["architecture"]["documents"]
                comparison, = docs["proposition_review"]["items"]
                self.assertEqual(comparison["other"]["file"], "manual.md")
                self.assertIn("exception", comparison["differences"])
                self.assertEqual(comparison["constraint"]["relation"], "unknown")
                self.assertIsNone(comparison["constraint"]["other_preserves_source"])
                self.write("fees.md", "# Billing\n\nMembers pay annually.\n")
                self.write("join.md", "# Join\n\nMembers pay annually.\n")
                options = dict(path="join.md", actions=["centralize"], start_line=3, canonical="fees.md")
                planned = (await call("arch_context", doc_plan=True))["architecture"]["documents"]["plan"]
                self.assertIn("review_copy", planned["counts"])
                preview = await call("arch_organize", **options)
                self.assertEqual(preview["changes"][0]["content_line"], 3)
                await call("arch_organize", **options, apply_token=preview["apply_token"])
                self.assertEqual((await call("arch_organize", **options))["status"], "unchanged")
                self.assertIn("Uses: [Billing](fees.md#billing)", (self.root / "join.md").read_text())
                self.write("mkdocs.yml", "nav:\n  - guide.md\n  - index.md\n")
                self.write("docs/index.md", "# Index\n")
                self.write("docs/guide.md", "# Guide\n")
                self.commit()
                self.write("docs/new.md", "# Topic\n")
                data = (await call("arch_context"))["architecture"]["documents"]
                self.assertIn("review_site_navigation", instructions)
                self.assertEqual(data["site_navigation"]["end"], 3)
                self.assertEqual(data["maintenance"]["items"][0]["action"], "review_site_navigation")
                self.write("docs/guide.md", "# Guide\n\nBilling cycles.\n")
                result = (await call("arch_context", doc_terms=[["Billing cycles"]]))["architecture"]["documents"]
                self.assertEqual(result["site_navigation"]["pages"]["docs/guide.md"]["site_line"], 2)
                self.write("themes/paper/defaults.yml", "width: 1\nheight: 3\n")
                self.write("docs/page.md", "# paper\n\n- `width`: w\n- `height`: h\n")
                self.commit()
                self.write("themes/paper/defaults.yml", "width: 1\nheight: 3\nborder: 0\n")
                data = (await call("arch_context"))["architecture"]["documents"]
                row, = [r for r in data["maintenance"]["items"] if r["action"] == "review_option_list"]
                self.assertEqual((row["file"], row["missing_keys"]), ("docs/page.md", ["border"]))
                self.write("docs/guide.md", "# Guide\n\n[Info](https://example.org/old?keep=hidden-marker)\n")
                self.commit()
                self.write("docs/guide.md", "# Guide\n\nInfo\n")
                data = await call("arch_context")
                row, = data["architecture"]["documents"]["maintenance"]["items"]
                self.assertEqual((row["action"], row["removed"]), ("review_removed_references", {"external": 1}))
                self.assertNotIn("hidden-marker", str(data))
                self.assertIn("review_removed_references", instructions)
                self.write("docs/events.md", "~~~js\nqueue.on('task:*', cb)\n~~~\n")
                data = await call("arch_context", query="task:*")
                hit, = data["architecture"]["documents"]["example_hits"]
                self.assertEqual((hit["file"], hit["line"]), ("docs/events.md", 2))
                self.assertIn("example_hits", instructions)
        asyncio.run(exercise())
