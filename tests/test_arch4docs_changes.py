"""Changes should reveal review work without manufacturing architecture dependencies."""
from itertools import combinations, product
import sys

from cleararch.adapters import reports
from cleararch.core import service
from cleararch.domain import knowledge
from tests.test_core import git
from tests.test_arch4docs import Documents
from tests.test_arch4docs_semantics import decision, unit


class Knowledge(Documents):
    def view(self, *paths, query="", offset=0):
        data, _ = reports.context(self.root, paths, query=query, doc_offset=offset)
        return data["architecture"]["documents"]


class ReviewRoutes(Knowledge):
    def chain(self):
        self.write("plan.md", "# Export\n\nThree exports per day.\n")
        self.write("how.md", "# Instructions\n\nThe fourth export fails.\n")
        self.write("faq.md", "# FAQ\n\nWhy was the last export refused?\n")
        v = self.view()
        plan, how, faq = (unit(v, name + ".md", 3) for name in ("plan", "how", "faq"))
        service.record_decisions(self.root, [decision(how, plan), decision(faq, how)])

    def test_uncertain_routes_are_separate_and_can_be_revalidated(self):
        self.chain()
        self.assertEqual(self.view("plan.md")["impact"]["dependencies"], 2)
        self.write("plan.md", "# Export\n\nFive exports per day.\n")
        v = self.view("plan.md", query=":3")
        for impact in (v["impact"], v["unit_impact"]):
            self.assertEqual((impact["dependencies"], impact["edges"]), (0, 1))
            self.assertFalse(impact["examples"][0]["propagates"])
            review = impact["review"]
            self.assertEqual((review["files"], review["documents"], review["additional"]), (2, 2, 2))
            self.assertEqual([(e["file"], e["status"], e["depth"]) for e in review["examples"]],
                             [("how.md", "stale", 1), ("faq.md", "confirmed", 2)])
        self.assertEqual([(e.src, e.dst) for e in self.graph()[0].deps], [("faq.md", "how.md")])
        v = self.view()
        service.record_decisions(self.root, [decision(unit(v, "how.md", 3), unit(v, "plan.md", 3))])
        impact = self.view("plan.md")["impact"]
        self.assertEqual(impact["dependencies"], 2)
        self.assertNotIn("review", impact)

    def test_stale_chain_can_cross_an_import_but_never_a_navigation_or_sync(self):
        self.write("plan.md", "# Rules\n\nTimeout per request.\n")
        self.write("duration.py", "TIMEOUT = 3\n")
        self.write("api.py", "from duration import TIMEOUT\n")
        self.write("guide.md", "Requires: [client](api.py#L1)\n")
        self.write("index.md", "[guide](guide.md)\n")
        self.write("memo.md", "See support.\n")
        self.write("support.md", "Uses: [notes](memo.md)\n")
        v = self.view("duration.py", "plan.md", "memo.md")
        impl = {"file": "duration.py", "line": 1, "hash": v["code"][0]["hash"]}
        plan = unit(v, "plan.md", 3)
        service.record_decisions(self.root, [decision(impl, plan), decision(unit(v, "memo.md", 1), plan, "sync")])
        self.write("plan.md", "# Rules\n\nTimeout includes retries.\n")
        impact = self.view("plan.md", query=":3")["unit_impact"]
        self.assertEqual(impact["dependencies"], 0)
        self.assertEqual(impact["review"]["documents"], 1)
        self.assertEqual([(e["file"], e["depth"]) for e in impact["review"]["examples"]],
                         [("duration.py", 1), ("api.py", 2), ("guide.md", 3)])

    def test_local_review_does_not_spread_to_a_sibling_or_loop_in_a_cycle(self):
        body = "# Pricing\n## Quota\nFive uses\n## Billing\nCharge on use six\n## Privacy\nNo logs.\n"
        self.write("plan.md", body)
        self.write("billing.md", "Uses: [billing](plan.md#billing)\n")
        self.write("privacy.md", "Uses: [privacy](plan.md#privacy)\n")
        v = self.view("plan.md")
        a, b = unit(v, "plan.md", 3), unit(v, "plan.md", 5)
        service.record_decisions(self.root, [decision(a, b), decision(b, a)])
        self.write("plan.md", body.replace("Five", "Nine"))
        r = self.view("plan.md", query=":3")["unit_impact"]["review"]
        self.assertEqual((r["local_units"], r["files"]), (1, 1))
        self.assertEqual({e["file"] for e in r["examples"]}, {"plan.md", "billing.md"})
        self.assertLessEqual(r["edges"], 3)

    def test_one_break_is_visible_through_multiple_stale_links_and_renames(self):
        self.chain()
        (self.root / "plan.md").rename(self.root / "rules.md")
        (self.root / "how.md").rename(self.root / "manual.md")
        self.assertFalse(self.graph()[0].deps)
        view = self.view("rules.md", query=":3")
        self.assertEqual(view["relations"][0]["status"], "stale")
        r = view["unit_impact"]["review"]
        self.assertEqual([(e["file"], e["status"]) for e in r["examples"]],
                         [("manual.md", "possible-move"), ("faq.md", "possible-move")])
        self.assertEqual(r["additional"], 2)

    def test_review_only_pages_are_complete_and_stop_at_cycles(self):
        self.write("plan.md", "# New title\n")
        self.write("how.md", "Requires: [policy](plan.md#previous)\n\nUses: [cycle](g00.md)")
        callers = [f"g{n:02}.md" for n in range(27)]
        for name in callers:
            self.write(name, f"Uses: [example for {name}](how.md)\n")
        rows = []
        for offset in (0, 12, 24):
            view = self.view("plan.md", query=":1", offset=offset)
            self.assertEqual(view.get("next_offset"), offset + 12 if offset < 24 else None)
            review = view["unit_impact"]["review"]
            self.assertEqual((review["files"], review["edges"]), (28, 29))
            rows.extend(review["examples"])
        self.assertEqual([row["file"] for row in rows], ["how.md", *callers, "how.md"])
        self.assertEqual((rows[0]["status"], rows[-1]["depth"]), ("missing-anchor", 3))

    def test_removed_intermediate_is_only_a_breadcrumb_to_live_consumers(self):
        self.chain()
        (self.root / "how.md").unlink()
        r = self.view("plan.md")["impact"]["review"]
        self.assertEqual((r["files"], r["additional"], r["documents"]), (1, 1, 1))
        self.assertTrue(r["examples"][0]["source_unavailable"])
        self.assertEqual([(e["file"], e["depth"]) for e in r["examples"]], [("how.md", 1), ("faq.md", 2)])

    def test_staged_checks_use_the_reviewed_snapshot_and_text_explains_the_difference(self):
        self.chain()
        self.commit()
        self.write("plan.md", "# Export\n\nFive per day.\n")
        git(self.root, "add", "plan.md")
        _, text = reports.context(self.root, ["plan.md"], query=":3")
        self.assertIn("Unit review: 2 files to inspect, 2 beyond confirmed dependencies", text)
        self.assertIn("faq.md:3 uses how.md (confirmed, review step 2)", text)
        self.write("plan.md", "# Export\n\nThree exports per day.\n")
        staged = self.check(scope="staged")["architecture"]["documents"]["impact"]
        current = self.check(scope="files", files=["plan.md"])["architecture"]["documents"]["impact"]
        self.assertEqual((staged["dependencies"], staged["review"]["additional"]), (0, 2))
        self.assertEqual(current["dependencies"], 2)
        self.assertNotIn("review", current)

    def test_downstream_of_an_unavailable_attachment_stays_visible(self):
        self.write("preview.md", "![Export chart](chart.png)\n")
        self.write("guide.md", "Uses: [preview](preview.md)\n")
        self.write("more.md", "[Chart](chart.png)\n")
        view = self.view("chart.png")
        self.assertEqual(view["impact"]["dependencies"], 0)
        self.assertEqual([(e["file"], e["status"]) for e in view["impact"]["review"]["examples"]],
                         [("preview.md", "missing-file"), ("guide.md", "resolved")])

    def test_single_source_rename_is_counted_once_and_keeps_broken_link_consumers(self):
        self.chain()
        self.write("book.md", "Uses: [steps](how.md)\n")
        (self.root / "how.md").rename(self.root / "manual.md")
        r = self.view("plan.md")["impact"]["review"]
        self.assertEqual((r["files"], r["additional"], r["documents"]), (3, 3, 3))
        self.assertEqual({e["file"] for e in r["examples"] if not e.get("source_unavailable")},
                         {"manual.md", "faq.md", "book.md"})

    def test_definite_paths_take_priority_and_broken_navigation_stays_direct(self):
        self.write("plan.md", "# Active\n")
        self.write("how.md", "Uses: [active](plan.md#active)\n\nUses: [legacy](plan.md#deleted)")
        self.write("faq.md", "Uses: [example](how.md)")
        self.write("nav.md", "[old](plan.md#deleted)")
        self.write("next.md", "Uses: [index](nav.md)")
        impact = self.view("plan.md")["impact"]
        self.assertEqual(impact["dependencies"], 2)
        self.assertEqual((impact["review"]["files"], impact["review"]["additional"]), (1, 0))
        self.assertEqual([x["file"] for x in impact["review"]["examples"]], ["how.md"])


def field(view, path, line):
    row = next(u for u in view["units"] if (u["file"], u["line"]) == (path, line))
    return {"file": path, "line": line, "hash": row["field_hash"], "context": "field"}


class FieldEvidence(Knowledge):
    body = "# 业务规则\n\n套餐限额为 3 次。\n\n账单保留 90 天。\n"

    def test_neighbours_require_explicit_consent_and_their_own_evidence(self):
        self.write("policy.md", self.body)
        self.write("export.md", "套餐达到额度后停止导出。")
        self.write("billing.md", "超过保留期限的账单需要归档。")
        self.write("both.md", "账单历史与套餐配额共同决定可以导出的记录。")
        v = self.view()
        scoped = decision(unit(v, "billing.md", 1), field(v, "policy.md", 5))
        service.record_decisions(self.root, [scoped,
            decision(unit(v, "export.md", 1), field(v, "policy.md", 3)),
            decision(unit(v, "both.md", 1), unit(v, "policy.md", 5))])
        self.write("policy.md", self.body.replace("3 次", "5 次"))
        rows = {r["file"]: r for r in self.view()["relations"]}
        self.assertEqual({p: r["status"] for p, r in rows.items()},
                         {"export.md": "stale", "billing.md": "confirmed", "both.md": "stale"})
        self.assertEqual(rows["billing.md"]["target_context"], "field")
        self.assertFalse(service.record_decisions(self.root, [scoped])["written"])
        self.assertEqual([(e.src, e.dst) for e in self.graph()[0].deps], [("billing.md", "policy.md")])
        self.write("policy.md", self.body.replace("90 天", "30 天"))
        self.assertEqual(next(r for r in self.view()["relations"] if r["file"] == "billing.md")["status"], "stale")

    def test_field_witness_still_binds_qualifiers_structure_and_order(self):
        body = "---\nversion: 2\n---\n# Plan\n\nOnly for staff.\n\n## Settings\n\nlimit: 3\n\ntimeout: 5 s\n"
        self.write("plan.md", body)
        self.write("memo.md", "Requests can time out.")
        v = self.view()
        claim = field(v, "plan.md", 12)
        service.record_decisions(self.root, [decision(claim, unit(v, "memo.md", 1))])
        self.write("plan.md", body.replace("limit: 3", "limit: 7\n"))
        row = self.view()["relations"][0]
        self.assertEqual((row["line"], row["status"], row["source_context"]), (13, "confirmed", "field"))
        for old, new in [("2", "1"), ("staff", "admins"), ("Settings", "Requests"), ("limit:", "quota:"),
                         ("3", "3 s"), ("3", "3 unless local"), ("3", "3\n\nProvisional."),
                         ("limit: 3\n\ntimeout: 5 s", "timeout: 5 s\n\nlimit: 3")]:
            with self.subTest(new=new):
                self.write("plan.md", body.replace(old, new))
                self.assertEqual(self.view()["relations"][0]["status"], "stale")

    def test_unknown_context_sequence_table_and_repeated_keys_stay_whole(self):
        for i, other in enumerate(["Only in v2.", "version: 1", "deadline: 10 days", "若启用则限额为 3 次。",
                                   "quota: 3", "QUOTA: 3", "1. Set hours to 3.", "> limit: 3", "{{ a }}",
                                   "limit: 4\nmore", "limit: 4 in v1", "limit: 4\n\n[ref]: other.md",
                                   "limit: 4\n\n<!-- not binding -->", "name | value\n---|---\na | 4"]):
            self.write(f"case{i}.md", f"# Settings\n\n{other}\n\nquota: 2\n")
        self.assertFalse(any(f["detail"].get("field_hash") for f in self.graph()[0].facts))

    def test_mode_and_digest_must_match_on_both_code_and_document_inputs(self):
        self.write("a.md", "a: 1\n\nb: 2\n")
        self.write("m.md", "See the quota.")
        self.write("lib.py", "A = 1\n")
        v = self.view("a.md", "m.md", "lib.py")
        src = unit(v, "m.md", 1)
        code = {"file": "lib.py", "line": 1, "hash": v["code"][0]["hash"]}
        local = field(v, "a.md", 3)
        for endpoint in ({**code, "context": "field"}, {**local, "context": "section"},
                         {**unit(v, "a.md", 3), "context": "field"}, {**local, "context": "unknown"}):
            with self.assertRaises(service.ServiceError):
                service.record_decisions(self.root, [decision(src, local), decision(src, endpoint)])
        self.assertNotIn("relations", self.view())


class ScopeEvidence(Knowledge):
    def setup_scopes(self):
        self.write("a.md", "# Alpha\n\ntimeout defaults to 3 s\n")
        self.write("b.md", "# Beta\n\ntimeout defaults to 4 s\n")
        self.write("c.md", "# Deployment\n\ntimeout defaults to 5 s\n")
        v = self.view()
        return [self.scope(v, "a", "a"), self.scope(v, "b", "b"), self.scope(v, "c", "a")]

    def scope(self, v, claim, heading, partition="service"):
        row = decision(unit(v, claim + ".md", 3), unit(v, heading + ".md", 1),
                       "scope", partition=partition)
        row.update(decision="The timeout is specific to one service.",
                   reason="The service contract makes these services mutually exclusive for this setting.")
        row["doc_relations"][0]["subject"] = "timeout (default)"
        return row

    def pairs(self):
        return {tuple(sorted((f["file"], f["detail"]["target"]))) for f in self.graph()[0].facts
                if f["kind"] == "doc.candidate" and f["detail"]["role"] == "compare"}

    def test_scope_requires_evidence_preserves_unassigned_claims_and_respects_same_scope(self):
        rows = self.setup_scopes()
        self.assertTrue(service.record_decisions(self.root, rows[:2])["written"])
        self.assertFalse(service.record_decisions(self.root, rows[:2])["written"])
        self.assertEqual(self.pairs(), {("a.md", "c.md"), ("b.md", "c.md")})
        service.record_decisions(self.root, rows[2:])
        self.assertEqual(self.pairs(), {("a.md", "c.md")})
        self.assertFalse(self.graph()[0].deps)
        self.assertEqual(self.view("b.md")["impact"]["edges"], 0)
        self.assertEqual({r["scope_label"] for r in self.view()["relations"]}, {"Alpha", "Beta"})
        self.write("d.md", "# Gamma\n\ntimeout defaults to 7 s\n")
        self.assertTrue(any("d.md" in edge for edge in self.pairs()))
        self.write("b.md", "# Beta\n\ntimeout defaults to 9 s\n")
        self.assertTrue(any("b.md" in edge for edge in self.pairs()))
        self.assertIn("BND-05", self.check(scope="files", files=["b.md"])["self_review"])

    def test_changed_scope_anchor_reopens_its_own_external_claim_in_incremental_check(self):
        self.setup_scopes()
        self.write("catalog.md", "# Alpha\n\n# Beta\n")
        v = self.view()
        rows = [self.scope(v, f, "catalog") for f in "abc"]
        rows[1]["doc_relations"][0]["target"] = unit(v, "catalog.md", 3)
        service.record_decisions(self.root, rows)
        self.assertEqual(self.pairs(), {("a.md", "c.md")})
        self.write("catalog.md", "# Alpha\n\n# Retired service\n")
        result = self.check(scope="files", files=["catalog.md"])
        self.assertTrue({"CMP-06", "BND-05"}.issubset(result["self_review"]))
        self.assertTrue(any("b.md" in edge for edge in self.pairs()))
        self.assertIn("b.md", result["standard"]["assessment"]["evidence_files"]["CMP-06"])
        self.assertTrue(any("b.md" in (r["file"], r["target"]) for r in self.view("catalog.md")["candidates"]))
        self.assertNotIn("candidates", self.view("catalog.md", query=":1"))
        self.assertTrue(self.view("catalog.md", query=":3")["candidates"])

    def test_multiple_axes_or_identical_headings_do_not_prove_disjointness(self):
        rows = self.setup_scopes()
        rows[1]["doc_relations"][0]["partition"] = "platform"
        service.record_decisions(self.root, rows[:2])
        self.assertIn(("a.md", "b.md"), self.pairs())
        self.write("b.md", "# Alpha\n\ntimeout defaults to 4 s\n")
        v = self.view()
        item = self.scope(v, "b", "b")
        item["doc_relations"][0]["replaces"] = next(r["key"] for r in v["relations"] if r["file"] == "b.md")
        service.record_decisions(self.root, [item])
        self.assertIn(("a.md", "b.md"), self.pairs())

    def test_scope_does_not_overwrite_other_relations_or_hide_code_comparisons(self):
        self.write("a.md", "# Alpha\n\nfetch.timeout defaults to 3\n")
        self.write("b.md", "# Beta\n\nfetch.timeout defaults to 4\n")
        self.write("io.py", "def fetch(timeout=3): pass\n")
        v = self.view()
        a = self.scope(v, "a", "a")
        b = self.scope(v, "b", "b")
        for row in (a, b):
            row["doc_relations"][0]["subject"] = "fetch.timeout (default)"
        ref = decision(unit(v, "a.md", 3), unit(v, "a.md", 1), "reference")
        ref["doc_relations"][0]["subject"] = "fetch.timeout (default)"
        service.record_decisions(self.root, [a, ref, b])
        self.assertEqual(self.pairs(), {("a.md", "io.py"), ("b.md", "io.py")})
        v = self.view()
        self.assertEqual(len(v["relations"]), 3)
        key = next(r["key"] for r in v["relations"] if r["role"] == "scope")
        service.record_decisions(self.root, [{"rule": "CMP-06", "decision": "Compare both again.",
                                              "reason": "The partition is disputed.", "retire_doc_relations": [key]}])
        self.assertIn(("a.md", "b.md"), self.pairs())
        self.assertEqual(len(self.view()["relations"]), 2)

    def test_ambiguous_or_unsubstantiated_scope_rejects_the_whole_batch(self):
        rows = self.setup_scopes()
        v = self.view()
        self.write("doc.md", "# Alpha\n\nFor normal users.\n")
        self.write("lib.py", "LIMIT = 1\n")
        w = self.view("doc.md", "lib.py")
        code = {"file": "lib.py", "line": 1, "hash": w["code"][0]["hash"]}
        for changes in ({"partition": ""}, {"partition": " "}, {"partition": "a" * 81},
                        {"kind": "independent"}, {"subject": "timeout"}, {"target": unit(v, "a.md", 3)},
                        {"target": code}, {"source": unit(w, "doc.md", 3)}, {"source": code}):
            with self.subTest(changes=changes), self.assertRaises(service.ServiceError):
                item = {**rows[1], "doc_relations": [{**rows[1]["doc_relations"][0], **changes}]}
                service.record_decisions(self.root, [rows[0], item])
        with self.assertRaisesRegex(service.ServiceError, "one conclusion"):
            service.record_decisions(self.root, [rows[0], self.scope(v, "a", "b")])
        self.assertNotIn("relations", self.view())
        r = service.record_decisions(self.root, rows[:1])["recorded"]["doc_relations"][0]
        move = self.scope(v, "a", "b")
        with self.assertRaisesRegex(service.ServiceError, "replaces"):
            service.record_decisions(self.root, [move])
        move["doc_relations"][0]["replaces"] = r["key"]
        service.record_decisions(self.root, [move])
        self.assertEqual(self.view()["relations"][0]["scope_label"], "Beta")

    def test_scope_and_pair_decisions_cover_every_unresolved_claim(self):
        # A slow exhaustive oracle is practical here. Production selects a bounded
        # set of representatives instead of listing every pair.
        names = ("a.md", "b.md", "c.md")
        pairs = list(combinations(range(3), 2))
        subject = "timeout (default)"
        for values, groups in product(product("123", repeat=3), product(("", "A", "B"), repeat=3)):
            facts = []
            for i, name in enumerate(names):
                facts.append({"file": name, "line": 1, "kind": "doc.unit", "detail": {"type": "table"}})
                facts.append({"file": name, "line": 1, "kind": "doc.definition", "detail": {
                    "name": "timeout", "aspect": "default", "value": values[i]}})
                if groups[i]:
                    facts.append({"file": name, "line": 1, "kind": "doc.relation", "detail": {
                        "role": "scope", "partition": "service", "scope_label": groups[i], "subject": subject,
                        "status": "confirmed", "target": "scope.md", "target_line": i + 1}})
            for answers in product((False, True), repeat=3):
                decided, remaining = [], set()
                for (a, b), answered in zip(pairs, answers):
                    if answered:
                        decided.append({"file": names[a], "line": 1, "kind": "doc.relation", "detail": {
                            "role": "independent", "subject": subject, "status": "confirmed",
                            "target": names[b], "target_line": 1}})
                    elif values[a] != values[b] and not (groups[a] and groups[b] and groups[a] != groups[b]):
                        remaining.add(frozenset((names[a], names[b])))
                leads = list(knowledge.candidates(facts + decided))
                actual = {frozenset((f["file"], f["detail"]["target"])) for f in leads}
                self.assertEqual(len(actual), len(leads))
                self.assertTrue(actual <= remaining)
                self.assertEqual(set().union(*actual), set().union(*remaining), (values, groups, answers))


class Quantities(Knowledge):
    def test_two_thousand_fields_surface_only_the_ten_changed_types(self):
        for name in ("a.md", "b.md"):
            rows = ["# Parameters\n\n"]
            for n in range(1000):
                value = "string" if n % 2 else "number"
                if name == "b.md" and n % 100 == 0:
                    value = "unknown"
                rows.append(f"## key{n}\n\nType: `{value}`\n\n")
            self.write(name, "".join(rows))
        graph, _ = self.graph()
        self.assertEqual(sum(f["kind"] == "doc.definition" for f in graph.facts), 2000)
        actual = [(f["file"], f["line"], f["detail"]["target"], f["detail"]["target_line"], f["detail"]["role"])
                  for f in graph.facts if f["kind"] == "doc.candidate"]
        expected = [("b.md", line, "a.md", line, "compare") for line in range(5, 4005, 400)]
        self.assertCountEqual(actual, expected)

    def test_local_field_copies_do_not_hide_repeated_instructions_or_unknown_owners(self):
        field = "Type: `boolean`\\\nDefault: `true`"
        text = "Check the account before approving a change."
        self.write("api.md", f"# API\n\n## first\n\n{field}\n\n{text}\n\n## second\n\n{field}\n\n{text}\n")
        first = self.view()
        row, = first["candidates"]
        self.assertEqual((row["role"], row["line"], row["target_line"]), ("duplicate", 15, 8))
        self.assertFalse(self.graph()[0].deps)
        self.write("loose.md", field + "\n")
        self.assertEqual(len(self.view()["candidates"]), 2)
        self.write("loose.md", "")
        item = decision(unit(first, "api.md", 5), unit(first, "api.md", 12), "sync")
        item["doc_relations"][0]["subject"] = "identical paragraph"
        service.record_decisions(self.root, [item])
        self.assertEqual(self.view()["relations"][0]["status"], "confirmed")
        self.write("api.md", (self.root / "api.md").read_text().replace("true", "false", 1))
        self.assertEqual(self.view()["relations"][0]["status"], "stale")

    def test_only_complete_parameter_fields_can_skip_duplicate_review(self):
        for block, count in (("类型：`string`", 0), ("Type: `string`\nValues: `'a' | 'b'`", 0),
                             ("Type: `string` for paid users", 1), ("Type: `number`\nExcept for archived accounts.", 1),
                             ("Type: [`string`](https://example.org)", 1), ("Type: `string`\nExtra: `data`", 1),
                             ("Type: `string`\\\nDefault: `a`\\\nDefault: `b`", 1)):
            self.write("api.md", f"# API\n\n## first\n\n{block}\n\n## second\n\n{block}\n")
            rows = [r for r in self.view().get("candidates", ()) if r["role"] == "duplicate"]
            self.assertEqual(len(rows), count, block)
        self.write("api.md", "# API\n\n## first\n\nType: `string`\nDefault: `a`\nDefault: `b`\n")
        self.assertEqual(self.comparisons()[0]["subject"], "Default (definition)")
        self.write("api.md", "# Examples\n\n## first\n\nType: `number`\n\n## second\n\nType: `number`\n")
        self.assertEqual(self.view()["candidates"][0]["role"], "duplicate")

    def test_default_fields_require_siblings_and_keep_same_option_contrasts(self):
        guide = "# Client\n\n## Cache\n\n### limit\n\n- Default: `4`\n\n### ready\n\n- Default: `true`\n"
        self.write("first.md", guide)
        self.write("second.md", guide.replace("`4`", "`5`"))
        row, = self.comparisons()
        self.assertEqual((row["value_line"], row["target_value_line"]), (7, 7))
        self.write("second.md", guide.replace("Cache", "Queue").replace("`4`", "`5`"))
        self.assertFalse(self.comparisons())
        self.write("second.md", "## `cache.<key>`\n\nDefault: `None`\n\n## `cache.size`\n\nDefault: `8`\n")
        self.assertFalse(self.comparisons())
        self.write("other.md", "Default: `0`\n")
        self.assertTrue(self.comparisons())

    def test_repeated_field_labels_compare_the_same_option_across_manuals(self):
        guide = "# API\n\n## size\n\nType: `number`\n\n## `shade`\n\nType: `string`\n"
        self.write("a.md", guide)
        self.write("b.md", guide.replace("`number`", "`boolean`"))
        comparisons = self.comparisons()
        self.assertEqual(len(comparisons), 1)
        self.assertEqual((comparisons[0]["subject"], comparisons[0]["target_line"], comparisons[0]["value_line"]),
                         ("Type (definition)", 5, 5))
        self.assertFalse(self.graph()[0].deps)
        self.write("b.md", guide)
        self.assertFalse(self.comparisons())
        self.assertEqual(len(self.view()["definitions"]), 4)
        self.write("c.md", "Type: `unknown`\n")
        self.assertTrue(self.comparisons())
        self.assertTrue(all(row["target"] == "c.md" or row["document_value"] == "unknown"
                            for row in self.comparisons()))

    def test_field_grouping_requires_repeated_structure_and_preserves_named_claims(self):
        self.write("guide.md", "# 参数\n\n## 宽度\n\n类型：`number`\n默认值：`3`\n\n"
                               "## 颜色\n\n类型：`string`\n默认值：`blue`\n")
        self.assertFalse(self.comparisons())
        self.write("other.md", "# 文档\n\n## one\n\nRate: `1`\n\n## two\n\nRate: `2`\n")
        self.assertEqual([d["subject"] for d in self.comparisons()], ["Rate (definition)"])
        self.write("isolated.md", "# API\n\n## one\n\nType: `boolean`\n")
        self.write("peer.md", "# API\n\n## two\n\nType: `string`\n")
        self.assertTrue(any(d["subject"] == "Type (definition)" for d in self.comparisons()))

    def test_field_pattern_does_not_qualify_an_unrelated_chapter(self):
        self.write("mixed.md", "# Manual\n\n## API\n\n### count\n\nType: `number`\n\n"
                               "### title\n\nType: `string`\n\n## Protocol\n\n### token\n\nType: `bytes`\n")
        pairs = self.comparisons()
        self.assertEqual(len(pairs), 2)
        self.assertTrue(all("bytes" in (r["document_value"], r["target_value"]) for r in pairs))

    def test_dotted_fields_keep_parent_names_and_compare_matching_members(self):
        first = "# Hooks\n\n## load.start\n\nType: `string`\\\nDefault: `'begin'`\n"
        second = "\n## save.start\n\nType: `string`\\\nDefault: `'writing'`\n"
        self.write("a.md", first + second)
        self.assertFalse(self.comparisons())
        self.write("b.md", first.replace("begin", "boot") + second)
        row, = self.comparisons()
        self.assertEqual((row["subject"], row["value_line"], row["target_value_line"]),
                         ("Default (definition)", 6, 6))

    def test_field_inference_never_overrides_manual_scope_or_code_comparisons(self):
        self.write("guide.md", "# API\n\n## unit\n\nType: `number`\n\n## label\n\nType: `string`\n")
        facts = [f for f in self.graph()[0].facts if f["kind"].startswith("doc.")]
        decl = {"file": "types.py", "line": 1, "detail": {"name": "Type", "aspect": "definition", "value": "int"}}
        self.assertEqual(sum("code_value" in f["detail"] for f in knowledge.candidates(facts, [decl])), 2)
        for status in ("confirmed", "stale"):
            scope = {"file": "guide.md", "line": 5, "kind": "doc.relation", "detail": {
                "target": "guide.md", "target_line": 1, "subject": "Type (definition)",
                "role": "scope", "status": status, "partition": "service", "scope_label": "API"}}
            row, = [f["detail"] for f in knowledge.candidates(facts + [scope]) if f["detail"]["role"] == "compare"]
            self.assertEqual("stale_scopes" in row, status == "stale")

    def comparisons(self):
        return [f["detail"] for f in self.graph()[0].facts
                if f["kind"] == "doc.candidate" and f["detail"]["role"] == "compare"]

    def test_equal_positive_durations_skip_only_the_value_difference(self):
        values = ["60 秒", "1 分钟", "60s", "1 min", "60000 ms", "60.000000000000 seconds", "60000毫秒"]
        for i, value in enumerate(values):
            self.write(f"guide-{i}.md", f"超时默认值为 {value}。\n")
        self.assertFalse(self.comparisons())
        self.assertCountEqual([d["value"] for d in self.view()["definitions"]], values)
        self.write("timer.md", "超时默认值为 60000.000000000001 ms。\n")
        leads = self.comparisons()
        self.assertEqual(len(leads), len(values))
        self.assertEqual({v for r in leads for v in (r["document_value"], r["target_value"])},
                         set(values) | {"60000.000000000001 ms"})

    def test_exact_fractional_conversions_keep_literals_sentinels_and_unknown_units(self):
        same = [("1.5 min", "90 s"), ("0.001 秒", "1 ms"), ("1 小时", "60 minutes"),
                ("9007199254740993 s", "9007199254740993000 ms")]
        different = [("5 ms", "5 s"), ("1 m", "60 s"), ("1 day", "24 h"), ("1 H", "60 min"),
                     ("-1 s", "-1000 ms"), ("0 s", "0 ms"), ("`60 s`", "1 min"),
                     ("1 KB", "1000 bytes"), ("9007199254740993 s", "9007199254740992000 ms")]
        for n, (left, right) in enumerate(same + different):
            self.write(f"a{n}.md", f"key{n}: {left}\n")
            self.write(f"b{n}.md", f"key{n}: {right}\n")
        self.assertEqual({r["subject"] for r in self.comparisons()},
                         {f"key{i + len(same)} (definition)" for i in range(len(different))})

    def test_identical_conditions_compare_without_merging_others_or_matching_code(self):
        self.write("a.md", "超时默认值为 30 秒，仅适用于基础套餐。\n")
        self.write("b.md", "超时默认值为 1 分钟，仅适用于基础套餐。\n")
        self.write("c.md", "超时默认值为 9 秒，仅适用于专业套餐。\n")
        self.write("d.md", "超时默认值为 3 秒。\n")
        self.write("api.py", "def fetch(timeout=6): pass\n")
        self.write("default.md", "fetch.timeout defaults to 8 s in v1.\n")
        self.write("usage.md", "fetch.timeout defaults to 9000 ms in v1.\n")
        self.write("v2.md", "fetch.timeout defaults to 11 s in v2.\n")
        self.write("plain.md", "fetch.timeout defaults to 6 s.\n")
        leads = self.comparisons()
        self.assertEqual(len(leads), 3)
        self.assertEqual([c["code_value"] for c in leads if "code_value" in c], ["6"])
        docs = [c for c in leads if "target_value" in c]
        self.assertEqual({c["qualifier"] for c in docs}, {"仅适用于基础套餐", "in v1"})
        self.assertTrue(all(c["qualifier"] in c["subject"] for c in docs))
        self.write("b.md", "超时默认值为 0.5 分钟，仅适用于基础套餐。\n")
        self.assertEqual(len(self.comparisons()), 2)

    def test_no_inference_from_negation_exceptions_ranges_or_unknown_expressions(self):
        for i, guard in enumerate(["，不适用于基础套餐。", "，仅适用于基础套餐，节日除外。", " to 99 s",
                                   " in v1 except weekends", " for A or B", " (legacy)", " + retry()"]):
            for j in (1, 2):
                self.write(f"g{i}-{j}.md", f"option{i}: {j} s{guard}\n")
        self.assertFalse(self.comparisons())
        self.assertTrue(all(f["detail"]["qualified"] for f in self.graph()[0].facts
                            if f["kind"] == "doc.definition"))

    def test_table_comparisons_preserve_every_explicit_scope_column(self):
        header = "| Field | Default | Environment | Version |\n|---|---|---|---|\n"
        for i, (value, env, version) in enumerate([("1 min", "prod", "v1"), ("30s", "prod", "v1"),
                                                   ("3s", "dev", "v1"), ("6s", "prod", "v2"),
                                                   ("7s", "prod", ""), ("8s", "prod", "")]):
            self.write(f"{i}.md", header + f"| timeout | {value} | {env} | {version} |\n")
        row, = self.comparisons()
        self.assertEqual(row["qualifier"], "environment=prod, version=v1")
        self.assertEqual({row["document_value"], row["target_value"]}, {"1 min", "30s"})
        self.assertEqual((row["value_line"], row["target_value_line"]), (3, 3))

    def test_qualified_decisions_bind_the_condition_and_do_not_hide_a_new_version(self):
        self.write("a.md", "timeout defaults to 10 s in v1.\n")
        self.write("b.md", "timeout defaults to 20 s in v1.\n")
        self.write("c.md", "timeout defaults to 30 s in v2.\n")
        v = self.view()
        c, = v["candidates"]
        item = decision(unit(v, c["file"], 1), unit(v, c["target"], 1), "independent")
        item["doc_relations"][0]["subject"] = c["subject"]
        service.record_decisions(self.root, [item])
        self.assertFalse(self.comparisons())
        self.write("b.md", "timeout defaults to 20 s in v2.\n")
        current = self.view()
        self.assertEqual(current["relations"][0]["status"], "stale")
        self.assertEqual([r["qualifier"] for r in current["candidates"]], ["in v2"])

    def test_equivalent_spelling_does_not_refresh_authority_or_remove_a_code_check(self):
        self.write("example.md", "fetch.timeout defaults to 60 s.\n")
        self.write("spec.md", "fetch.timeout defaults to 1 min.\n")
        self.write("api.py", "def fetch(timeout=60): pass\n")
        v = self.view("example.md", "spec.md", "api.py")
        self.assertEqual([r["target"] for r in v["candidates"]], ["api.py", "api.py"])
        service.record_decisions(self.root, [decision(unit(v, "example.md", 1), unit(v, "spec.md", 1))])
        self.write("spec.md", "fetch.timeout defaults to 60000 ms.\n")
        self.assertEqual(self.view()["relations"][0]["status"], "stale")
        self.assertEqual([r["target"] for r in self.comparisons()], ["api.py", "api.py"])


class Propositions(Knowledge):
    def test_exact_evidence_and_independent_facets(self):
        text = "免费用户每天最多导出三份报表，企业邀请用户除外。"
        self.write("plan.md", "# 套餐\r\n\r\n" + text)
        self.write("faq.md", "若通过审核，免费用户每个自然日至少导出5次报表。")
        self.write("mobile.md", "免费用户滚动24小时最多导出3份报表。")
        self.write("reset.md", "免费用户每天最多重置三次密码。")
        self.write("admin.md", "管理员每天最多导出三份报表。")
        self.write("secrets/private.md", text)
        d = self.view("plan.md", query=":3")
        p = d["proposition_review"]
        claim, = p["selected"]
        self.assertEqual(claim["hash"], unit(d, "plan.md", 3)["hash"])
        self.assertEqual((claim["period_kind"], claim["value"], claim["operator"]), ("unspecified", "3", "le"))
        self.assertEqual(claim["evidence"], {"actor": "免费用户", "period": "每天", "bound": "最多",
                         "action": "导出", "literal": "三", "unit": "份", "object": "报表", "exception": "企业邀请用户"})
        self.assertEqual({k: text[a:b] for k, (a, b) in claim["fields"].items()}, claim["evidence"])
        changes = {x["other"]["file"]: set(x["differences"]) for x in p["items"]}
        self.assertEqual(changes, {"faq.md": {"operator", "value", "unit", "period", "period_kind",
                                                "trigger", "condition", "exception"},
                                   "mobile.md": {"period_kind", "period", "exception"}})
        self.assertNotIn("proposition_review", self.view("secrets/private.md", query=":1"))
        self.assertFalse(self.graph()[0].deps)

    def test_remaining_context_and_multiple_statements_keep_distinct_addresses(self):
        body = ("The default timeout for network inactivity is five seconds. Only for new clients.\n"
                "The default timeout for network inactivity is 10 seconds.")
        self.write("usage.md", body)
        v = self.view("usage.md", query=":2")["proposition_review"]
        self.assertEqual([(r["ordinal"], r["value"]) for r in v["selected"]], [(0, "5"), (1, "10")])
        claim = v["selected"][1]
        self.assertEqual((claim["line"], claim["sentence_line"]), (1, 2))
        start, end = claim["fields"]["literal"]
        self.assertEqual(body[start:end], "10")
        a, b = claim["unparsed"][0]
        self.assertIn("Only for new clients", body[a:b])
        self.assertEqual(v["items"][0]["differences"], ["value"])
        self.assertEqual(v["count"], 1)

    def test_unknown_and_negative_forms_never_infer_a_limit(self):
        texts = ["用户每天最多导出三份或十份报表。", "用户每天最多导出一百二十份报表。",
                 "用户每天最多不能导出三份报表。", "成员每天最多导出3份报表？",
                 "Users may not export at most five reports daily.", "Users may export at most 3 or 5 reports daily.",
                 "`Users may export up to five reports daily.`", "~~~\n用户每天最多导出三份报表。\n~~~"]
        body = "\n\n".join(texts)
        file = self.write("notes.md", body)
        self.assertFalse(any(f["detail"].get("propositions") for f in self.graph()[0].facts if f["kind"] == "doc.unit"))
        self.assertEqual(file.read_bytes(), body.encode())

    def test_ambiguous_prefixes_and_fragments_are_not_conditions(self):
        for i, text in enumerate(("当前版本，默认启用日志。", "若干天后，服务恢复。",
                                  "If enabled, clients may...", "Members who can read are welcome.")):
            self.write(f"{i}.md", text)
            self.assertNotIn("proposition_review", self.view(f"{i}.md", query=":1"))
        self.write("en.md", "If registered, members may borrow up to two books daily.")
        p = self.view("en.md", query=":1")["proposition_review"]["selected"][0]
        self.assertEqual((p["evidence"]["condition"], p["operator"], p["value"]), ("registered", "le", "2"))

    def test_condition_converse_and_modal_are_not_interchangeable(self):
        self.write("a.md", "如果已登记，则允许进入，否则拒绝入馆。")
        self.write("b.md", "只有已登记，才允许进入。")
        self.write("c.md", "如果未登记，则允许进入。")
        d = self.view("a.md", query=":1")["proposition_review"]
        self.assertEqual(d["selected"][0]["evidence"]["otherwise"], "否则拒绝入馆")
        self.assertEqual(d["count"], 1)
        self.assertEqual(d["items"][0]["differences"], ["trigger", "consequence", "otherwise"])
        self.write("d.md", "Staff must keep receipts.")
        self.write("e.md", "Staff must not keep receipts.")
        rel = self.view("d.md", query=":1")["proposition_review"]
        self.assertEqual(rel["items"][0]["differences"], ["modal"])
        self.assertEqual(rel["items"][0]["other"]["evidence"]["modal"], "must not")
        self.assertNotIn("operator", rel["selected"][0])
        self.assertFalse(self.graph()[0].deps)

    def test_review_paging_and_invalidation(self):
        self.write("club.md", "Members may borrow up to three books daily, except guests.")
        for i in range(14):
            self.write(f"area{i:02}.md", "Members must borrow at least 4 books every 24 hours.")
        def review(offset=0):
            return self.view("club.md", query=":1", offset=offset)["proposition_review"]
        first = review()
        self.assertEqual((first["count"], first["next_offset"]), (14, 12))
        self.assertEqual(len(review(12)["items"]), 2)
        row = first["items"][0]
        self.assertEqual(row["other"]["period_kind"], "interval")
        self.assertIn("modal", row["differences"])
        entry = decision(unit(self.view("club.md"), "club.md", 1),
                         unit(self.view("area00.md"), "area00.md", 1), "independent", subject=first["subject"])
        service.record_decisions(self.root, [entry])
        self.assertEqual(review()["count"], 13)
        self.write("area00.md", "Members must borrow at least 5 books every 24 hours.")
        self.assertEqual(review()["count"], 14)


class StatementRoles(Knowledge):
    def test_same_quantity_different_roles(self):
        roles = ("fact", "constraint", "commitment", "default", "example")
        for sentences in (
                ("重试次数当前为5次。", "重试次数不得超过5次。", "重试次数保证至少5次。",
                 "重试次数默认为5次。", "例如，重试次数为5次。"),
                ("The timeout is currently five seconds.", "The timeout must not exceed five seconds.",
                 "The timeout is guaranteed to be at least five seconds.", "The default timeout is five seconds.",
                 "For example, the timeout is five seconds.")):
            for role, text in zip(roles, sentences):
                self.write(role + ".md", text)
            for role, text in zip(roles, sentences):
                with self.subTest(text=text):
                    review = self.view(role + ".md", query=":1")["proposition_review"]
                    row, = review["selected"]
                    self.assertEqual((row["role"], row["value"]), (role, "5"))
                    self.assertEqual({k: text[a:b] for k, (a, b) in row["fields"].items()}, row["evidence"])
                    self.assertEqual({p["other"]["role"] for p in review["items"]}, set(roles) - {role})
                    for pair in review["items"]:
                        self.assertIn("role", pair["differences"])
                        self.assertEqual(pair["constraint"]["relation"], "unknown")
                        self.assertIsNone(pair["constraint"]["other_preserves_source"])
        self.assertFalse(self.graph()[0].deps)

    def test_examples_and_ambiguity_are_not_binding(self):
        for prefix in ("例如，", "假设", "# 示例\n\n## 连接\n\n", "# Examples {#demo}\n\n"):
            for n in (1, 2):
                self.write(f"{n}.md", f"{prefix}超时默认为{n}秒。")
            review = self.view("1.md", query=f":{prefix.count(chr(10)) + 1}")["proposition_review"]
            self.assertEqual(review["selected"][0]["role"], "example")
            self.assertEqual(review["items"][0]["constraint"]["relation"], "unknown")
        for sentence in ("Users may read files.", "会员可以进入大厅。", "若完成审核，则允许进入。"):
            self.write("ambiguous.md", sentence)
            row, = self.view("ambiguous.md", query=":1")["proposition_review"]["selected"]
            self.assertEqual(row["role"], "unknown")

    def test_scope_and_negation(self):
        for text in ("服务不保证至少5次。", "系统可能支持5次。", "The timeout is not currently five seconds.",
                     "服务保证至少5次？"):
            self.write("note.md", text)
            self.assertNotIn("proposition_review", self.view("note.md", query=":1"))
        self.write("note.md", "The timeout must not exceed 5 or 10 seconds.")
        row, = self.view("note.md", query=":1")["proposition_review"]["selected"]
        self.assertNotIn("value", row)
        self.write("a.md", "系统当前支持5次。")
        self.write("b.md", "系统保证至少支持5次。")
        p = self.view("a.md", query=":1")["proposition_review"]
        self.assertEqual(p["selected"][0]["role"], "fact")
        self.assertEqual(p["items"][0]["other"]["role"], "commitment")
        self.assertEqual(p["items"][0]["constraint"]["relation"], "unknown")

    def test_numerical_relations_remain_protected_by_type(self):
        for text, role in (("重试次数当前为5次。", "fact"), ("重试次数不得超过5次。", "constraint"),
                           ("重试次数保证至少5次。", "commitment"), ("重试次数默认为5次。", "default"),
                           ("例如，重试次数为5次。", "example")):
            self.write("claim.md", text)
            row, = self.view("claim.md", query=":1")["proposition_review"]["selected"]
            self.assertEqual(row["role"], role)
            result = knowledge.compare_constraints(row, {**row, "value": "6"})
            expected = {"constraint": "entails", "default": "disjoint"}.get(role, "unknown")
            self.assertEqual(result["relation"], expected)

    def test_metric_scope_and_units(self):
        self.write("a.md", "# 示例\n\n## 测试\n\n超时不得超过5秒。\n\n# 正式\n\n超时不得超过5秒。")
        row, = self.view("a.md", query=":5")["proposition_review"]["selected"]
        self.assertEqual((row["role"], row["example_line"]), ("example", 1))
        for bound, expected in (("必须至少6秒", "disjoint"), ("不得超过6分钟", "unknown"),
                                ("不得超过6秒", "entails"), ("不得超过6.5秒", "unknown")):
            self.write("b.md", f"# 正式\n\n超时{bound}。")
            review = self.view("a.md", query=":9")["proposition_review"]
            self.assertEqual(review["selected"][0]["role"], "constraint")
            pair, = [p for p in review["items"] if p["other"]["file"] == "b.md"]
            self.assertEqual(pair["constraint"]["relation"], expected, bound)


class OrdinaryMaintenance(Knowledge):
    def test_asset_notices_respect_catalog_scope_and_keep_new_icons_separate(self):
        self.write("ui/notices/atlas.md", "Attribution\n")
        self.write("ui/static/atlas.min.css", "body{}")
        self.write("ui/static/icons/old.svg", '<svg class="zz zz-old"/>')
        self.commit()
        self.write("ui/static/atlas.min.css", "body{width:100%}")
        self.write("ui/static/atlas.bundle.min.js", "void 0")
        self.write("other/atlas.min.css", "body{}")
        self.write("ui/static/atlas-test.min.js", "void 0")
        self.write("ui/static/icons/old.svg", '<svg class="zz zz-old" aria-hidden="true"/>')
        self.write("ui/static/icons/one.svg", '<svg class="zz zz-one"/>')
        self.write("ui/static/icons/two.svg", '<svg class="yy yy-two"/>')
        self.write("ui/static/icons/map.svg", '<!-- <svg class="zz zz-map"/> -->')

        def notices(*args):
            return [r for r in self.view(*args).get("maintenance", {}).get("items", [])
                    if r["action"].startswith("review_asset_")]

        bundle, = notices()
        self.assertEqual((bundle["file"], bundle["asset_count"], bundle["notice_edited"]),
                         ("ui/notices/atlas.md", 2, False))
        self.write("ui/static/icons/two.svg", '<svg width="12" class="zz zz-two"/>')
        bundle, family = notices()
        self.assertEqual((family["action"], family["asset_count"]), ("review_asset_origin", 2))
        self.assertNotIn("notice_candidate", family)
        self.assertNotIn("target", family)
        self.write("ui/notices/atlas.md", "Updated attribution\n")
        self.write("ui/notices/vector-icons.md", "Source pending\n")
        bundle, family = notices()
        self.assertTrue(bundle["notice_edited"])
        self.assertEqual(family["notice_candidate"], "ui/notices/vector-icons.md")
        self.assertEqual(notices("ui/notices/atlas.md"), [])
        self.write("ui/notices/other-icons.md", "Different source\n")
        self.assertNotIn("notice_candidate", notices()[1])

    def test_asset_notices_bound_git_queries_and_skip_unrelated_assets(self):
        self.write("README.md", "Overview\n")
        self.commit()
        for i in range(33):
            self.write(f"icons/a{i}.svg", f'<svg class="xx xx-a{i}"/>')
        self.assertNotIn("asset_notice_budget", self.view().get("discovery_limits", []))
        self.write("licenses/atlas.md", "Source\n")
        self.assertIn("asset_notice_budget", self.view()["discovery_limits"])

    def test_table_variant_uses_header_and_distinguishes_reversed_conditions(self):
        self.write("views.py", "def render(opts, compact):\n    return opts\n")
        table = "| Type | layout | Options |\n| --- | --- | --- |\n"
        old = "| Card compact=False | `full.xml` | border |\n"
        new = "| Card compact=True | small.xml | border |\n"
        self.write("guide.md", table + old)
        self.commit()
        source = ("def render(opts, compact):\n    if compact:\n"
                  "        if opts.get('layout') == 'full.xml':\n"
                  "            opts['layout'] = 'small.xml'\n    return opts\n")
        self.write("views.py", source)

        def rows():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_table_variant"]

        row, = rows()
        self.assertEqual((row["header_line"], row["key_column"], row["line"], row["status"]), (1, 2, 3, "candidate"))
        self.write("guide.md", table + old + new.replace("border", "private-caption"))
        row, = rows()
        self.assertEqual(row["changed_columns"], [3])
        self.assertNotIn("private-caption", str(row))
        self.write("guide.md", table + old.replace("False", "True") + new.replace("True", "False"))
        self.assertTrue(rows()[0]["verify_condition"])
        self.write("guide.md", table + old + new)
        self.assertEqual(rows(), [])
        for wrong in (table + old + old, table.replace("layout", "filename") + old,
                      "```md\n" + table + old + "```\n"):
            self.write("guide.md", wrong)
            self.assertEqual(rows(), [])
        self.write("guide.md", table + old)
        for wrong in (source.replace("opts[", "other["), '"""' + source + '"""\n'):
            self.write("views.py", wrong)
            self.assertEqual(rows(), [])

    def test_source_copy_large_edit_keeps_existing_endpoints_and_declaration_group(self):
        sentence = "The service retries a pending export only when its queue is available."
        self.write("guide.md", sentence + "\n\nCall `external_hook` for details.\n")
        self.write("types/api.d.ts", "/**\n * " + sentence + "\n */\nexport declare function start(): void;\n")
        self.write("hook.py", "def external_hook(): pass\n")
        for i in range(35):
            self.write(f"src/part{i}.py", "pass\n")
        self.commit()
        self.write("types/api.d.ts", "export declare function start(): void;\n")
        self.write("hook.py", "def external_hook(count): pass\n")
        for i in range(35):
            self.write(f"src/part{i}.py", "print(1)\n")
        docs = self.view()
        self.assertIn("source_diff_budget", docs["discovery_limits"])
        rows = docs["maintenance"]["items"]
        self.assertTrue(any(r.get("target") == "hook.py" and r.get("touches_edit") for r in rows))
        self.assertTrue(any(r["action"] == "review_source_copy" and r["base_source_line"] == 2 for r in rows))

    def test_source_copy_file_matches_keep_explicit_queries_and_offsets(self):
        self.write("api.py", "def basic():\n    return 0\n\ndef other():\n    return 3\n")
        self.write("guide.md", "\n\n".join(f"Step {i} uses `basic`." for i in range(14)))
        self.commit()
        self.write("api.py", "def basic():\n    return 0\n\ndef other():\n    return 4\n")
        data, summary = reports.context(self.root, ())
        self.assertIn("File matches only", summary)
        self.assertIn("guide.md:1, 3, 5", summary)
        rows = data["architecture"]["documents"]["maintenance"]["items"]
        self.assertEqual(rows[5:], self.view(offset=5)["maintenance"]["items"][:7])
        rows += self.view(offset=12)["maintenance"]["items"]
        self.assertEqual([r["line"] for r in rows], list(range(1, 28, 2)))
        self.assertTrue(all(r["file_match_only"] and r["target_line"] == 1 for r in rows))
        self.assertNotIn("file_match_only", str(self.view(query="basic")))
        self.assertNotIn("file_match_only", str(self.view("api.py")))

    def test_source_copy_extra_reads_are_bounded_and_never_displace_existing_evidence(self):
        pair = "if (task.group.name === 'alpha-batch') {\n  task.client.select('local-mode');\n"
        self.write("src/tool.js", pair + "}\n")
        for i in range(10):
            self.write(f"manual{i}.md", "```js\n" + pair + "}\n```\n")
        self.write("z.md", "Implementation in `src/tool.js`.\n")
        self.commit()
        self.write("src/tool.js", "run();\n")
        docs = self.view()
        self.assertIn("source_copy_budget", docs["discovery_limits"])
        rows = docs["maintenance"]["items"]
        self.assertIn("z.md", [r["file"] for r in rows])
        self.assertEqual(sum(r["action"] == "review_source_copy" for r in rows), 8)

    def test_source_copy_localizes_old_examples_without_exposing_payloads(self):
        left = "if (task.group.name === 'alpha-batch') {"
        right = "  task.client.select('example-only-value');"
        pair = left + "\n" + right + "\n"
        source = "// Usage\n" + pair + "}\n"
        manual = "# Examples\n\n```js\n" + pair + "}\n```\n"
        self.write("src/api.js", source)
        self.write("docs/usage.md", manual)
        self.write("docs/archive.md", manual.replace(right, "  task.close()"))
        for path in ("CHANGELOG.md", "tests/usage.md", "docs/secrets/usage.md"):
            self.write(path, manual)
        self.commit()
        self.write("src/api.js", source.replace("alpha-batch", "beta").replace("example-only-value", "current"))
        data, text = reports.context(self.root, ())
        self.assertIn("Git base line 2", text)
        self.assertNotIn("example-only-value", text)
        for docs in (data["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            row, = [r for r in docs["maintenance"]["items"] if r["action"] == "review_source_copy"]
            self.assertEqual((row["file"], row["line"], row["base_source_line"]), ("docs/usage.md", 4, 2))
            self.assertNotIn("example-only-value", str(row))
        self.write("docs/usage.md", manual.replace("alpha-batch", "beta"))
        self.assertNotIn("review_source_copy", str(self.view()))

    def test_source_copy_preserves_paging_and_ignores_moves_and_ambiguous_owners(self):
        sentence = "只有审核通过并且订单已经归档时，系统才允许导出记录。"
        self.write("entry.py", "# " + sentence + "\n")
        self.write("other.py", "pass\n")
        for i in range(10):
            self.write(f"guide{i}.md", sentence + "\n")
        self.commit()
        self.write("entry.py", "# Export revised.\n")
        docs = self.view()
        self.assertIn("source_copy_budget", docs["discovery_limits"])
        work = docs["maintenance"]
        self.assertEqual(work["total"], 8)
        self.assertEqual(work["items"][3:], self.view(offset=3)["maintenance"]["items"])
        self.assertNotIn("review_source_copy", str(self.view("other.py")))
        self.write("other.py", "# " + sentence + "\n")
        self.assertNotIn("review_source_copy", str(self.view()))
        self.write("entry.py", "# " + sentence + "\n")
        self.commit()
        for name in ("entry.py", "other.py"):
            self.write(name, "# Removed.\n")
        self.assertNotIn("review_source_copy", str(self.view()))

    def input_reviews(self):
        return [r for r in self.view().get("maintenance", {}).get("items", [])
                if r["action"] == "review_input_condition"]

    def test_input_condition_env_change_keeps_the_name_and_hides_values(self):
        self.write("docs/index.md", "# Guide\n")
        self.write("docs/secrets/settings.md", "Use `REPORT_MODE` if enabled.\n")
        self.write("docs/settings.md", "Use `REPORT_MODE` if enabled.\n")
        self.write("mkdocs.yml", "nav:\n  - index.md\n  - other.md\n  - config.md\n  - secrets/settings.md\n")
        self.write("docs/config.md", "启用时读取 `REPORT_MODE`。\n\n默认使用 `REPORT_MODE`。\n")
        self.write("docs/other.md", "Use `REPORT_MODE_EXTRA`.\n\n`REPORT_MODE` is uppercase.\n")
        self.write("app.py", 'def mode():\n    return os.getenv("REPORT_MODE")\n')
        self.commit()
        self.write("app.py", 'def mode():\n    value = os.getenv("REPORT_MODE")\n'
                   '    if enabled(value):\n        return value\n    return "local-setting"\n')
        row, = self.input_reviews()
        self.assertEqual((row["file"], row["line"], row["input_kind"], row["condition_change"]),
                         ("docs/config.md", 1, "environment", "added"))
        self.assertNotIn("local-setting", str(row))
        self.write("docs/config.md", "启用时读取 `REPORT_MODE`。\n\n默认使用 `REPORT_MODE`，可以覆盖。\n")
        self.assertTrue(self.input_reviews())
        self.write("docs/config.md", "仅当输入有效时读取 `REPORT_MODE`。\n")
        self.assertFalse(self.input_reviews())

    def test_input_condition_file_removal_and_ambiguous_overrides(self):
        self.write("docs/guide.md", "Read `.report-mode` when starting.\n\n"
                   "If `APP_SKIP_SAVED_MODE` is set, ignore it.\n\nUnless `APP_LOAD_SAVED_MODE` is set.\n")
        self.write("docs/write.md", "The tool does not write `.report-mode` when installing.\n")
        self.write("app.py", 'def mode():\n    mode = (root / ".report-mode").read_text()\n'
                   '    if is_allowed(mode):\n        return mode\n')
        self.write("tests/test_app.py", "def test_mode():\n    pass\n")
        self.commit()
        self.write("app.py", 'def mode():\n    return root.joinpath(".report-mode").read_text()\n')
        self.write("tests/test_app.py", "def test_mode():\n    assert report.saved_mode is None\n")
        row, = self.input_reviews()
        self.assertEqual((row["file"], row["line"], row["condition_change"]), ("docs/guide.md", 1, "removed"))
        self.assertNotIn("test_file", row)

    def test_input_condition_skips_rename_different_root_and_other_variable(self):
        self.write("README.md", "Read `.runtime-mode` when starting.\n")
        base = ('def mode():\n    result = (root / ".runtime-mode").read_text()\n'
                '    if valid(result):\n        return result\n')
        self.write("app.py", base)
        self.commit()
        for new in [base.replace("result", "value"), base.replace("root", "other").replace("valid", "trusted"),
                    base.replace("valid(result)", "valid(other)")]:
            self.write("app.py", new)
            self.assertFalse(self.input_reviews())

    def test_guard_range_preserves_open_endpoints_and_exclusions(self):
        page = "docs/limits.md"
        self.write(page, "# Quotas\n\n`quota` has a special range `(10, 40]`.\n")
        self.write("docs/other.md", "`duration` has a range `(10, 40]`.\n")
        self.write("worker.ts", "function check(quota) {\n}\n")
        self.commit()
        self.write("worker.ts", "function check(quota) {\n"
                   "  if (strict && quota > 10 && quota <= 40 && quota !== 14 && quota !== 20) {\n"
                   "    throw new QuotaError(quota);\n  }\n}\n")

        def hits():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_guard_range"]

        row, = hits()
        self.assertEqual((row["file"], row["line"], row["target_line"], row["evidence_line"]), (page, 3, 2, 3))
        self.assertEqual((row["interval"], row["excluded"], row["prerequisite"], row["exception"]),
                         ("(10, 40]", [14, 20], "strict", "QuotaError"))
        partial = "# Quotas\n\nIn strict mode `quota` in `(10, 40]` raises `QuotaError` except `14`"
        self.write(page, partial + ".\n")
        self.assertTrue(hits())
        self.write(page, partial.replace("except", "including") + " and `20`.\n")
        self.assertTrue(hits())
        self.write(page, partial + " and `20`.\n")
        self.assertFalse(hits())

    def test_guard_range_rejects_mixed_objects_disjunctions_and_wrong_effects(self):
        self.write("README.md", "Status codes use `3xx`.\n")
        self.write("app.js", "function run(statusCode) {\n}\n")
        self.commit()
        condition = "statusCode >= 300 && statusCode < 400 && statusCode !== 302"
        cases = [(condition.replace("&&", "||", 1), "statusCode"),
                 (condition.replace("< 400", "< 401"), "statusCode"),
                 (condition.replace("302", "404"), "statusCode"),
                 (condition.replace("statusCode <", "other <"), "statusCode"),
                 (condition, "other")]
        blocks = [f"  if ({expr}) {{\n    throw new Redirect({arg})\n  }}\n" for expr, arg in cases]
        self.write("app.js", "function run(statusCode) {\n" + "".join(blocks) + "}\n")
        self.assertFalse([r for r in self.view().get("maintenance", {}).get("items", [])
                          if r["action"] == "review_guard_range"])

    def test_export_contract_keeps_uncovered_conditions_after_adding_a_heading(self):
        peers = "export function load(): void;\nexport function save(): void;\n"
        body = "## load()\n\n## save()\n"
        self.write("index.d.ts", peers)
        self.write("guide.md", body)
        self.write("other/guide.md", body)
        self.write("CHANGELOG.md", body)
        self.write("intro.md", "## save()\n")
        self.commit()
        rule = "取消时仅保留已完成的条目。"
        result = "返回一个新对象。该对象的原型为空。"
        failure = "输入为空时抛出异常。"
        added = ("/**\n * " + rule + "\n * @returns " + result + "\n * @throws " + failure + "\n * @example\n"
                 " * Throws in this example only.\n */\nexport function collect(): object;\n")
        self.write("index.d.ts", peers + added)
        data, summary = reports.context(self.root, ())
        self.assertIn("nearby API: compare collect", summary)

        def hits(docs):
            return [(r["file"], r["line"], r["nearby_api"], r["compare_lines"])
                    for r in docs.get("maintenance", {}).get("items", []) if r.get("match") == "export_contract"]

        self.assertEqual(hits(data["architecture"]["documents"]), [("guide.md", 3, True, [4, 5, 6])])
        section = body + "\n## collect()\n\n" + rule + "\n\n" + failure + "\n\n"
        self.write("guide.md", section + "返回一个新对象。\n\n```text\n" + result + "\n```")
        self.assertEqual(hits(self.view()), [("guide.md", 5, False, [5])])
        self.write("guide.md", section + result)
        self.assertFalse(hits(self.view()))

    def test_export_contract_skips_changed_signatures_overloads_and_hidden_declarations(self):
        peers = "export function load(): void;\nexport function save(): void;\n"
        method = "export function collect(): object;\n"
        new = "/**\n * @returns A new container with stable order.\n */\n" + method
        self.write("index.d.ts", peers + method)
        self.write("guide.md", "## load()\n\n## save()\n")
        self.commit()
        for code in (new.replace("():", "(n: number):"), method + new, method + new.replace(
                "collect", "hidden").replace("@returns", "@internal\n * @returns")):
            self.write("index.d.ts", peers + code)
            self.assertNotIn("export_contract", str(self.view()))
        self.write("index.d.ts", peers + method + "".join(new.replace("collect", f"item{i}") for i in range(33)))
        self.assertIn("export_budget", self.view()["discovery_limits"])

    def test_property_prose_tracks_partial_lists_and_ignores_examples(self):
        lead = "调用者可以在批量提交任务时指定失败后的处理策略。"
        source = "/**\n * " + lead + "\n */\nexport function submit(): void;\n"
        body = "## submit()\n\n" + lead + "\n"
        self.write("api.d.ts", source)
        self.write("guide.md", body)
        self.commit()
        first, second = "取消排队中的任务。", "等待运行中的任务。"
        block = "\n *\n * 可选策略：\n * - " + first + "\n * - " + second
        self.write("api.d.ts", source.replace(lead, lead + block + "\n * @example\n * 忽略示例中的句子。"))
        data, summary = reports.context(self.root, ())
        self.assertIn("source lines 5, 6", summary)
        self.assertNotIn(second, summary)
        partial = body + "\n- " + first + "\n"
        self.write("guide.md", partial + "- `other` - 参数说明。" + second)
        rows = [r for r in self.view()["maintenance"]["items"] if r.get("match") == "property_prose"]
        self.assertEqual([r["compare_lines"] for r in rows], [[6]])
        self.write("guide.md", partial + "- " + second)
        self.assertNotIn("property_prose", str(self.view()))
        self.write("api.d.ts", source.replace(lead, lead + block * 5))
        self.assertIn("property_prose_budget", self.view()["discovery_limits"])

    def test_release_fragments_show_local_guidance_conditions_and_changed_test_definitions(self):
        if sys.version_info < (3, 11):
            self.skipTest("requires standard TOML support")
        manifest = ('[tool.towncrier]\npackage="demo"\ndirectory="news.d"\nfilename="log.rst"\n'
                    'type=[{directory="fix"}, {directory="change"}]\n')
        self.write("pyproject.toml", manifest)
        self.write("README.md", "# Project\n")
        self.write("CONTRIBUTING.md", "Old entries live in old-news.d/ and archive/news.d/.\n")
        self.write("docs/contributing.rst", "Notes\n=====\n\nUse news.d/123.fix.md for patches.\n")
        self.write("src/demo/run.py", "pass\n")
        self.write("src/other/pkg.py", "pass\n")
        self.write("tests/test_run.py", "def test_old(): pass\n")
        self.commit()
        self.write("tests/test_run.py", 'def test_old(): pass\ns="""\ndef test_fake(): pass\n"""\n'
                   'def test_temporary_marker(): pass\n')
        self.write("src/other/pkg.py", "# If other, ignore\npass\n")
        self.assertNotIn("release_fragments", self.view())
        self.write("src/demo/run.py", "# 如果输入为空，取消操作。\npass\n")
        data, text = reports.context(self.root, ())
        compact, summary = reports.for_mcp(reports.context, data, text, compact=True)
        self.assertIn("docs/contributing.rst:4", summary)
        self.assertIn("tests/test_run.py:5", summary)
        self.assertNotIn("test_temporary_marker", summary)
        expected = {"directory": "news.d", "package": "demo", "config": "pyproject.toml", "types": ["fix", "change"],
                    "guide": {"file": "docs/contributing.rst", "line": 4},
                    "tests": [{"file": "tests/test_run.py", "line": 5}],
                    "conditions": [{"file": "src/demo/run.py", "line": 1}]}
        for docs in (compact["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            self.assertEqual(docs["release_fragments"], expected)
            self.assertNotIn("maintenance", docs)
        self.assertNotIn("release_fragments", self.view(query="demo"))
        self.assertNotIn("release_fragments", self.view("src/demo/run.py"))
        self.assertNotIn("release_fragments", self.view(offset=12))
        self.write("news.d/123.fix.md", "Changed.\n")
        self.write("news.d/+new.change.rst", "Changed.\n")
        self.write("news.d/+private-secrets.fix.rst", "Private.\n")
        result = self.view()
        self.assertIn("fragment_path_unverified", result["discovery_limits"])
        self.assertEqual(result["release_fragments"]["changed_paths"], ["news.d/+new.change.rst", "news.d/123.fix.md"])

    def test_release_fragments_locate_added_parameter_cases_without_publishing_values(self):
        if sys.version_info < (3, 11):
            self.skipTest("requires standard TOML support")
        self.write("README.md", "# Package\n")
        self.write("src/demo/run.py", "pass\n")
        self.write("pyproject.toml", '[tool.towncrier]\npackage="demo"\ndirectory="news"\n')
        cases = '@pytest.mark.parametrize("item", [\n    "old",\n])\ndef test_modes(item):\n    pass\n'
        self.write("tests/test_modes.py", cases)
        self.commit()
        self.write("src/demo/run.py", "value = 1\n")
        self.write("tests/test_modes.py", cases.replace("])", '    "hidden_case",\n])'))
        result, summary = reports.context(self.root, ())
        fragments = result["architecture"]["documents"]["release_fragments"]
        self.assertEqual(fragments["tests"], [{"file": "tests/test_modes.py", "line": 3}])
        self.assertNotIn("hidden_case", summary + str(fragments))
        self.write("tests/test_modes.py", cases.replace("pass", "assert item"))
        self.assertNotIn("tests", self.view()["release_fragments"])
        self.write("tests/test_modes.py", cases.replace("old", "new") + "#" * 65536)
        self.assertIn("fragment_tests_unverified", self.view()["discovery_limits"])

    def test_release_fragments_reject_unsafe_directories_and_limit_test_review(self):
        if sys.version_info < (3, 11):
            self.skipTest("requires standard TOML support")
        self.write("README.md", "# Package\n")
        self.write("src/demo/run.py", "pass\n")
        self.commit()
        self.write("src/demo/run.py", "value = 1\n")
        config = '[tool.towncrier]\npackage="demo"\ndirectory="news"\n'
        for path in ("../news", "secrets", "/tmp/news", ".hidden/docs"):
            self.write("pyproject.toml", config.replace("news", path))
            self.assertNotIn("release_fragments", self.view())
        self.write("pyproject.toml", config + 'type=[{directory="fix"}, {directory="fix"}]\n')
        self.assertIn("fragment_config_unverified", self.view()["discovery_limits"])
        self.write("pyproject.toml", config)
        for i in range(5):
            self.write(f"tests/test_case{i}.py", "def test_case(): pass\n")
        docs = self.view()
        self.assertIn("fragment_budget", docs["discovery_limits"])
        self.assertNotIn("tests", docs["release_fragments"])

    def test_release_notes_require_matching_version_history_and_package(self):
        src, page = "packages/a/__init__.py", "packages/a/docs/release-notes.md"
        body = "# Releases\n\n## Latest Changes\n\n### Fixes\n\n- Keep\n\n## 1.2.0 (May)\n"
        self.write(src, "__version__ = '1.2.0'\n")
        self.write("packages/b/__init__.py", "__version__ = '1.2.0'\n")
        self.write(page, body)
        self.write("packages/b/changes.md", body)
        self.write("private/history.md", body)
        self.commit()
        self.write(src, "__version__ = '1.2.0'\n# housekeeping\n")
        self.assertNotIn("release_notes", self.view())
        self.write(src, "__version__ = '1.3.0'\n")
        data, text = reports.context(self.root, ())
        compact, summary = reports.for_mcp(reports.context, data, text, compact=True)
        self.assertIn("Keep '## Latest Changes'", summary)
        self.assertEqual(compact["architecture"]["documents"]["release_notes"], [
            dict(file=page, line=3, end=8, rollover=dict(source=src, previous="1.2.0", version="1.3.0", restore=False))])
        for invalid in (body.replace("1.2.0", "1.1.0"), body + "\n## 1.3.0\n",
                        body.replace("### Fixes", "## 1.3.0"), body + "\n## Latest Changes\n"):
            self.write(page, invalid)
            self.assertNotIn("release_notes", self.view())
        self.write(page, body.replace("Latest Changes", "1.3.0"))
        self.assertIn("Restore '## Latest Changes'", reports.context(self.root, ())[1])
        self.write("packages/b/__init__.py", "__version__ = '1.4.0'\n")
        self.assertNotIn("release_notes", self.view())

    def test_release_notes_point_to_the_pending_section_without_requiring_edits(self):
        path = "CHANGELOG.md"
        body = "# Changelog\n\n## [Unreleased]\n\n### Fixed\n\n- Prior change\n\n## 1.0\n\n- Old entry\n"
        self.write(path, body)
        self.write("app.py", "pass\n")
        self.commit()
        self.write("app.py", "pass\n# internal cleanup\n")
        data, text = reports.context(self.root, ())
        compact, summary = reports.for_mcp(reports.context, data, text, compact=True)
        self.assertIn("Optional release notes", summary)
        self.assertIn("CHANGELOG.md:3-8", summary)
        for docs in (compact["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            self.assertEqual(docs["release_notes"], [{"file": path, "line": 3, "end": 8}])
            self.assertNotIn("maintenance", docs)
        self.assertNotIn("release_notes", self.view("app.py"))
        self.assertNotIn("release_notes", self.view(query="app"))
        self.assertNotIn("release_notes", self.view(offset=12))
        self.write(path, body.replace("Old entry", "Updated old entry"))
        self.assertEqual(self.view()["release_notes"], [{"file": path, "line": 3, "end": 8, "file_changed": True}])
        self.write(path, body.replace("Prior change", "Prior change\n- New entry"))
        self.assertEqual(self.view()["release_notes"][0]["revision_line"], 8)
        self.write("app.py", "pass\n")
        self.assertNotIn("release_notes", self.view())

    def test_release_notes_select_the_package_and_reject_ambiguous_or_closed_sections(self):
        path = "packages/one/src/main.ts"
        self.write(path, "export const start = 1;\n")
        self.write("CHANGELOG.md", "# Unreleased\n")
        self.write("packages/two/CHANGELOG.md", "# Unreleased\n")
        self.write("packages/one/docs/更新日志.md", "# 更新日志\n\n## 待发布\n\n## 1.0\n")
        self.commit()
        self.write(path, "export const start = 2;\n")
        self.assertEqual(self.view()["release_notes"], [{"file": "packages/one/docs/更新日志.md", "line": 3, "end": 4}])
        self.write("packages/one/HISTORY.md", "# Unreleased\n")
        self.assertNotIn("release_notes", self.view())
        self.write("packages/one/HISTORY.md", "# Unreleased\n\n# Unreleased\n\n# Unreleased\n")
        self.write("packages/one/docs/更新日志.md", "# 旧版\n\n## 1.0\n\n### 未发布\n")
        self.write("CHANGELOG.md", "# Examples\n\n## Unreleased\n")
        self.assertNotIn("release_notes", self.view())

    def test_release_notes_distinguish_a_command_named_test_from_test_material(self):
        self.write("src/app/__init__.py", "from app.test import run\n")
        self.write("src/app/test/__init__.py", "def run(): pass\n")
        self.write("tests/test_run.py", "pass\n")
        self.write("docs/history/app.md", "# App history\n\n## Unreleased\n")
        self.write("docs/history/appkit.md", "# Appkit history\n\n## Unreleased\n")
        self.commit()
        self.write("tests/test_run.py", "pass\n# new test\n")
        self.assertNotIn("release_notes", self.view())
        self.write("src/app/test/__init__.py", "def run(): return 1\n")
        self.assertEqual([n["file"] for n in self.view()["release_notes"]], ["docs/history/app.md"])

    def test_release_notes_are_bounded_and_skip_private_or_unrelated_files(self):
        for k in range(6):
            self.write(f"src/unit{k}/run.py", "pass\n")
            self.write(f"docs/history/unit{k}.md", "# History\n\n## [Unreleased](https://example.org/changes)\n")
        self.write("settings/CHANGELOG.md", "## Unreleased\n")
        self.write("settings/secret.py", "pass\n")
        self.write("docs/tutorial.md", "## Unreleased\n")
        self.commit()
        self.write("settings/secret.py", "pass\n# note\n")
        self.assertNotIn("release_notes", self.view())
        for k in range(6):
            self.write(f"src/unit{k}/run.py", "pass\n# note\n")
        docs = self.view()
        self.assertEqual([n["file"] for n in docs["release_notes"]], [f"docs/history/unit{k}.md" for k in range(4)])
        self.assertIn("release_notes_budget", docs["discovery_limits"])

    def test_policy_scope_requires_a_shared_error_option_and_filter_parameter(self):
        policy = "Use `mode`. With `mode=strict` expect `ImportError`."
        selector = "Choose `importerFilter`.\n\n- Limit the selection by `region`."
        warning = "Warning: `importerFilter` affects `region` and can raise `ImportError`."
        page = "# Importer\n\n" + policy + "\n\n" + selector + "\n\n" + warning
        self.write("importer.py", "pass\n")
        self.write("guide.md", page)
        self.write("reversed.md", "# Importer 导入\n\n警告：`region`、`importerFilter` 会影响 `ImportError`。"
                   "\n\n选择 `importerFilter`。\n\n- 根据 `region` 筛选。\n\n`mode` 取 `mode=strict` 时会引发 `ImportError`。")
        self.write("other.md", page.replace("# Importer", "# Exporter"))
        self.write("unrelated.md", page.replace("raise `ImportError`", "raise `ValueError`"))
        self.write("unbound.md", page.replace("by `region`", "by `zone`"))
        self.write("split.md", page.replace("Warning:", "## Other\n\nWarning:"))
        self.write("example.md", "# Importer\n\n```md\n" + page + "\n```\n")
        for path in ("CHANGELOG.md", "tests/guide.md", "secrets.md"):
            self.write(path, page)
        self.commit()
        self.write("importer.py", "pass\n# refactor\n")
        data, summary = reports.context(self.root, ())
        self.assertIn("outside region", summary)
        self.assertIn("release evidence", summary)
        _, compact = reports.for_mcp(reports.context, data, summary, compact=True)
        self.assertIn("empty vs absent", compact)
        for docs in (data["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            rows = [r for r in docs["maintenance"]["items"] if r["action"] == "review_policy_scope"]
            self.assertCountEqual([(r["file"], r["line"], r["option_line"], r["warning_line"]) for r in rows],
                                  [("guide.md", 3, 5, 9), ("reversed.md", 9, 5, 3)])
            self.assertTrue(all(r["status"] == "candidate" and "target" not in r for r in rows))
        self.assertNotIn("review_policy_scope", str(self.view("importer.py")))
        self.assertNotIn("review_policy_scope", str(self.view(query="Importer")))
        self.write("importer.py", "pass\n")
        self.write("tests/importer.py", "pass\n")
        self.write("secrets/importer.py", "pass\n")
        self.assertNotIn("review_policy_scope", str(self.view()))

    def test_policy_scope_limits_and_ambiguous_settings(self):
        body = ("# Upload\n\n`limit` set to `limit=zero` causes `SizeError`.\n\nChoose `upload_filter`.\n\n"
                "- Match `extension`.\n\nWarning: `extension` and `upload_filter` can trigger `SizeError`.")
        self.write("upload.py", "pass\n")
        self.write("guide.md", body + "\n\nAlso choose `upload_filter`.")
        self.commit()
        self.write("upload.py", "pass\n# refactor\n")
        self.assertNotIn("review_policy_scope", str(self.view()))
        self.write("guide.md", body + "\n\n" + ("Another entry.\n\n" * 520))
        docs = self.view()
        self.assertIn("behavior_budget", docs["discovery_limits"])
        self.assertNotIn("review_policy_scope", str(docs))

    def test_include_maps_mixed_offsets_and_skips_already_edited_manual(self):
        page = "{* ./samples/run.py ln[1:2,4:5,8] hl[1,5,8] *}\n"
        self.write("guide.md", page)
        path = "samples/run.py"
        self.write(path, "".join(f"a{n} = {n}\n" for n in range(1, 9)))
        self.commit()
        self.write(path, "".join(f"a{n} = {n}\n" for n in (1, 2, 3, 9, 4, 5, 8)))
        for docs in (self.view(), self.view(path), self.check(scope="changed")["architecture"]["documents"]):
            row, = [r for r in docs["maintenance"]["items"] if r.get("match") == "include"]
            self.assertEqual(row["selection_change"], "shifted")
            self.assertEqual(row["mapped_selection"], {"selected_lines": "1:2,5:6,7", "highlight": "1,6,7"})
            self.assertEqual(row["example_lines"], 7)
        _, text = reports.context(self.root, ())
        self.assertIn("verify shifted ln[1:2,5:6,7] hl[1,6,7]", text)
        self.write("guide.md", page.replace("4:5,8", "5:6,7").replace("1,5,8", "1,6,7"))
        for docs in (self.view(), self.view(path)):
            self.assertNotIn("mapped_selection", str(docs))

    def test_include_insertion_edges_and_deletion_only(self):
        self.write("guide.md", "\n\n".join("{* samples/run.py ln[" + s + "] *}"
                                           for s in ("1:2", "2:3", "3:5", "0")) + "\n")
        path = "samples/run.py"
        self.write(path, "a\nb\nc\nd\ne\n")
        self.commit()

        def rows():
            return {r["selected_lines"]: r for r in self.view()["maintenance"]["items"]
                    if r.get("match") == "include"}

        self.write(path, "a\nb\nx\nc\nd\ne\n")
        by_span = rows()
        self.assertEqual(by_span["1:2"]["selection_change"], "outside")
        self.assertNotIn("touches_edit", by_span["1:2"])
        self.assertEqual(by_span["2:3"]["selection_change"], "overlap")
        self.assertNotIn("mapped_selection", by_span["2:3"])
        self.assertEqual(by_span["3:5"]["mapped_selection"], {"selected_lines": "4:6"})
        self.assertNotIn("selection_change", by_span["0"])
        self.write(path, "a\nc\nd\ne\n")
        by_span = rows()
        self.assertEqual(by_span["3:5"]["mapped_selection"], {"selected_lines": "2:4"})
        self.assertEqual(by_span["1:2"]["selection_change"], "overlap")

    def test_include_large_source_diff_retains_file_evidence(self):
        path = "samples/run.py"
        self.write("guide.md", "{* samples/run.py ln[1:2] *}\n")
        self.write(path, "".join(f"v{i} = 1\n" for i in range(270)))
        self.commit()
        self.write(path, "".join(f"v{i} = {i % 2}\n" for i in range(270)))
        docs = self.view()
        self.assertIn("highlight_budget", docs["discovery_limits"])
        row, = [r for r in docs["maintenance"]["items"] if r.get("match") == "include"]
        self.assertTrue(row["touches_edit"])
        self.assertNotIn("selection_change", row)

    def test_include_root_prefix_and_line_selection(self):
        sample = "{* ./examples/run.py ln[1,3:4] hl[3] *}\n"
        self.write("docs/a.md", sample + "\n{* ./../escape.py ln[2] *}\n\n{* ./examples/run.py ln[0:1] *}\n")
        self.write("examples/run.py", "a=1\nb=2\nc=3\nd=4\n")
        self.commit()
        self.write("examples/run.py", "a=1\nb=2\nc=3\n")
        docs = self.view()
        row, = [r for r in docs["maintenance"]["items"] if r.get("match") == "include"]
        self.assertEqual((row["selected_lines"], row["highlight"], row["example_lines"]), ("1,3:4", "3", 3))
        self.write("docs/a.md", sample.replace(" ln[1,3:4]", ""))
        lost, = [r for r in self.view()["maintenance"]["items"] if r["action"] == "review_removed_references"]
        self.assertEqual(lost["removed"], {"selected_lines": 1})
        self.write("docs/a.md", "{* ./examples/run.py ln[0] *}\n")
        row, = [r for r in self.view()["maintenance"]["items"] if r.get("match") == "include"]
        self.assertEqual(row["selected_lines"], "0")
        self.assertNotIn("example_lines", row)

    def test_include_uses_root_and_checks_changed_parameter_highlights(self):
        path = "src/demo01.py"
        page = "docs/intro.md"
        body = "# Guide\n\n{* src/demo01.py hl[2] *}\n"
        self.write(path, "@command()\ndef run(x: int): pass\n")
        self.write("docs/" + path, "pass\n")
        self.write(page, body)
        self.commit()
        self.write(path, "@command()\ndef run(\n    x: int,\n): pass\n")
        data, summary = reports.context(self.root, ())
        self.assertIn("compare parameter lines 3", summary)
        for report in (data, self.check(scope="changed")):
            hit = report["architecture"]["documents"]["maintenance"]["items"][0]
            self.assertEqual((hit["target"], hit["file"], hit["line"], hit["parameter_lines"]), (path, page, 3, [3]))
        self.assertTrue(any(d.src == page and d.dst == path and d.kind == "doc_embed" for d in self.graph()[0].deps))
        self.write(page, body.replace("[2]", "[1]"))
        self.assertEqual(self.view()["maintenance"]["items"][0]["parameter_lines"], [3])
        self.write(page, body.replace("[2]", "[3]"))
        self.assertNotIn("parameter_lines", str(self.view()))
        for selector in ("1,3:5", "3:2"):
            self.write(page, body.replace("[2]", "[" + selector + "]"))
            self.assertEqual(self.view()["maintenance"]["items"][0]["example_lines"], 4)
        self.write(page, body.replace("[2]", "[1,3:4]"))
        self.assertNotIn("example_lines", str(self.view()))

    def test_include_skips_literal_private_and_ambiguous_examples(self):
        snippet = "{* examples/step01.py hl[1] *}\n"
        self.write("docs/start.md", "```md\n" + snippet + "```\n\n{* ../escape.py *}\n\n"
                   "{* config/local.py hl[2] *}\n\n{* .env *}\n\n{* examples/step01.py hl[bad] *}\n")
        self.write("config/local.py", "x = 1\n")
        for n in (1, 2):
            self.write(f"examples/step0{n}.py", "pass\n")
        self.write("guide.md", snippet + "\n" + snippet.replace("01", "02"))
        self.commit()
        self.write("examples/step03.py", "pass\n")
        rows = self.view()["maintenance"]["items"]
        hit, = [r for r in rows if r["action"] == "review_example_series"]
        self.assertEqual((hit["file"], hit["target"]), ("guide.md", "examples/step03.py"))
        graph = self.graph()[0]
        self.assertFalse(any(d.src == "docs/start.md" and d.kind == "doc_embed" for d in graph.deps))
        self.assertFalse(any(d.dst == "examples/step03.py" and d.kind == "doc_embed" for d in graph.deps))
        self.write("other.md", snippet)
        self.assertIn("review_example_series", str(self.view()))
        self.write("other.md", snippet + "\n" + snippet.replace("01", "02"))
        self.assertNotIn("review_example_series", str(self.view()))
        self.write("guide.md", snippet + "\n" + snippet.replace("01", "03"))
        self.assertNotIn("review_example_series", str(self.view()))

    def test_include_highlight_removal_is_distinct_from_retargeting_lines(self):
        self.write("src/job.py", "x = 0\ny = 1\n")
        self.write("docs/guide.md", "{* src/job.py hl[1] *}\n")
        self.commit()
        self.write("docs/guide.md", "{* src/job.py hl[2] *}\n")
        self.assertNotIn("review_removed_references", str(self.view()))
        self.write("docs/guide.md", "{* src/job.py *}\n")
        self.assertEqual(self.view()["maintenance"]["items"][0]["removed"], {"highlight": 1})
        self.assertIn("lost its highlight selection", reports.context(self.root, ())[1])

    def test_include_prioritizes_distinct_pages_and_bounds_source_reads(self):
        for n in range(34):
            self.write(f"samples/s{n}.py", "pass\n")
        self.write("a.md", "\n\n".join("{* samples/s%d.py hl[1] *}" % n for n in range(33)))
        self.write("b.md", "{* samples/s33.py hl[1] *}\n")
        self.commit()
        for n in range(34):
            self.write(f"samples/s{n}.py", "print(1)\n")
        docs = self.view()
        self.assertIn("highlight_budget", docs["discovery_limits"])
        rows = docs["maintenance"]["items"]
        self.assertEqual({r["file"] for r in rows[:2]}, {"a.md", "b.md"})
        for offset in (12, 24):
            rows.extend(self.view(offset=offset)["maintenance"]["items"])
        self.assertEqual(len({r["target"] for r in rows if r.get("match") == "include"}), 34)

    def test_mode_output_joins_a_definition_and_its_reverse_link(self):
        code = "export const drivers = {\n  fileSink: data => Archive.open(data),\n};\n"
        rule = ("## Record mode\n\nReaders may return a number or a `Buffer`. With `recordMode` set to `true`, "
                "other types are accepted.\n\n## Numeric reader\n\nSee [`recordMode`](#record-mode).\n")
        guide = "# File sinks\n\nPass `ArchiveSink` to store records.\n"
        self.write("src/io.js", code)
        self.write("docs/reader.md", rule)
        self.write("docs/storage.md", guide)
        self.write("docs/history.md", "# History\n\n" + guide.replace("# File", "## File"))
        self.commit()
        self.write("src/io.js", code.replace("open(data)", "open(data, {recordMode: true})"))
        data, summary = reports.context(self.root, ())
        self.assertIn("check whether number output", summary)
        for report in (data, self.check(scope="changed")):
            rows = report["architecture"]["documents"]["maintenance"]["items"]
            hit, = [row for row in rows if row.get("match") == "mode_output"]
            self.assertEqual((hit["file"], hit["line"], hit["definition_line"], hit["related_line"]),
                             ("docs/storage.md", 3, 3, 7))
        partial = guide + "\n`ArchiveSink` handles [records](reader.md#numeric-reader).\n"
        self.write("docs/storage.md", partial)
        self.assertIn("mode_output", str(self.view()))
        self.write("docs/storage.md", partial.replace("handles", "handles numbers and"))
        self.assertNotIn("mode_output", str(self.view()))
        self.write("docs/storage.md", guide)
        for other in (rule.replace("#record-mode", "#other"), rule.replace("may return", "cannot return"),
                      rule.replace("return a number or", "`return a number or`"), rule.replace("`true`", "`false`")):
            self.write("docs/reader.md", other)
            self.assertNotIn("mode_output", str(self.view()))
        self.write("docs/reader.md", rule)
        self.write("docs/other.md", guide)
        self.assertNotIn("mode_output", str(self.view()))

    def test_mode_output_ignores_reformatting_an_already_enabled_mode(self):
        code = "export const io = {\n  imageSink: x => Pixel.open(x, {rawMode: true}),\n};\n"
        self.write("src/io.js", code)
        self.write("docs/guide.md", "# Image sinks\n\nUse `PixelSink`.\n\n# Raw mode\n\n"
                   "Readers return bytes or an array if `rawMode` is `true`.\n\n"
                   "# Renderers\n\nSee [`rawMode`](#raw-mode).\n")
        self.commit()
        self.write("src/io.js", code.replace("rawMode: true", "rawMode:true"))
        self.assertNotIn("mode_output", str(self.view()))
        self.write("src/io.js", code.replace("true", "false"))
        self.commit()
        self.write("src/io.js", code)
        self.assertIn("mode_output", str(self.view()))

    def test_git_revision_checks_only_short_pins_inside_closed_examples(self):
        old = "def resolve():\n    pass\n"
        new = 'def resolve():\n    raise ValueError("Ambiguous short commit, provide full hash")\n'
        url = "git+https://example.org/thing.git@a1234ef"
        pin = 'lib = { git = "https://example.org/repo", rev = "abcdef12" }'
        body = ("```toml\n" + pin + "\n" + pin.replace("rev", "tag") + "\n# " + pin + "\n```\n\n"
                "~~~requirements\n" + url + "\n" + url + "0" * 33 + "\n" + url + "-dev\n~~~\n")
        self.write("resolve.py", old)
        self.write("docs/setup.md", body)
        self.write("docs/notes.md", url + "\n\n```text\n" + pin + "\n```\n\n```toml\n" + pin)
        self.write("docs/old.md", "# History\n\n" + body)
        self.write("tests/example.md", body)
        self.commit()
        self.write("resolve.py", new.replace("raise ValueError", "print"))
        self.assertNotIn("review_git_revision", str(self.view()))
        self.write("resolve.py", new.replace("raise ValueError", "raise ValueError('other')\n    print"))
        self.assertNotIn("review_git_revision", str(self.view()))
        self.write("resolve.py", new)
        report, summary = reports.context(self.root, ())
        self.assertIn("check abbreviated Git revision", summary)
        self.assertNotIn("abcdef12", summary)
        for data in (report, self.check(scope="changed")):
            items = data["architecture"]["documents"]["maintenance"]["items"]
            self.assertEqual([(r["file"], r["line"]) for r in items if r["action"] == "review_git_revision"],
                             [("docs/setup.md", 2), ("docs/setup.md", 8)])
        self.write("docs/setup.md", "```requirements\n" + (url + "\n") * 66 + "```\n")
        self.assertIn("behavior_budget", self.view()["discovery_limits"])

    def test_property_state_requires_neighboring_entries_and_shared_destination(self):
        old = "When full, `job.isFull` becomes `true`."
        new = old[:-1] + " and the queue is paused by `pauseMode`."
        source = "export interface Config {\n/**\n * " + old + "\n */\nreadonly capacity: number;\n}\n"
        api = "## config.capacity\n\n" + old + "\n\n## job.isFull\n\n## job.isPaused\n\n## other\n"
        first = "- [`job.isFull`](api.md#jobisfull) on [`capacity`](api.md#configcapacity).\n"
        second = "- [`job.isPaused`](api.md#jobispaused) excludes [`capacity`](api.md#configcapacity).\n"
        self.write("options.d.ts", source)
        self.write("api.md", api)
        self.write("errors.md", first + second)
        self.write("weak.md", first + second.replace("#configcapacity", "#other"))
        self.write("examples.md", "## Examples\n\n" + first + second)
        self.write("history.md", "```text\n" + first + second + "```\n")
        self.commit()
        self.write("options.d.ts", source.replace(old, new))
        docs, summary = reports.context(self.root, ())
        rows = docs["architecture"]["documents"]["maintenance"]["items"]
        self.assertIn("verify when capacity triggers job.isPaused", summary)
        self.assertEqual([(r["file"], r["line"]) for r in rows if r["action"] == "review_property_state"],
                         [("errors.md", 2)])
        self.assertTrue(any(r.get("match") == "property_prose" for r in rows))
        self.write("api.md", api.replace(old, new))
        self.assertIn("review_property_state", str(self.view()))
        self.write("errors.md", first + second.replace("excludes", "depends on `pauseMode` and"))
        self.assertNotIn("review_property_state", str(self.view()))

    def test_field_context_rechecks_assumptions_after_partial_repairs(self):
        old = "The reader accepts every record in the selected input stream."
        new = "The decoder applies this setting only when `Codec.decode` fails."
        source = "export interface Reader {\n" + "".join(
            f"/**\n * {old}\n */\n{key}?: number;\n" for key in ("width", "height")) + "}\n"
        manual = "".join(f"## `{key}` (Number)\n\n{old}\n\n" for key in ("width", "height"))
        manual += "## `decoders` (Object)\n\nReader extensions.\n\n## `format` (String)\n\nInput format.\n"
        assumption = "All Codec records must use the `decoders` and `format` settings."
        self.write("reader.d.ts", source)
        self.write("docs/api.md", manual)
        self.write("guide.md", assumption)
        self.write("packages/other/docs/api.md", assumption)
        self.write("docs/sample.md", "```md\n" + assumption + "\n```\n")
        self.write("docs/other.md", assumption.replace("Codec", "[input](https://Codec.example)"))
        self.write("docs/settings.md", assumption)
        self.write("docs/plain.md", "See Codec with `decoders` and `format`.")
        self.commit()

        def rows():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_field_context"]

        self.write("reader.d.ts", source.replace(old, new, 1))
        self.assertEqual(rows(), [])
        self.write("reader.d.ts", source.replace(old, new).replace("Codec.decode", "Codec.parse", 1))
        self.assertEqual(rows(), [])
        self.write("reader.d.ts", source.replace(old, new))
        row, = rows()
        self.assertEqual((row["file"], row["target_line"], row["related_line"]), ("guide.md", 3, 7))
        self.assertEqual((row["definition"], row["definition_line"], row["status"]), ("docs/api.md", 1, "candidate"))
        self.assertNotIn("Codec", str(row))
        self.write("docs/api.md", manual.replace(old, new))
        self.write("guide.md", assumption + " See `width` and `height`.")
        self.assertEqual(len(rows()), 1)
        self.write("guide.md", assumption + " See `width` and `height` when `Codec.decode` fails.")
        self.assertEqual(rows(), [])
        self.write("guide.md", assumption.replace("`format`", "format"))
        self.assertEqual(rows(), [])
        self.write("guide.md", assumption)
        self.write("docs/api.md", manual + "\n## `width` (Number)\n\nOther meaning.\n")
        self.assertEqual(rows(), [])
        self.write("docs/api.md", manual.replace("## `decoders`", "# Unrelated\n\n## `decoders`"))
        self.assertEqual(rows(), [])
        self.write("docs/api.md", manual)
        self.write("guide.md", (assumption + "\n\n") * 33)
        docs = self.view()
        self.assertIn("field_context_budget", docs["discovery_limits"])
        self.assertNotIn("review_field_context", str(docs["maintenance"]))
        self.assertIn("property_prose", str(docs["maintenance"]))

    def test_property_prose_binds_untagged_insertions_to_the_declared_field(self):
        intro = "Each job starts with a copy of the current settings."
        note = "The first job starts without loading earlier checkpoints."
        src = "export interface Job {\n    /**\n    " + intro + "\n    */\n    start?: boolean;\n}\n"
        doc = "## start\n\n" + intro + "\n"
        self.write("options.ts", src)
        self.write("guide.md", doc + "\n## stop\n\n" + intro + "\n")
        self.commit()

        def rows():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r.get("match") == "property_prose"]

        self.write("options.ts", src.replace(intro, intro + "\n\n    " + note))
        row, = rows()
        self.assertEqual((row["line"], row["edited_name"], row["compare_lines"]), (3, "start", [5]))
        self.write("guide.md", doc + "\n" + note)
        self.assertEqual(rows(), [])
        self.write("guide.md", doc)
        for marker in ("@internal", "@private", "@example", "```"):
            self.write("options.ts", src.replace("/**", "/** " + marker).replace(intro, intro + "\n    " + note))
            self.assertEqual(rows(), [])

    def test_property_prose_typed_heading_needs_old_phrase_default_and_unique_scope(self):
        old = "The original cap applies when reading multiple records in one batch. Default: `8`."
        new = "Only failed requests count toward this cap. Default: `8`.\n * Successful reads are exempt."
        src = "export interface Limits {\n/**\n * " + old + "\n */\nrecords?: number;\n}\n"
        doc = "## `records` (Number)\n\nDefault: `8`\n\nSet a limit when reading multiple records in one batch.\n"
        self.write("index.d.ts", src)
        self.write("guide.md", doc)
        self.commit()
        self.write("index.d.ts", src.replace(old, new))

        def rows():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r.get("match") == "property_prose"]

        row, = rows()
        self.assertEqual((row["line"], row["compare_lines"]), (5, [3, 4]))
        for text in (doc.replace("`8`", "`9`"), doc.replace("Number", "String"),
                     doc.replace("reading multiple records", "joining some tables"), doc + "\n" + doc):
            self.write("guide.md", text)
            self.assertEqual(rows(), [])
        self.write("guide.md", doc)
        self.write("index.d.ts", src.replace(old, new.replace("`8`", "`9`")))
        self.assertEqual(rows(), [])

    def test_property_prose_needs_a_shared_sentence_and_matching_field(self):
        old = "A failed upload counts as a completed operation for quota purposes."
        new = "A failed upload is excluded when calculating the available quota."
        source = "export interface Options {\n/**\n * " + old + "\n */\nreadonly quota: number;\n}\n"
        body = "## quota\n\n" + old + "\n"
        self.write("api.d.ts", source)
        self.write("guide.md", body + "\n## history\n\n" + old)
        self.write("item.md", "- `quota` - Details. " + old)
        self.write("other.md", "## count\n\n" + old + "\n\n- `count` - See `quota`. " + old)
        self.write("code.md", "## quota\n\n```text\n" + old + "\n```\n")
        self.write("weak.md", body.replace("failed", "successful"))
        for path in ("CHANGELOG.md", "tests/guide.md", "config.md"):
            self.write(path, body)
        self.commit()
        self.write("api.d.ts", source.replace(old, new))
        data, summary = reports.context(self.root, ())
        self.assertIn("shared wording", summary)
        for docs in (data["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            rows = [r for r in docs["maintenance"]["items"] if r.get("match") == "property_prose"]
            self.assertCountEqual([(r["file"], r["line"], r["target_line"]) for r in rows],
                                  [("guide.md", 3, 3), ("item.md", 1, 3)])
            self.assertNotIn(new, str(rows))
        self.write("guide.md", body.replace(old, new))
        self.write("item.md", "- `quota` - Details. " + new)
        self.assertNotIn("property_prose", str(self.view()))

    def test_property_prose_uses_an_anchor_for_insertions_and_respects_limits(self):
        old = "当服务器正在处理上一次请求时，客户端会等待连接释放。"
        added = "如果连接已关闭，客户端会直接退出并返回错误。"
        source = "export interface Config {\n/**\n * " + old + "\n */\nwait: boolean;\n}\n"
        body = "## wait\n\n" + old
        self.write("api.d.ts", source)
        self.write("guide.md", body)
        self.commit()
        self.write("api.d.ts", source.replace(old, old + "\n * " + added))
        self.assertIn("property_prose", str(self.view()))
        self.write("guide.md", body + "\n\n连接关闭时会报错并退出。")
        self.write("other.md", body)
        rows = [r for r in self.view()["maintenance"]["items"] if r.get("match") == "property_prose"]
        self.assertEqual([(r["file"], r.get("manual_revision_line")) for r in rows],
                         [("other.md", None), ("guide.md", 5)])
        self.write("other.md", "# Other\n")
        self.write("guide.md", body + "\n\n" + added)
        self.assertNotIn("property_prose", str(self.view()))
        self.write("guide.md", body + "\n\n" + added.replace("客户端", "[客户端](#wait)"))
        self.assertNotIn("property_prose", str(self.view()))
        self.write("guide.md", body + "\n\n## second\n\n" + body)
        self.assertNotIn("property_prose", str(self.view()))
        self.write("guide.md", body)
        self.write("api.d.ts", source.replace(old, old.replace("服务器", "`服务器`")))
        self.assertNotIn("property_prose", str(self.view()))
        self.write("api.d.ts", source.replace(old, added))
        self.write("guide.md", body + "\n\n" + ("Short.\n\n" * 260))
        self.assertIn("property_prose_budget", self.view()["discovery_limits"])

    def test_property_prose_excludes_examples_private_and_ambiguous_members(self):
        old = "Only active accounts are eligible for the automatic discount."
        source = "export interface Policy {\n/**\n" + old + "\n*/\nactive: boolean;\n}\n"
        names = ("api.d.ts", "other.d.ts", "config.d.ts", "api.test-d.ts")
        for p in names:
            self.write(p, source)
        self.write("guide.md", "## active\n\n" + old)
        self.commit()
        new = source.replace("active accounts", "verified accounts")
        for p in names[2:]:
            self.write(p, new)
        for start in ("/** @internal", "/** @example", "/** @private", "/**\n```"):
            self.write("api.d.ts", new.replace("/**", start))
            self.assertNotIn("property_prose", str(self.view()))
        for p in names[:2]:
            self.write(p, new)
        self.assertNotIn("property_prose", str(self.view()))

    def test_count_scope_checks_public_text_only(self):
        path = "config.py"
        self.write(path, "MAX_RECORDS = 12\n")
        text = "Hidden records are skipped.\nThe job stops after `MAX_RECORDS` records.\n"
        self.write("guide.md", text + "\n## History\n\n" + text)
        self.write("usage.md", "忽略空行。\n最多处理 `MAX_RECORDS` 行。\n")
        self.write("code.md", "```text\n" + text + "```\n")
        self.write("tests/input.md", text)
        self.write("CHANGELOG.md", text)
        self.write("links.md", "Use [the manual](https://example.org/skip) with `MAX_RECORDS`.\n")
        self.write("inline.md", "Use `skip` before `MAX_RECORDS`.\n")
        self.write("tests/jobs.py", "JOB_LIMIT = 3\n")
        self.write("jobs.md", "Failed jobs are skipped. Stop at `JOB_LIMIT` jobs.\n")
        self.commit()
        self.write("tests/jobs.py", "JOB_LIMIT = 4\n")
        self.write(path, "MAX_RECORDS = 12\n# internal_marker_only\n")
        data, summary = reports.context(self.root, ())
        self.assertNotIn("internal_marker_only", str(data) + summary)
        self.assertIn("skipped items", summary)
        for docs in (data["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            self.assertIn("private_source", docs["discovery_limits"])
            rows = [r for r in docs["maintenance"]["items"] if r.get("match") == "count_scope"]
            self.assertCountEqual([(r["file"], r["line"], r["limit_line"], r["target_line"]) for r in rows],
                                  [("guide.md", 1, 2, 1), ("usage.md", 1, 2, 1)])
        self.write("guide.md", text.replace("` records.", "` records, hidden ones excluded."))
        self.write("usage.md", "忽略空行。\n最多处理 `MAX_RECORDS` 行，空行也计入。\n")
        work = self.view()["maintenance"]
        self.assertFalse(any(r.get("match") == "count_scope" for r in work["items"]))
        self.assertIn("guide.md", {r["file"] for r in work["items"]})

    def test_count_scope_rejects_ambiguous_names_and_caps_review(self):
        self.write("jobs.py", "ROW_LIMIT = 3\n")
        self.write("reports.py", "ROW_LIMIT = 7\n")
        paragraph = "Rows are discarded. Stop at `ROW_LIMIT` rows.\n"
        self.write("guide.md", paragraph)
        self.commit()
        self.write("jobs.py", "ROW_LIMIT = 4\n")
        self.assertNotIn("count_scope", str(self.view()))
        self.write("reports.py", "MAX_ROWS = 7\n")
        self.write("guide.md", "Rows are discarded. Compare `ROW_LIMIT` and `MAX_ROWS`.\n")
        self.assertNotIn("count_scope", str(self.view()))
        self.write("guide.md", (paragraph + "\n") * 68)
        self.commit()
        self.write("jobs.py", "ROW_LIMIT = 4\n\ndef allowed(n): return n <= ROW_LIMIT\n")
        docs = self.view()
        self.assertIn("behavior_budget", docs["discovery_limits"])
        self.assertEqual(docs["maintenance"]["priority_total"], 1)
        self.assertEqual(docs["maintenance"]["total"], 69)

    def test_base_option_traces_unchanged_subclass_through_verified_public_names(self):
        exports = ("from .pool import Pool\nfrom .clients import Reader\n"
                   "__all__ = ['Reader', 'Pool']\n")
        pool = "class Pool:\n    def __init__(self): pass\n"
        models = "class Job: pass\n"
        self.write("src/mail/__init__.py", exports)
        self.write("src/mail/pool.py", pool)
        self.write("src/mail/models.py", models)
        self.write("src/mail/clients.py", "from .pool import Pool\nclass Reader(Pool): pass\n")
        example = "```python\nmail.Reader()\nother.Reader()\n```\n"
        self.write("tutorial.md", example)
        self.write("guide.md", "# `mail.Reader`\n\n" + example + "\n## History\n\n" + example)
        self.write("contents.md", "* `mail.Reader`\n* `other.Reader`\n")
        self.write("tests/check.md", "* `mail.Reader`\n")
        self.write("CHANGELOG.md", "* `mail.Reader`\n")
        self.commit()
        current = "from .models import Policy\n" + exports.replace("'Pool']", "'Pool', 'Policy']")
        option = "from .models import Policy\n" + pool.replace("self)", "self, *, policy: Policy | None = None)")
        self.write("src/mail/__init__.py", current)
        self.write("src/mail/models.py", models + "class Policy: pass\n")
        self.write("src/mail/pool.py", option)
        data, summary = reports.context(self.root, ())
        self.assertIn("mail.Pool(policy=mail.Policy", summary)
        for docs in (data["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            rows = [v for v in docs["maintenance"]["items"] if v.get("match") == "public_option"]
            self.assertCountEqual([(r["file"], r["line"]) for r in rows],
                                  [("guide.md", 1), ("guide.md", 4), ("contents.md", 1), ("tutorial.md", 2)])
            self.assertTrue(all(r["target"] == "src/mail/pool.py" and r["target_line"] == 3 for r in rows))
        self.assertNotIn("public_option", str(self.view("guide.md")))
        for change in (current.replace(".clients", ".other"), current.replace("'Reader', ", ""),
                       current.replace("'Pool', ", ""), current.replace(", 'Policy'", "")):
            self.write("src/mail/__init__.py", change)
            self.assertNotIn("public_option", str(self.view()))
        self.write("src/mail/__init__.py", current)
        for change in (option.replace(".models", ".other"), option.replace("Policy | None", "list[Policy]"),
                       option.replace("__init__", "apply")):
            self.write("src/mail/pool.py", change)
            self.assertNotIn("public_option", str(self.view()))

    def test_forwarded_keyword_checks_only_unambiguous_positional_overflow(self):
        path = "src/inbox/_types.py"
        source = ("class Envelope:\n    def __init__(self, body='', *, color=None): pass\n\n"
                  "def wrap(data):\n    return Envelope()\n")
        revised = source.replace("Envelope()", "Envelope(color=data['color'])")
        self.write(path, source)
        self.write("src/inbox/__init__.py", "from ._types import Envelope\n")
        block = ("```python\nimport inbox\ninbox.Envelope(\n  'a', 'red')\n"
                 "inbox.Envelope('a', color='red')\ninbox.Envelope()\nother.Envelope('a', 'b')\n"
                 "inbox.Envelope(*items, 'b')\n# inbox.Envelope('a', 'b')\n"
                 "raise RuntimeError('must not execute')\n```\n")
        self.write("docs/use.md", block + block.replace("import inbox", "from other import inbox")
                   + block.replace("python", "javascript") + "\n## History\n\n" + block)
        self.write("tests/input.md", block)
        self.write("CHANGELOG.md", block)
        self.commit()
        self.write(path, revised)
        data, summary = reports.context(self.root, ())
        self.assertIn("2 positional arguments, limit 1", summary)
        for docs in (data["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            row, = [v for v in docs["maintenance"]["items"] if v.get("match") == "constructor_arity"]
            self.assertEqual((row["file"], row["line"], row["target"], row["target_line"], row["signature_line"]),
                             ("docs/use.md", 3, path, 5, 2))
        for change in (revised.replace("*,", "*rest,"), revised.replace("*, ", ""),
                       revised.replace("def __init__", "@classmethod\n    def __init__"),
                       revised + "Envelope = factory()\n", revised.replace("['color']", "['other']")):
            self.write(path, change)
            self.assertNotIn("constructor_arity", str(self.view()))
        self.write(path, revised)
        self.write("src/inbox/__init__.py", "from ._other import Envelope\n")
        self.assertNotIn("constructor_arity", str(self.view()))

    def test_constructor_example_scan_reports_incomplete_comparison(self):
        self.write("post.py", "class Tag:\n    def __init__(self, *, label): pass\n")
        self.write("guide.md", "```py\npost.Tag(1)\n#" + "x" * 16500 + "\n```\n")
        self.commit()
        self.write("post.py", "class Tag:\n    def __init__(self, *, label): pass\n"
                   "def read(values): return Tag(label=values['label'])\n")
        self.assertIn("constructor_budget", self.view()["discovery_limits"])
        self.write("guide.md", "```py\npost.Tag(1\n```\n")
        self.assertIn("constructor_unverified", self.view()["discovery_limits"])
        self.write("guide.md", "```py\n>>> read(values)\npost.Tag(1)\n>>> post.Tag(\n...  2)\n```\n")
        docs = self.view()
        self.assertNotIn("constructor_unverified", str(docs))
        self.assertEqual([r["line"] for r in docs["maintenance"]["items"]
                          if r.get("match") == "constructor_arity"], [4])
        self.write("guide.md", "```py\npost.Tag(label=1)\n```\n")
        self.assertNotIn("constructor_", str(self.view()))

    def test_constructor_scan_shares_the_manual_read_budget(self):
        old = "class Tag:\n    def __init__(self, *, label): pass\n"
        self.write("post.py", old)
        for i in range(75):
            self.write(f"docs/n{i:02}.md", f"# Guide {i}\n\n```py\npost.Tag({i})\n```\n")
        self.commit()
        self.write("post.py", old + "def wrap(options): return Tag(label=options['label'])\n")
        data, summary = reports.context(self.root, ())
        docs = data["architecture"]["documents"]
        self.assertIn("example_budget", docs["discovery_limits"])
        self.assertIn("Partial example search", summary)
        self.assertEqual(docs["maintenance"]["total"], 64)
        self.assertEqual(self.view(offset=63)["maintenance"]["items"][0]["file"], "docs/n63.md")

    def test_runner_migration_preserves_existing_commands_and_skips_unrelated_examples(self):
        old = "test:\n\tpip install -e .\n\tpytest tests\nlint:\n\truff check .\n"
        self.write("Makefile", old)
        block = "```shell\npip install -r requirements-docs.txt\npip install -e .\npytest tests\n```\n"
        self.write("docs/setup.md", block + "\n## History\n\n" + block)
        self.write("docs/test.md", "    $ pytest tests\n    $ pip install library\n")
        self.write("readme.md", "```console\npytest tests\n$ pip install -r requirements.txt\n```\n")
        self.write("guide.md", "```python\n$ pytest tests\n```\n")
        for p in ("tests/input.md", "other/docs/index.md", "secrets.md", "CHANGELOG.md"):
            self.write(p, block)
        self.commit()
        current = old.replace("pip install", "uv pip install").replace("pytest", "poetry run pytest")
        self.write("Makefile", current)
        data, summary = reports.context(self.root, ())
        self.assertIn("build recipe", summary)
        for docs in (data["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            rows = [r for r in docs["maintenance"]["items"] if r.get("match") == "build_command"]
            self.assertEqual([(r["file"], r["line"], r["target_line"]) for r in rows],
                             [("docs/setup.md", 2, 2), ("docs/setup.md", 3, 2),
                              ("docs/setup.md", 4, 3), ("docs/test.md", 1, 3)])
        self.assertNotIn("build_command", str(self.view("docs/setup.md")))
        self.write("Makefile", current + "legacy:\n\tpytest tests\n")
        self.write("docs/setup.md", block.replace("pip install -e", "uv pip install -e"))
        row, = [r for r in self.view()["maintenance"]["items"] if r.get("match") == "build_command"]
        self.assertEqual((row["file"], row["line"]), ("docs/setup.md", 2))
        self.write("docs/setup.md", block.replace("pip install", "uv pip install"))
        self.assertNotIn("build_command", str(self.view()))
        self.assertFalse(self.graph()[0].deps)

    def test_renamed_tool_requires_matching_dependency_and_target_evidence(self):
        self.write("Makefile", "test:\n\toldcheck .\n")
        self.write("requirements.txt", "oldcheck>=1.0\n")
        self.write("guide.md", "```sh\noldcheck\noldcheck --different\n```\n")
        self.commit()
        self.write("Makefile", "test:\n\tinspect check .\n")
        self.assertNotIn("build_command", str(self.view()))
        self.write("requirements.txt", "inspect>=2.0\n")
        row, = self.view()["maintenance"]["items"]
        self.assertEqual((row["match"], row["target_line"]), ("build_command", 2))
        for make in ("other:\n\tinspect check .\n", "test:\n\t$(TOOL) check .\n",
                     "test:\n\tinspect check .\n\tinspect format .\n",
                     "test:\n\tinspect check .\ntest:\n\tinspect format .\n"):
            self.write("Makefile", make)
            self.assertNotIn("build_command", str(self.view()), make)

    def test_build_command_budget_limits_and_pagination(self):
        old = "".join(f"run{n}:\n\ttool check{n}\n" for n in range(17))
        self.write("Makefile", old)
        self.write("guide.md", "```sh\n" + "tool check0\n" * 13 + "```\n")
        self.commit()
        self.write("Makefile", old.replace("tool", "uv run tool"))
        self.assertIn("manifest_recipe_budget", self.view()["discovery_limits"])
        self.write("Makefile", old.replace("tool", "uv run tool", 1))
        rows = self.view()["maintenance"]["items"] + self.view(offset=12)["maintenance"]["items"]
        self.assertEqual([row["line"] for row in rows], list(range(2, 15)))
        self.write("Makefile", "#" * 65537)
        self.assertIn("manifest_unverified", self.view()["discovery_limits"])

    def test_callback_type_follows_an_edited_interface_across_sections(self):
        source = ("export interface Brush {\n  width: number;\n}\n"
                  "export function paint(job: (tool: Brush) => void): void;\n")
        manual = "# paint(job)\n\n## job\n\nType: `(tool: kit.Brush) => void`\n"
        self.write("src/index.d.ts", source)
        for page in ("docs/api.md", "history.md", "secrets.md", "other/docs/api.md", "tests/data.md"):
            self.write(page, manual)
        self.write("docs/example.md", "## Examples\n\n" + manual.replace("#", "###"))
        self.commit()
        changed = source.replace("number", "number | undefined")
        self.write("src/index.d.ts", changed)
        data, summary = reports.context(self.root, ())
        self.assertIn("callback qualification", summary)
        for docs in (data["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            row, = [r for r in docs["maintenance"]["items"] if r["action"] == "review_callback_type"]
            self.assertEqual((row["file"], row["line"], row["target"], row["target_line"], row["interface_line"]),
                             ("docs/api.md", 5, "src/index.d.ts", 4, 1))
        self.assertNotIn("review_callback_type", str(self.view("docs/api.md")))
        for text in (manual.replace("kit.", ""), manual.replace("job", "other"), manual.replace("tool", "peer"),
                     manual.replace("paint", "draw"), manual.replace("Type:", "Example:")):
            self.write("docs/api.md", text)
            self.assertNotIn("review_callback_type", str(self.view()))
        self.write("docs/api.md", manual)
        for code in (changed + "export namespace kit {}\n", changed.replace("tool: Brush", "tool: kit.Brush"),
                     changed + changed.splitlines()[-1] + "\n", source + "export const pi: number;\n"):
            self.write("src/index.d.ts", code)
            self.assertNotIn("review_callback_type", str(self.view()), code)

    def test_callback_type_same_name_in_unchanged_declaration_is_ambiguous(self):
        source = ("export interface Brush {\n  width: number;\n}\n"
                  "export function paint(job: (tool: Brush) => void): void;\n")
        self.write("api.md", "# paint(job)\n\n## job\n\nType: `(tool: kit.Brush) => void`\n")
        self.write("src/first.d.ts", source)
        self.write("src/second.d.ts", source)
        self.commit()
        self.write("src/first.d.ts", source.replace("number", "number | undefined"))
        self.assertNotIn("review_callback_type", str(self.view()))

    def test_changed_callback_type_is_bounded_and_does_not_change_dependencies(self):
        code = "export interface Tool {\n  value: string;\n}\nexport function run(work: (arg: Tool) => void): void;\n"
        self.write("index.d.ts", code.replace("arg: Tool", "arg: string"))
        for n in range(9):
            self.write(f"docs/{n}.md", "# run(work)\n\n## work\n\nType: `(arg: lib.Tool) => void`\n")
        self.commit()
        self.write("index.d.ts", code)
        docs = self.view()
        self.assertIn("callback_type_budget", docs["discovery_limits"])
        self.assertEqual(sum(r["action"] == "review_callback_type" for r in docs["maintenance"]["items"]), 8)
        self.assertFalse(self.graph()[0].deps)

    def test_option_range_review_tracks_both_lines_and_clears_after_repair(self):
        old = "# Shade\n\nType: `string | boolean`\\\nDefault: `'red'`\\\nValues: `'red' | boolean`\n"
        self.write("guide.md", old)
        self.commit()
        partial = old.replace("string | boolean", "string | false | undefined")
        self.write("guide.md", partial)
        data, summary = reports.context(self.root, ())
        self.assertIn("listed values exceed", summary)
        for docs in (data["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            row, = [r for r in docs["maintenance"]["items"] if r["action"] == "review_option_range"]
            self.assertEqual((row["file"], row["line"], row["target_line"]), ("guide.md", 3, 5))
        self.write("guide.md", partial.replace("red' | boolean", "red' | false"))
        self.assertNotIn("review_option_range", str(self.view()))
        self.write("guide.md", old.replace("red' | boolean", "red' | 42"))
        self.assertIn("review_option_range", str(self.view()))

    def test_option_range_review_respects_context_and_unknown_types(self):
        for path in ("guide.md", "history.md", "secrets.md"):
            self.write(path, "# Option\n")
        self.commit()
        bad = "类型：`number | false`\n取值：`1 | true`\n"
        for path in ("history.md", "secrets.md"):
            self.write(path, "# Option\n\n" + bad)
        for fragment in ("```\n" + bad + "```", "## 示例\n\n" + bad, "## History\n\n" + bad,
                         bad.replace("number", "Mode"), bad.replace("false", "boolean"),
                         bad.replace("取值", "\n## Next\n\n取值"), bad.replace("1 | true", "1 | 2"),
                         "Type: `'x' | 1 | 0`\nValues: `\"x\" | 1.0 | -0`",
                         "Type: `true | false`\nValues: `boolean`"):
            self.write("guide.md", "# Option\n\n" + fragment)
            self.assertNotIn("review_option_range", str(self.view()), fragment)
        self.write("guide.md", "# Option\n\n" + bad)
        self.assertIn("review_option_range", str(self.view()))

    def test_error_catalog_preserves_index_work_until_both_entries_exist(self):
        def guide(names, links):
            toc = "".join(f"- [{n}](#app_err_{n})\n" for n in links)
            rows = "".join(f'| <a id="app_err_{n}">APP_ERR_{n.upper()}</a> | {n} |\n' for n in names)
            return "# Codes\n\n" + toc + "\n| Code | Detail |\n| --- | --- |\n" + rows

        names = ["read_path", "parse_type", "write_path"]
        expanded = names + ["parse_number"]
        self.write("docs/codes.md", guide(names, names))
        self.write("lib/errors.js", "const codes = {\n}\n")
        self.write("lib/parser.js", "function parse() {\n}\n")
        self.commit()
        self.write("lib/errors.js", "const codes = {\n APP_ERR_PARSE_NUMBER: createError('number'),\n}\n")

        def hints():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_error_catalog"]

        self.assertFalse(hints())
        self.write("lib/parser.js", "function parse() {\n throw new APP_ERR_PARSE_NUMBER()\n}\n")
        row, = hints()
        self.assertEqual((row["catalog_match"], row["line"], row["catalog_index_line"]), ("table", 10, 4))
        self.assertEqual((row["target"], row["declaration_file"]), ("lib/parser.js", "lib/errors.js"))
        self.write("docs/codes.md", guide(expanded, names))
        row, = hints()
        self.assertEqual((row["catalog_match"], row["line"]), ("index", 12))
        self.write("docs/codes.md", guide(expanded, names) + "\nSee [code](#app_err_parse_number).\n")
        self.assertEqual(hints()[0]["catalog_match"], "index")
        self.write("docs/codes.md", guide(expanded, expanded))
        self.assertFalse(hints())

    def test_error_catalog_reused_code_needs_a_guard_on_the_reported_value(self):
        self.write("docs/guide.md", "# Codes\n\n- [limit](#io_err_limit)\n\n"
                   '| Name | Details |\n| --- | --- |\n| <a id="io_err_limit">IO_ERR_LIMIT</a> | too big |\n')
        self.write("reader.js", "function read(size) {\n}\n")
        self.commit()
        for body, expected in (("throw new IO_ERR_LIMIT(size)", False),
                               ("if (enabled) {\n throw new IO_ERR_LIMIT(size)\n}", False),
                               ("if (size > 2) {\n log(new IO_ERR_LIMIT(size))\n}", False),
                               ("if (size > 2) {\n throw new IO_ERR_LIMIT(size)\n}", True)):
            self.write("reader.js", "function read(size) {\n" + body + "\n}\n")
            rows = [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_error_catalog"]
            self.assertEqual([r["condition_line"] for r in rows], [2] if expected else [])

    def test_error_catalog_new_class_requires_unique_group_and_same_package(self):
        body = "# Errors\n\n## ReadError\n\n## WriteError\n\n## RangeError\n"
        self.write("packages/reader/guide.md", body)
        self.write("packages/reader/api.py", "def load():\n    pass\n")
        self.commit()
        self.write("packages/reader/api.py",
                   "class DecodeError(Exception):\n    pass\n\ndef load():\n    raise DecodeError()\n")

        def hints():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_error_catalog"]

        self.write("packages/writer/guide.md", body)
        self.write("packages/reader/secrets.md", body)
        row, = hints()
        self.assertEqual((row["file"], row["catalog_match"], row["target_line"]),
                         ("packages/reader/guide.md", "section", 5))
        self.write("packages/reader/other.md", body)
        self.assertFalse(hints())
        self.write("packages/reader/other.md", "# Other\n")
        self.write("packages/reader/guide.md", body + "\n## DecodeError\n")
        self.assertFalse(hints())

    def test_default_change_checks_signature_owner_and_keyword_only_parameter(self):
        src = "def fetch(url, *, retries: int = 3, active=False):\n    pass\n"
        guide = "# fetch\n\n## retries\n\n默认值：`3`\n\n## active\n\nDefault: `False`\n"
        self.write("client.py", src)
        self.write("guide.md", guide)
        self.commit()
        self.write("client.py", src.replace("3", "5").replace("False", "True"))

        def hints():
            return [(r["edited_name"], r["previous_default"], r["new_default"], r["default_source"])
                    for r in self.view().get("maintenance", {}).get("items", []) if r["action"] == "review_default"]

        self.assertCountEqual(hints(), [("fetch.retries", "3", "5", "signature"),
                                       ("fetch.active", "False", "True", "signature")])
        for content in (guide.replace("fetch", "save"), guide.replace("3", "5").replace("False", "True"),
                        guide.replace("`3`", "`3` for guests").replace("`False`", "`False` for guests")):
            self.write("guide.md", content)
            self.assertFalse(hints())
        self.write("guide.md", guide)
        self.write("client.py", src.replace("3", "fallback()").replace("False", "None"))
        self.assertFalse(hints())

    def test_default_fallback_requires_same_lookup_and_dotted_key(self):
        source = 'def read():\n    return options.get("cache.max-age", 30)\n'
        self.write("client.py", source)
        self.write("guide.md", "## `cache.max-age`\n\nDefault: `30`\n")
        self.commit()
        updated = source.replace("30", "60")
        for text in (updated.replace("cache.", ""), updated.replace("options", "headers"),
                     updated.replace("60", "int(limit)"), updated):
            self.write("client.py", text)
            rows = [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_default"]
            self.assertEqual(len(rows), int(text == updated))

    def test_method_signature_distinguishes_new_and_prior_omissions_and_rebinds(self):
        base = "class Canvas:\n    def draw(self, left, top, width, height=0):\n        pass\n"
        page = "# Canvas\n\n## .draw()\n\n`canvas.draw(left, top, width)`\n"
        self.write("canvas.py", base)
        self.write("docs/api.md", page)
        self.commit()
        self.write("canvas.py", base.replace("width,", "width, scale=1,"))

        def rows():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_method_signature"]

        row, = rows()
        self.assertEqual((row["line"], row["missing_keys"], row["prior_omissions"]), (5, ["scale"], ["height"]))
        for invalid in (page.replace("Canvas", "Floor"), page.replace("left, top", "top, left"),
                        page.replace("canvas.draw", "floor.draw"), page.replace("`", "```\n"),
                        page.replace("`canvas", "## Nested\n\n`canvas"), page + page):
            self.write("docs/api.md", invalid)
            self.assertFalse(rows())
        self.write("docs/api.md", page.replace("width)", "width, scale=1)"))
        row, = rows()
        self.assertEqual((row["missing_keys"], row["prior_omissions"]), ([], ["height"]))
        self.write("docs/api.md", page.replace("width)", "width, scale=1, height=0)"))
        self.assertFalse(rows())
        self.write("docs/api.md", page)
        self.write("canvas.py", base.replace("height=0", "other=0"))
        self.assertFalse(rows())

    def test_method_signature_manual_edit_skips_ambiguous_owner_and_examples(self):
        code = "class Store:\n    def read(self, key, mode=None):\n        pass\n"
        page = "# Store\n\n## read(self, key)\n"
        self.write("store.py", code)
        self.write("README.md", page)
        self.commit()
        self.write("README.md", page.replace("key)", "key=None)"))

        def rows():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_method_signature"]

        row, = rows()
        self.assertEqual(row["absent_parameters"], ["mode"])
        self.write("second.py", code)
        self.assertFalse(rows())
        self.write("second.py", "pass\n")
        self.write("README.md", "# Examples\n\n## Store\n\n### read(self, key=None)\n")
        self.assertFalse(rows())

    def test_script_method_repeated_calls_need_unique_section_and_production_tag(self):
        title = '# Options\n\n## <a name="colors"></a>.colors(key, values)\n'
        self.write("docs/api.md", title)
        self.write("lib/build.ts", "export const mode = 0;\n")
        self.write("tests/build.ts", "// Tests\n")
        self.commit()

        def rows():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_script_method"]

        calls = "build()\n  .colors('a', [])\n  .colors('a', [])\n"
        self.write("tests/build.ts", calls)
        self.assertFalse(rows())
        self.write("lib/build.ts", "type === 'colors' ? unique : add;\n")
        row, = rows()
        self.assertEqual((row["line"], row["test_line"], row["edited_name"]), (3, 2, "colors"))
        self.write("tests/build.ts", calls + "  .colors('b', [])\n")
        self.assertEqual(rows(), [row])
        self.write("docs/other.md", title)
        self.assertFalse(rows())
        self.write("docs/other.md", "# Other\n")
        self.write("docs/api.md", title.replace('name="colors"', 'name="values"'))
        self.assertFalse(rows())
        self.write("docs/api.md", title)
        self.write("tests/build.ts", calls.splitlines()[1] + "\n")
        self.assertFalse(rows())

    def test_script_method_preserves_priority_and_rejects_unrelated_sections(self):
        self.write("src/renderer.ts", "export const base = 1;\n")
        self.write("docs/api.md", "## .renderer(options)\n\n## .showRendererOutput()\n")
        self.write("docs/start.md", "[API](api.md)\n")
        self.commit()
        self.write("src/renderer.ts", "output = templates.rendererText;\n")
        self.write("docs/start.md", "[API](missing.md)\n")
        data, summary = reports.context(self.root, ())
        rows = data["architecture"]["documents"]["maintenance"]["items"]
        self.assertEqual(rows[0]["action"], "repair_reference")
        row, = [r for r in rows if r["action"] == "review_script_method"]
        self.assertEqual(row["related_lines"], [3])
        self.assertIn("other matches on this page: 3", summary)
        self.write("src/renderer.ts", "output = templates.prerendererText;\n")
        self.assertFalse([r for r in self.view()["maintenance"]["items"]
                          if r["action"] == "review_script_method"])

    def test_script_entry_requires_direct_import_and_exact_mention(self):
        self.write("render.mjs", "import draw from './lib/render.mjs';\nexport default draw;\n")
        self.write("lib/render.mjs", "export default 1;\n")
        self.write("docs/browser.md", "Use `./render.mjs` here.\n")
        self.commit()
        self.write("lib/render.mjs", "export default 2;\n")

        def rows():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_script_entry"]

        row, = rows()
        self.assertEqual((row["entry_file"], row["entry_line"], row["target"]), ("render.mjs", 1, "lib/render.mjs"))
        self.write("docs/browser.md", "Use `other/render.mjs` here.\n")
        self.assertFalse(rows())
        self.write("docs/browser.md", "Use `./render.mjs` here.\n")
        self.write("render.mjs", "export default 1;\n")
        self.assertFalse(rows())

    def test_default_title_needs_changed_value_and_unique_current_manual(self):
        path = "tests/cache.test.ts"
        title = "it('cache.enabled defaults to false', () => {})\n"
        guide = "# Cache\n\n## enabled\n\n- Default: `false`\n"
        self.write(path, title)
        self.write("guide.md", guide)
        self.commit()

        def hints():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_default"]

        changed = title.replace("false", "true")
        for text in (title + changed, changed.replace("cache.", "queue."), changed.replace("true", "auto")):
            self.write(path, text)
            self.assertFalse(hints())
        self.write(path, changed)
        self.write("secret.md", guide)
        self.write("example.md", "# Examples\n\n" + guide.replace("# Cache", "## Cache").replace("## enabled", "### enabled"))
        row, = hints()
        self.assertEqual((row["file"], row["line"], row["target"], row["default_source"]),
                         ("guide.md", 5, path, "test_title"))
        self.write("second.md", guide)
        self.assertFalse(hints())

    def test_grouped_condition_needs_explicit_scope_and_one_complete_object(self):
        src = "export interface CacheOptions {\n  valid: boolean;\n  hot: boolean;\n  pinned: boolean;\n}\n"
        block = "# Cache\n\n```js\n{\n  valid: true,\n  hot: false,\n  pinned: true\n}\n```\n"
        page = "guide.md"
        self.write("cache.ts", "/**\n * Eligibility.\n */\n" + src)
        self.write(page, block)
        self.commit()

        def check(text, declaration=src):
            self.write("cache.ts", "/**\n * " + text + "\n */\n" + declaration)
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_grouped_condition"]

        sentence = "Keep an entry only if `valid` and either `hot` or `pinned`."
        for text in (sentence, "仅当 `valid` 且（`hot` 或 `pinned`）时保留。"):
            row, = check(text)
            self.assertEqual((row["required_key"], row["alternative_keys"], row["field_lines"]),
                             ("valid", ["hot", "pinned"], [5, 6, 7]))
        for text in (sentence.replace("either ", ""), sentence.replace("hot", "valid"),
                     sentence.replace("Keep", "Do not keep"), sentence.replace("only if", "if"),
                     "仅当 `valid` 且 `hot` 或 `pinned` 时保留。"):
            self.assertFalse(check(text))
        self.assertFalse(check(sentence, src.replace("export ", "")))
        self.assertFalse(check(sentence, src.replace("pinned:", "other:")))
        self.write(page, block.replace("pinned:", "other:"))
        self.assertFalse(check(sentence))
        self.write(page, block)
        self.write("second.md", block)
        self.assertFalse(check(sentence))
        self.write("second.md", block.replace("# Cache", "# Other"))
        self.write(page, block + "\n" + sentence + "\n")
        self.assertFalse(check(sentence))

    def test_hook_exception_needs_matching_type_and_heading(self):
        src, suite, page = "src/events.ts", "test/events.ts", "docs/events.md"
        manual = "# Events\n\n## `afterSave`\n\n## Other\n\n[Skipped](errors.md#skipped)\n"
        self.write(src, "// Events\n")
        self.write(suite, "// Cases\n")
        self.write(page, manual)
        self.write("docs/errors.md", "# Errors\n\n## Skipped\n")
        self.commit()
        decl = "/**\n * This error never reaches `afterSave` hooks.\n */\nexport class Skipped {}\n"
        case = "it('save does not call `afterSave` hooks', () => {\n  expectFailure(Skipped);\n});\n"

        def rows():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_hook_exception"]

        self.write(src, decl)
        for body in (case.replace("Skipped", "Other"), case.replace("Skipped", "'Skipped'"),
                     case.replace("does not call", "calls"), case + case,
                     case.replace("  expectFailure(Skipped);", "") + "  use(Skipped);\n"):
            self.write(suite, body)
            self.assertFalse(rows())
        self.write(suite, case)
        for tag in ("@example", "@private"):
            self.write(src, decl.replace("/**", "/**\n * " + tag))
            self.assertFalse(rows())
        self.write(src, decl)
        self.write(page, manual + "\n## afterSave\n")
        self.assertFalse(rows())
        self.write(page, manual)
        row, = rows()
        self.assertEqual((row["line"], row["target_line"], row["negative_line"]), (3, 2, 1))
        self.write(page, manual.replace("## Other", "Excludes [Skipped](errors.md#skipped).\n\n## Other"))
        self.assertFalse(rows())

    def test_condition_pair_requires_public_unambiguous_code_and_contrasting_tests(self):
        src, suite = "packages/a/src/store.ts", "packages/a/test/store.ts"
        page = "packages/a/docs/options.md"
        title = "# Options\n\n## `storeMode`\n"
        positive = "it('storeMode allows sample_private_input', () => {});\n"
        negative = "test('storeMode rejects unknown files', () => {});\n"
        self.write(page, title)
        self.write(src, "export const store = true;\n")
        self.write(suite, "// Tests\n")
        self.write("packages/b/test/store.ts", "// Tests\n")
        self.write("secrets.md", title)
        self.commit()

        def matches():
            return [r for r in self.view().get("maintenance", {}).get("items", ())
                    if r["action"] == "review_test_conditions"]

        self.write(suite, positive + negative)
        self.write(src, "// options.storeMode\nconst note = 'options.storeMode';\n")
        self.assertFalse(matches())
        self.write(src, "export const store = options.storeMode;\n")
        [row] = matches()
        self.assertEqual((row["file"], row["line"], row["target"], row["positive_line"], row["negative_line"]),
                         (page, 3, src, 1, 2))
        data, text = reports.context(self.root, ())
        self.assertIn("Test titles only", text)
        self.assertNotIn("sample_private_input", str(data) + text)
        self.write("packages/b/test/store.ts", positive + negative)
        self.write(suite, positive)
        self.assertFalse(matches())
        for bad in ("does not reject", "allows or rejects", "unclear"):
            self.write(suite, positive + negative.replace("rejects", bad))
            self.assertFalse(matches())
        self.write(suite, positive + negative)
        self.write("packages/a/docs/other.md", title)
        self.assertFalse(matches())
        self.write("packages/a/docs/other.md", "# Other\n")
        for i in range(3):
            self.write(f"packages/a/test/extra{i}.ts", "// Prior\n")
        self.commit()
        self.write(src, "export const store = !options.storeMode;\n")
        self.write(suite, positive.replace("allows", "accepts") + negative.replace("rejects", "forbids"))
        self.write("packages/b/test/store.ts", "// Changed\n")
        for i in range(3):
            self.write(f"packages/a/test/extra{i}.ts", "// Changed\n")
        self.assertIn("condition_budget", self.view()["discovery_limits"])
        self.assertFalse(matches())

    def test_deprecated_member_tracks_resolved_incoming_links_across_partial_edits(self):
        path = "packages/red/src/client.ts"
        original = "class Client {\n  /**\n   * Legacy format.\n   */\n  get oldMode() { return true; }\n}\n"
        self.write(path, original)
        manual = "packages/red/docs/options.md"
        body = "# Settings\n\n## `oldMode`\n\nUse on old clients.\n\n## modern\n"
        self.write(manual, body)
        self.write("packages/blue/docs/options.md", body)
        link = "[Legacy mode](options.md#oldmode)\n"
        for name in ("migration", "quickstart", "secrets", "history"):
            self.write(f"packages/red/docs/{name}.md", link)
        self.write("packages/red/docs/other.md", "[Other](options.md#modern)\n")
        self.commit()

        def hits():
            return {(r["file"], r["line"]) for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_deprecation"}

        for line in ("* Not deprecated.", "* ```\n   * @deprecated\n   * ```", "* Deprecated later",
                     "* @private\n   * @deprecated", "* @deprecated\n   * @internal"):
            self.write(path, original.replace("*/", line + "\n   */"))
            self.assertFalse(hits())
        for notice in ("* @deprecated Use modern.", "**Deprecated**: Use modern.", "__Deprecated__: Use modern."):
            self.write(path, original.replace("*/", notice + "\n   */"))
            self.assertEqual(hits(), {(manual, 3), ("packages/red/docs/migration.md", 1),
                                      ("packages/red/docs/quickstart.md", 1)})
        self.assertIn("Check migration advice", reports.context(self.root, ())[1])
        self.write("packages/red/docs/quickstart.md", link.replace("#oldmode", "#modern"))
        self.write(manual, body.replace("Use on", "Deprecated. Use on"))
        self.assertEqual(hits(), {(manual, 3), ("packages/red/docs/migration.md", 1)})
        self.write("packages/red/docs/second.md", body)
        self.assertFalse(hits())
        self.write("packages/red/docs/second.md", "# Different\n")
        self.write("packages/red/docs/migration.md", link.replace("#oldmode", "#modern"))
        self.assertFalse(hits())

    def test_deprecated_alias_locates_missing_guide_entries_without_inventing_a_version(self):
        source = "class Store {\n  constructor() {\n    this.oldKey = [];\n  }\n}\n"
        self.write("lib/store.js", source)
        for name in ("docs/legacy.md", "CHANGELOG.md", "secrets.md", "packages/other/docs/old.md"):
            self.write(name, "# Deprecated\n\n## oldKeys\n")
        self.write("docs/说明.md", "# 已弃用\n\n## store.oldKey\n")
        self.commit()
        alias = source.replace("this.oldKey = [];", "this.oldKey = this.newKey;")
        for suffix in ("", " // not deprecated", " // deprecate later"):
            self.write("lib/store.js", alias.replace(";", ";" + suffix))
            self.assertNotIn("review_deprecation", str(self.view().get("maintenance")))
        self.write("lib/store.js", alias.replace(";", "; // deprecated old name"))
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            row, = [r for r in docs["maintenance"]["items"] if r["action"] == "review_deprecation"]
            self.assertEqual((row["file"], row["target_line"], row["edited_name"], row["alias_of"]),
                             ("docs/legacy.md", 3, "oldKey", "newKey"))
            self.assertNotIn("since", row)

    def test_deprecated_method_overloads_and_reversed_alias_have_distinct_meanings(self):
        api = "export { Fail as OldFail }; // Deprecated\nclass Session {\n  fetch(): void;\n  fetch(n: number): void;\n}\n"
        self.write("api.d.ts", api)
        self.write("docs/old.md", "# Deprecated features\n\n## OldFail\n")
        self.write("docs/中文.md", "# 弃用\n")
        self.commit()
        self.write("api.d.ts", api.replace(" // Deprecated", "").replace("  fetch(", "  /** @deprecated since v2.1 */\n  fetch("))
        data, summary = reports.context(self.root, [])
        rows = [r for r in data["architecture"]["documents"]["maintenance"]["items"]
                if r["action"] == "review_deprecation"]
        self.assertCountEqual([(r["file"], r["edited_name"], r["signal"], r.get("since")) for r in rows],
                              [("docs/old.md", "OldFail", "marker_removed", None),
                               ("docs/old.md", "fetch", "tag", "v2.1"), ("docs/中文.md", "fetch", "tag", "v2.1")])
        self.assertIn("marker removed", summary)
        self.assertIn("since v2.1", summary)
        self.write("docs/old.md", "# Deprecated features\n\n## Withdrawn deprecations\n\n### OldFail\n"
                   "\n## Current\n\n### fetch()\n")
        revised = [r for r in self.view()["maintenance"]["items"] if r["action"] == "review_deprecation"]
        self.assertEqual([(r["file"], r["edited_name"]) for r in revised], [("docs/中文.md", "fetch")])
        self.write("api.d.ts", api + "/** @deprecated */\n// unrelated\nnext(): void;\n")
        docs = self.view()
        self.assertIn("deprecation_unverified", docs["discovery_limits"])
        self.assertNotIn("review_deprecation", str(docs.get("maintenance")))


    def test_command_option_checks_explicit_forwarding_and_rechecks_partial_edits(self):
        base = ('class Build:\n    name = "build"\n    options = [\n'
                '        option("fast"),\n        option("quiet"),\n    ]\n')
        child = ('from build import Build\nclass Ship(Build):\n    name = "ship"\n'
                 '    options = [f for f in Build.options if f.name != "legacy"]\n')
        body = "\n\n### Options\n\n- `--fast`: Fast.\n- `--quiet`: Quiet.\n"
        guide = "## build" + body + "\n## ship" + body + "\n## preview" + body
        self.write("build.py", base)
        self.write("ship.py", child)
        for name in ("cli.md", "tests/guide.md", "CHANGELOG.md", "other/docs/cli.md"):
            self.write(name, guide)
        self.commit()
        self.write("build.py", base.replace("    ]", '        option("alone"),\n    ]') +
                   '    def handle(self):\n        if self.option("alone"):\n'
                   '            if self.option("fast"):\n                return 1\n'
                   '            if self.option("quiet"):\n                return 1\n'
                   '            return 0\n        return 2\n')

        def hits(docs):
            return [row for row in docs.get("maintenance", {}).get("items", [])
                    if row["action"] == "review_command_option"]

        data, text = reports.context(self.root, ())
        compact, summary = reports.for_mcp(reports.context, data, text, compact=True)
        self.assertIn("ship --alone", summary)
        self.assertIn("shared via ship.py:4", summary)
        self.assertIn("bypassed by the return at line 14", summary)
        for docs in (compact["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            rows = hits(docs)
            self.assertEqual([(v["file"], v["command"]) for v in rows], [("cli.md", "build"), ("cli.md", "ship")])
            self.assertEqual(rows[1]["check_conflicts"], ["--fast", "--quiet"])
            self.assertEqual(rows[1]["guard_lines"], [10, 12])
        partial = guide.replace(body, body + "- `--alone`: Conflicts with `--fast`.\n", 1)
        self.write("cli.md", partial)
        rows = hits(self.view())
        self.assertEqual([(v["command"], v["already_listed"]) for v in rows], [("ship", False), ("build", True)])
        self.assertEqual(rows[1]["check_conflicts"], ["--quiet"])
        self.write("ship.py", child.replace("legacy", "alone"))
        self.assertEqual([v["command"] for v in hits(self.view())], ["build"])
        self.write("ship.py", child.replace('if f.name != "legacy"', "if keep(f)"))
        self.assertEqual([v["command"] for v in hits(self.view())], ["build"])
        self.write("ship.py", child)
        self.write("cli.md", guide.replace(body, body + "- `--alone`: Conflicts with `--fast` and `--quiet`.\n"))
        self.assertFalse(hits(self.view()))

    def test_command_option_accepts_a_short_alias_under_the_right_subcommand(self):
        base = 'class Jobs:\n    name = "jobs list"\n    options = [option("all"), option("quiet"),\n    ]\n'
        rows = "- `--all (-a)`: All.\n- `--quiet (-q)`: Quiet.\n"
        new = "- `--format (-f)`: Set format.\n"
        guide = "## jobs\n\n### jobs show\n\n" + rows + new + "\n### jobs list\n\n" + rows
        self.write("jobs.py", base)
        self.write("cli.md", guide)
        self.commit()
        self.write("jobs.py", base.replace("    ]", '        option("format", "f"),\n    ]'))
        row, = [r for r in self.view()["maintenance"]["items"] if r["action"] == "review_command_option"]
        self.assertEqual((row["command"], row["edited_name"]), ("jobs list", "--format"))
        self.write("cli.md", guide + new)
        self.assertNotIn("review_command_option", str(self.view()))

    def test_command_option_limits_children_and_skips_ambiguous_sections(self):
        base = 'class Base:\n    name = "run"\n    options = [option("one"), option("two"),\n    ]\n'
        self.write("base.py", base)
        items = "\n\n- `--one`: First.\n- `--two`: Second.\n\n"
        guide = ("## run" + items) * 2
        for i in range(5):
            self.write(f"child{i}.py", f'from base import Base\nclass Child{i}(Base):\n'
                       f'    name = "child{i}"\n    options = Base.options\n')
            guide += f"## child{i}" + items
        self.write("cli.md", guide)
        self.commit()
        self.write("base.py", base.replace("    ]", '        option("three"),\n    ]'))
        docs = self.view()
        self.assertIn("command_option_budget", docs["discovery_limits"])
        self.assertEqual([row["command"] for row in docs["maintenance"]["items"]
                          if row["action"] == "review_command_option"], [f"child{i}" for i in range(4)])
        batch = "".join(f'        option("extra{k}"),\n' for k in range(20))
        self.write("base.py", base.replace("    ]", batch + "    ]"))
        docs = self.view()
        self.assertIn("command_option_budget", docs["discovery_limits"])
        self.assertNotIn("review_command_option", str(docs))

    def test_option_scope_uses_separate_test_files_without_exposing_values(self):
        base = '@click.command()\n@click.option("--size-min")\n@click.option("--size-max")\ndef run(): pass\n'
        page = "# Limits\n\n- `--size-min <int>`\n- `--size-max <int>`\n"
        self.write("cli.py", base)
        for p in ("index", "guide", "settings", "config", "secrets/settings"):
            self.write(f"docs/{p}.md", page if p != "index" else "# Start")
        nav = "nav:\n  - index.md\n  - guide.md\n  - settings.md\n  - secrets/settings.md\n"
        self.write("mkdocs.yml", nav)
        self.commit()
        changed = base.replace("def run", '@click.option("--size-limit")\ndef run')
        self.write("cli.py", changed)
        self.assertNotIn("review_option_scope", str(self.view().get("maintenance")))
        case = "def test_run():\n    result = run(size_limit=0)\n    assert result == 'not_public'\n"
        self.write("tests/test_batch.py", case.replace("test_run", "test_default").replace("=0", "=83") + case)
        self.write("tests/test_single.py", case)
        self.write("tests/secrets.py", case)
        self.write("tests/test_near.py", case.replace("size_limit=", "size_limit_other="))
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            hits = [r for r in docs["maintenance"]["items"] if r["action"] == "review_option_scope"]
            self.assertEqual({r["file"] for r in hits}, {"docs/guide.md", "docs/settings.md"})
            for hit in hits:
                self.assertEqual((hit["edited_name"], hit["line"], hit["already_listed"]), ("--size-limit", 4, False))
                self.assertEqual(hit["test_cases"], [{"file": "tests/test_batch.py", "line": 4},
                                                     {"file": "tests/test_single.py", "line": 1}])
            self.assertNotIn("not_public", str(hits))
        self.write("docs/guide.md", page + "- `--size-limit <int>`\n")
        self.write("mkdocs.yml", nav.replace("  - settings.md\n", ""))
        hit, = [r for r in self.view()["maintenance"]["items"] if r["action"] == "review_option_scope"]
        self.assertEqual((hit["file"], hit["line"], hit["already_listed"]), ("docs/guide.md", 5, True))
        for extra in ("hidden=True", "expose_value=False", '"other_name"', '"--alias-name"'):
            self.write("cli.py", changed.replace('"--size-limit"', f'"--size-limit", {extra}'))
            self.assertNotIn("review_option_scope", str(self.view().get("maintenance")), extra)

    def test_option_scope_skips_incomplete_tests_and_reports_the_budget(self):
        base = '@click.command()\n@click.option("--size-min")\n@click.option("--size-max")\ndef run(): pass\n'
        self.write("cli.py", base)
        self.write("guide.md", "# Sizes\n\n- `--size-min`\n- `--size-max`")
        self.commit()
        self.write("cli.py", base.replace("def run", '@click.option("--size-limit")\ndef run'))
        self.write("tests/a.py", "def test_a():\n    run(size_limit=0)\n")
        self.write("tests/b.py", "def test_b():\n    def nested(): run(size_limit=0)\n    assert True\n")
        self.write("tests/c.py", "def test_c(:\n")
        self.write("tests/d.py", "def test_d():\n    assert run(size_limit='hidden')\n")
        self.write("tests/e.py", "def test_e():\n    assert run(size_limit=0)\n")
        docs = self.view()
        self.assertIn("option_case_budget", docs["discovery_limits"])
        self.assertIn("option_case_unverified", docs["discovery_limits"])
        self.assertNotIn("review_option_scope", str(docs.get("maintenance")))

    def test_new_command_flag_checks_only_its_direct_limitations(self):
        old = '@cli.command(name="preview")\n@cli.option("--port")\ndef preview(): pass\n'
        self.write("cli.py", old)
        self.write("notes.md", "`site preview` does *not* respect filters with `--strict-mode`.\n\n"
                   "For `site preview` the cache will not reset.\n\n"
                   "`site build` does not refresh.\n\n`site preview` only renders HTML with `--strict`.\n\n"
                   "[`site preview` does not apply](https://example.org)\n\n"
                   "~~~sh\n`site preview` never refreshes\n~~~\n")
        for page in ("使用.md", "CHANGELOG.md", "secrets.md"):
            self.write(page, "`site preview`不会读取过滤规则。\n")
        self.commit()
        new = ('tip = "Run `site preview` like `site build`."\n'
               + old.replace("def preview", '@cli.option("--strict", help=tip)\ndef preview'))
        self.write("cli.py", new)
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            rows = [r for r in docs["maintenance"]["items"] if r.get("match") == "command_limit"]
            self.assertCountEqual([(r["file"], r["line"], r["edited_name"]) for r in rows],
                                  [("notes.md", 1, "site preview --strict"), ("使用.md", 1, "site preview --strict")])
        for replacement in (new.replace("help=tip", "help=tip, hidden=True"),
                            new.replace("site preview", "other build"), new.replace("--strict", "--port")):
            self.write("cli.py", replacement)
            self.assertNotIn("command_limit", str(self.view().get("maintenance")))


    def test_source_address_identifies_repository_and_preserves_link_context(self):
        root = "https://raw.githubusercontent.com/a/guide/"
        source = self.write("cli.py", f"index = '{root}v1/index.json'\n")
        link = "https://github.com/A/guide#intro"
        self.write("guide.md", f"[See][ref]\n\n[ref]: {link}\n\n[Other]({link.replace('guide', 'guide2')})\n")
        self.write("CHANGELOG.md", f"<{link}>\n")
        self.write("secrets.md", f"<{link}>\n")
        self.write("history-test.md", f"# History\n\n[Past]({link})\n")
        self.commit()
        source.write_bytes(f"index = '{root}v2/index.json'\n".encode())
        self.assertNotIn("source_address", str(self.view().get("maintenance")))
        source.write_bytes(b"index = 'https://raw.githubusercontent.com/a/manual/v1/index.json'\n")
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            rows = [r for r in docs["maintenance"]["items"] if r.get("match") == "source_address"]
            self.assertEqual([(r["file"], r["line"], r["target"], r["target_line"]) for r in rows],
                             [("guide.md", 1, "cli.py", 1), ("guide.md", 3, "cli.py", 1)])
            self.assertNotIn("github.com", str(rows))

    def test_source_address_requires_an_isolated_public_literal_change(self):
        base = "https://example.org/manual"
        self.write("guide.md", f"[Link]({base}#details)\n\n[Other]({base}/v1)\n")
        self.write("cli.py", f"url = '{base}'\n")
        self.write("tests/test_urls.py", f"url = '{base}'\n")
        self.commit()
        self.write("tests/test_urls.py", "url = 'https://example.org/help'\n")
        for value in ("'https://example.org/help?key=value'", "'https://user@example.org/help'",
                      "'https://example.org/help'\nother = 3", "compute()"):
            self.write("cli.py", f"url = {value}\n")
            self.assertNotIn("source_address", str(self.view().get("maintenance")))
        self.write("cli.py", "url = 'https://example.org/help'\n")
        rows = [r for r in self.view()["maintenance"]["items"] if r.get("match") == "source_address"]
        self.assertEqual([(r["line"], r["target"]) for r in rows], [(1, "cli.py")])

    def test_edited_heading_gap_precedes_old_breakage_and_rechecks_the_new_entry(self):
        toc = "- [Alpha](#alpha)\n- [Beta](#beta)\n- [Gamma](#gamma)\n"
        old = "# Guide\n\n" + toc + "\n## Alpha\n\n## Beta\n\n## Gamma\n\n"
        old += "\n\n".join(f"[old](missing{n}.pdf)" for n in range(15))
        self.write("guide.md", old)
        self.commit()
        draft = old.replace("## Beta", "## Billing\n\n[Setup](missing-setup.md)\n\n## Beta")
        self.write("guide.md", draft)
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            work = docs["maintenance"]
            self.assertEqual(work["total"], 17)
            first, gap = work["items"][:2]
            self.assertEqual((first["action"], first["line"]), ("repair_reference", 11))
            self.assertEqual((gap["action"], gap["line"], gap["toc_before"], gap["toc_after"]),
                             ("review_navigation", 9, 3, 4))
        rest = self.view(offset=12)["maintenance"]["items"]
        self.assertEqual(len(rest), 5)
        self.write("guide.md", draft.replace("- [Beta]", "- [Billing](#billing)\n- [Beta]"))
        self.assertEqual(self.view()["maintenance"]["total"], 16)
        self.assertFalse(self.graph()[0].deps)

    def test_navigation_gap_requires_edited_peer_and_consistent_authored_list(self):
        toc = "- [Alpha](#alpha)\n- [Beta](#beta)\n- [Gamma](#gamma)\n"
        old = "# Guide\n\n" + toc + "\n## Alpha\n\n## Beta\n\n## Gamma\n"
        pages = {"unrelated": old.replace("## Beta", "## Billing\n\n## Beta"),
                 "other_level": old, "history": old.replace("# Guide", "# History"),
                 "short": old.replace("- [Gamma](#gamma)\n", ""),
                 "broken": old.replace("(#beta)", "(#gone)"),
                 "reverse": old.replace("(#alpha)", "(#tmp)").replace("(#beta)", "(#alpha)").replace("(#tmp)", "(#beta)"),
                 "duplicate": toc + "\n" + old, "secrets": old, "CHANGELOG": old}
        for name, text in pages.items():
            self.write(name + ".md", text)
        self.commit()
        for name, text in pages.items():
            new = "### Billing" if name == "other_level" else "## Billing"
            self.write(name + ".md", text + "\nNew text." if name == "unrelated"
                       else text.replace("## Beta", new + "\n\n## Beta"))
        self.assertFalse(any(r["action"] == "review_navigation"
                             for r in self.view().get("maintenance", {}).get("items", [])))

    def test_function_options_check_each_call_and_preserve_partial_coverage(self):
        old = "/**\n * Merge records.\n */\nexport function combine(records, options) {}\n"
        self.write("api.ts", old)
        manual = ("## read()\n\n### strict\n\n### fast\n\n### safe\n\n"
                  "## combine(records, options)\n\nSupports `strict`.\n\n"
                  "```ts\ncombine(items, {fast: true})\n```\n\n## combineSync()\n\nUse `safe` and `fast`.")
        for page in ("guide.md", "secrets.md", "CHANGELOG.md", "packages/other/docs/api.md"):
            self.write(page, manual)
        self.write("history.md", manual)
        self.write("old.md", "# History\n\n" + manual)
        self.write("duplicate.md", manual + "\n\n## combine(other)\n")
        self.commit()
        changed = old.replace("Merge records.", "The `strict`, `fast` and `safe` options are ignored. privateMarker")
        self.write("api.ts", changed)
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            row, = [r for r in docs["maintenance"]["items"] if r["action"] == "review_function_options"]
            self.assertEqual((row["file"], row["line"], row["target_line"]), ("guide.md", 9, 2))
            self.assertEqual(row["missing_keys"], ["fast", "safe"])
            self.assertIn("function_options_unverified", docs["discovery_limits"])
            self.assertNotIn("privateMarker", str(row))
        self.write("guide.md", manual.replace("Supports `strict`.", "Ignores `strict` and `fast`."))
        row, = [r for r in self.view()["maintenance"]["items"] if r["action"] == "review_function_options"]
        self.assertEqual(row["missing_keys"], ["safe"])
        self.write("guide.md", manual.replace("Supports `strict`.", "Ignores `strict`, `fast` and `safe`."))
        self.assertNotIn("review_function_options", str(self.view().get("maintenance")))
        self.assertFalse(self.graph()[0].deps)

    def test_function_options_keep_source_lines_and_skip_diagnostic_strings(self):
        self.write("api.ts", "/**\n * Select a format.\n */\nexport function save() {}\n")
        self.write("manual.md", "## save()\n\nWrite data.\n\n## zip\n\n## pretty\n")
        for i in range(5):
            self.write(f"a{i}.ts", "export const version = 1;\n")
        self.commit()
        body = "/**\n * The `zip` option selects compression.\n * The `pretty` option controls layout.\n */\n"
        self.write("api.ts", body + "export function save() {}\n")
        for i in range(5):
            self.write(f"a{i}.ts", "throw new Error('Invalid `zip` option');\n")
        docs = self.view()
        rows = [r for r in docs["maintenance"]["items"] if r["action"] == "review_function_options"]
        self.assertEqual([(r["target_line"], r["missing_keys"]) for r in rows], [(2, ["zip"]), (3, ["pretty"])])
        self.assertNotIn("function_options_budget", docs.get("discovery_limits", []))

    def test_function_options_require_an_export_and_skip_examples(self):
        old = "/**\n * 合并记录。\n */\nexport function merge() {}\n"
        self.write("api.js", old)
        self.write("guide.md", "## read()\n\n### strict\n\n## merge()\n\n合并记录。\n")
        self.commit()
        new = old.replace("合并记录。", "支持 `strict` 选项。")
        for invalid in (new.replace("export ", ""), new.replace("/**", "/** @internal"),
                        new.replace("/**", "/** @example"), new.replace("strict", "Strict"),
                        new.replace("merge()", "merged()"), new.replace("strict", "other")):
            self.write("api.js", invalid)
            self.assertNotIn("review_function_options", str(self.view().get("maintenance")))
        self.write("api.js", new)
        row, = [r for r in self.view()["maintenance"]["items"] if r["action"] == "review_function_options"]
        self.assertEqual((row["edited_name"], row["missing_keys"]), ("merge", ["strict"]))
        for literal in ("strict: true", "{ strict: false }", "strict=true"):
            self.write("guide.md", f"## read()\n\n### strict\n\n## merge()\n\n可以设置 `{literal}`。\n")
            self.assertNotIn("review_function_options", str(self.view().get("maintenance")))

    def test_option_requirement_ties_each_prerequisite_to_its_call_and_sibling_options(self):
        rule = "When using `fast` or `safe`, the adapter must provide `read`."
        manual = ("## send(items)\n\n### Options\n\n#### fast\n\n#### adapter\n\n" + rule +
                  "\n\n#### safe\n\n## receive(items)\n\n### fast\n\n### safe\n\n### adapter\n\n" + rule)
        base = "export interface Options {\n}\n"
        self.write("client.ts", base)
        for page in ("guide.md", "CHANGELOG.md", "secrets.md", "packages/other/docs/guide.md"):
            self.write(page, manual)
        self.write("other.md", manual.replace("#### safe", "#### strict"))
        self.write("negative.md", manual.replace("must provide", "must not provide"))
        self.write("example.md", manual.replace(rule, "```text\n" + rule + "\n```"))
        self.write("cn.md", manual.replace(rule, "使用 `fast` 或 `safe` 时，适配器必须提供 `read`。"))
        self.commit()
        note = " * With `adapter`, `send()` requires `adapter.open`. internalMarker"
        updated = base.replace("}", "/**\n" + note + "\n */\nreadonly local?: boolean;\n}")
        self.write("client.ts", updated)
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            hits = [r for r in docs["maintenance"]["items"] if r.get("match") == "option_requirement"]
            self.assertEqual(sorted((r["file"], r["line"], r["target_line"], r["edited_name"]) for r in hits),
                             [("cn.md", 9, 3, "local"), ("guide.md", 9, 3, "local")])
            self.assertNotIn("internalMarker", str(hits))
        self.write("guide.md", manual.replace(rule, rule + " With `local` the adapter must provide `open`."))
        self.assertTrue(any(r["file"] == "guide.md" and r.get("match") == "option_requirement"
                            for r in self.view()["maintenance"]["items"]))
        self.write("guide.md", manual.replace("`fast` or", "`fast`, `local` or"))
        self.assertFalse(any(r["file"] == "guide.md" and r.get("match") == "option_requirement"
                             for r in self.view()["maintenance"]["items"]))
        for invalid in (updated.replace("readonly", "private"), updated.replace("/**", "/** @example"),
                        updated.replace("requires", "does not require"), updated.replace("adapter.open", "other.open"),
                        updated.replace("send()", "record()"), updated.replace("/**", "/** @internal")):
            self.write("client.ts", invalid)
            self.assertNotIn("option_requirement", str(self.view().get("maintenance")))
        self.assertFalse(self.graph()[0].deps)

    def test_option_requirement_yields_to_return_contract_under_shared_budget(self):
        old = "Items sorted in input order."
        base = "/**\n * @returns " + old + "\n */\nexport function run() {}\n"
        self.write("lib.ts", base)
        self.write("guide.md", "## run()\n\nReturns " + old)
        self.commit()
        rows = "".join(f"/**\n * With `store`, `run()` needs `store.read`.\n */\nreadonly flag{i}?: boolean;\n"
                       for i in range(25))
        self.write("lib.ts", "interface Settings {\n" + rows + "}\n" + base.replace("input", "reverse"))
        docs = self.view()
        self.assertIn("option_requirement_budget", docs["discovery_limits"])
        self.assertIn("return_contract", str(docs["maintenance"]["items"]))
        self.write("lib.ts", base.replace(old, "Another promise.\n * @returns Different contents."))
        self.assertNotIn("return_contract", str(self.view().get("maintenance")))

    def test_property_note_tracks_a_changed_condition_and_keeps_the_original_link(self):
        old = "Streaming requires [a transport](https://example.org/transport) with upload support."
        source = "interface Policy {\n/**\n * Note: " + old + "\n * @example\n * send()\n */\nreadonly stream?: boolean;\n}\n"
        self.write("api.ts", source)
        body = "## stream\n\n> [!NOTE]\n> " + old.replace(" with", "\n> with")
        self.write("guide.md", body + "\n\n## streams\n\n" + old)
        self.write("example.md", "## stream\n\n```\n" + old + "\n```\n")
        self.write("CHANGELOG.md", body)
        self.write("secrets.md", body)
        self.commit()
        self.write("api.ts", source.replace(old, old + " Retry without streaming when safe. privateMarker"))
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            rows = [r for r in docs["maintenance"]["items"] if r.get("match") == "property_note"]
            self.assertEqual([(r["file"], r["line"], r["target"], r["target_line"]) for r in rows],
                             [("guide.md", 3, "api.ts", 3)])
            self.assertNotIn("privateMarker", str(rows))
        self.write("guide.md", body + "\n> Retry only when safe.")
        self.assertNotIn("property_note", str(self.view().get("maintenance")))

    def test_property_note_requires_a_public_declaration_outside_examples(self):
        old = "该属性只在服务端允许流式传输时生效。"
        note = " * 注意：" + old
        source = "class Options {\n/**\n" + note + "\n */\nstream: boolean;\n}"
        self.write("api.ts", source)
        self.write("guide.md", "## stream\n\n" + old)
        self.commit()
        updated = source.replace(old, old + "请核对协议。")
        for candidate in (updated.replace("stream:", "private stream:"), updated.replace("/**", "/** @example"),
                          updated.replace("/**", "/** @internal"), updated.replace("stream:", "streams:")):
            self.write("api.ts", candidate)
            self.assertNotIn("property_note", str(self.view().get("maintenance")))
        self.write("api.ts", updated)
        self.assertIn("property_note", str(self.view()["maintenance"]))

    def test_return_contract_requires_visible_old_sentence_under_the_method(self):
        old = "A list of matching rows after filtering."
        new = "A list of matching rows in upload order. internalDetail"
        source = "/**\n * @returns " + old + "\n */\nexport async function fetchRows<T>(keys: T[]) {}\n"
        self.write("lib/store.ts", source)
        manual = "### .fetchRows(keys)\n\nReturns a list of matching rows\nafter filtering.\n"
        self.write("docs/api.md", manual + "\n### fetchRow\n\n" + old)
        self.write("docs/history.md", "## History\n\n### fetchRows\n\n" + old)
        self.write("private/other/docs/api.md", manual)
        self.write("docs/snippets.md", "### fetchRows\n\n`" + old + "`\n\n```\n" + old + "\n```")
        self.commit()
        self.write("lib/store.ts", source.replace("keys: T[]", "keys: readonly T[]"))
        self.assertNotIn("return_contract", str(self.view().get("maintenance")))
        self.write("lib/store.ts", source.replace(old, new))
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            row, = [r for r in docs["maintenance"]["items"] if r.get("match") == "return_contract"]
            self.assertEqual((row["file"], row["line"], row["target"], row["target_line"]),
                             ("docs/api.md", 3, "lib/store.ts", 2))
            self.assertNotIn("internalDetail", str(docs))
        self.write("docs/api.md", manual.replace("after filtering", "in upload order"))
        self.assertNotIn("return_contract", str(self.view().get("maintenance")))

    def test_return_contract_source_budget_is_visible(self):
        for n in range(5):
            self.write(f"code{n}.js", f"/**\n * @returns The original list of documents.\n */\nfunction load{n}() {{}}\n")
        self.write("api.md", "## load4\n\nReturns the original list of documents.")
        self.commit()
        for n in range(5):
            self.write(f"code{n}.js", f"/**\n * @returns A sorted list of documents.\n */\nfunction load{n}() {{}}\n")
        docs = self.view()
        self.assertIn("return_contract_budget", docs["discovery_limits"])
        self.assertNotIn("return_contract", str(docs.get("maintenance")))

    def test_return_contract_rejects_ambiguous_or_nonpublic_declarations(self):
        old = "按当前请求的编号返回所有已审核通过的条目。"
        new = "按提交时间返回所有已审核通过的条目。"
        source = "/**\n * @return " + old + "\n */\nlistItems() {}\n"
        for name in ("one", "two"):
            self.write(name + "/lib.ts", source)
        self.write("guide.md", "## listItems\n\n" + old)
        self.write("one/docs/api.md", "## listItems\n\n" + old)
        self.commit()
        for name in ("one", "two"):
            self.write(name + "/lib.ts", source.replace(old, new))
        docs = self.view()
        self.assertIn("return_contract_unverified", docs["discovery_limits"])
        self.assertEqual([r["file"] for r in docs["maintenance"]["items"] if r.get("match") == "return_contract"],
                         ["one/docs/api.md"])
        self.write("two/lib.ts", source)
        self.write("one/lib.ts", source.replace(old, new).replace("listItems", "private listItems"))
        docs = self.view()
        self.assertIn("return_contract_unverified", docs["discovery_limits"])
        self.assertNotIn("return_contract", str(docs.get("maintenance")))

    def test_event_guard_reaches_related_calls_without_guessing_from_names(self):
        self.write("bus.ts", "function reset() {\n}\n")
        self.write("guide.md", "# Events\n\nFires on `.reset()`.\n\n调用 `.reset()` 时触发。\n\n"
                   "Emitted on `.resetAll()`.\n\nCall `.reset()`.\n\nFires on `.Reset()`.\n\n"
                   "Fires on [this link](https://example.org/`.reset()`).\n\n"
                   "## History\n\nEmitted by `.reset()`.")
        self.commit()
        note = "  // Calling `.reset()` emits `ready`. privateNote\n"
        guard = "  if (state.done) return;\n"
        for change in (note, guard, note + "  log();\n" + guard, note + guard):
            self.write("bus.ts", "function reset() {\n" + change + "}\n")
            docs = self.view()
            hits = [r["line"] for r in docs.get("maintenance", {}).get("items", []) if r.get("match") == "behavior"]
            self.assertEqual(sorted(hits), [3, 5] if change == note + guard else [])
            self.assertNotIn("privateNote", str(docs))
        self.write("guide.md", "# Events\n\n" + "Emitted by `.reset()`.\n\n" * 5)
        docs = self.view()
        self.assertIn("behavior_budget", docs["discovery_limits"])
        self.assertEqual(sum(r.get("match") == "behavior" for r in docs["maintenance"]["items"]), 3)

    def test_behavior_limits_require_local_pairs_and_stop_at_budget(self):
        self.write("quota.py", "def send():\n    pass\n")
        self.write("manual.md", "# Billing\n\nSubmit the invoice.\n")
        self.commit()
        guard = "    if total > quota:\n        note = BILLING_WARNING\n"
        limit = "    # 退款不得超过余额\n    refund = min(balance, request)\n"

        def scan(body):
            self.write("quota.py", "def send():\n" + body)
            docs = self.view()
            rows = [r for r in docs.get("maintenance", {}).get("items", [])
                    if r["action"] == "review_behavior_limit"]
            return docs, [(r["line"], r["signal"], r["evidence_line"]) for r in rows]

        self.assertEqual(scan(guard + limit)[1], [(2, "conditional_notice", 3), (4, "bounded_value", 5)])
        for unrelated in (guard.replace(">", "=="), guard.replace("        note", "        pass\n    note"),
                          limit.replace("refund =", "text = 'refund =").replace("request)", "request)'"),
                          limit.replace("# ", "# TODO "), limit.replace("不得", "可以")):
            self.assertEqual(scan(unrelated)[1], [])
        skipped = guard.replace("        note", "        skip = '" + "x" * 520 + "'\n        note")
        self.assertEqual(scan(skipped)[1], [])
        self.assertIn("behavior_budget", scan(skipped)[0]["discovery_limits"])
        waiting = "    # Hold pending transfers until midnight\n    if pending_transfers:\n        return\n"
        self.assertEqual(scan(waiting)[1], [(2, "until_guard", 3)])
        self.assertEqual(scan(waiting.replace("pending_transfers", "pending_refunds"))[1], [])
        docs, rows = scan(guard * 4)
        self.assertEqual(len(rows), 3)
        self.assertIn("behavior_budget", docs["discovery_limits"])

    def test_behavior_uses_code_and_comment_from_one_hunk_only(self):
        self.write("billing.js", "function submit() {\n  return;\n}\n")
        claim = "A shipment can be cancelled after the invoice is issued."
        self.write("manual.md", "# Rules\n\n" + claim)
        self.write("secrets.md", claim)
        self.write("archive.md", "# History\n\n" + claim)
        self.write("examples.md", "# Examples\n\n" + claim)
        self.write("url.md", "[Open](https://example.org/shipment/invoice)\n")
        self.write("code.md", "```js\n" + claim + "\n```")
        self.commit()
        comment = "  // Check shipment against invoice before accepting. internalOnly\n"
        code = "  checkShipmentInvoice();\n"
        for content in (comment, code, comment + "  logEvent();\n", comment + "  logEvent(); // shipment invoice\n"):
            self.write("billing.js", "function submit() {\n" + content + "  return;\n}\n")
            self.assertFalse(any(r.get("match") == "behavior"
                                 for r in self.view().get("maintenance", {}).get("items", [])))
        self.write("billing.js", "function submit() {\n" + comment + code + "  return;\n}\n")
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            row, = [r for r in docs["maintenance"]["items"] if r.get("match") == "behavior"]
            self.assertEqual((row["file"], row["line"], row["target"], row["target_line"]),
                             ("manual.md", 3, "billing.js", 2))
            self.assertNotIn("internalOnly", str(docs))
        self.assertFalse(self.graph()[0].deps)
        self.write("manual.md", "The current rules are in a separate guide.")
        self.assertFalse(any(r.get("match") == "behavior"
                             for r in self.view().get("maintenance", {}).get("items", [])))

    def test_broad_comment_needs_more_than_two_shared_words(self):
        self.write("ui.js", "init();\n")
        self.write("guide.md", "Match system requirements before installation.\n")
        self.commit()
        self.write("ui.js", "// Match system display color preference.\nmatchSystemDisplayColorPreference();\n")
        self.assertFalse(self.view().get("maintenance"))
        self.write("guide.md", "Match system color settings.\n")
        self.assertEqual(self.view()["maintenance"]["items"][0]["match"], "behavior")

    def _setup_rows(self):
        return [r for r in self.view().get("maintenance", {}).get("items", [])
                if r["action"] == "review_test_setup"]

    def test_setup_requires_new_manifest_and_changed_fixture_and_unique_guide(self):
        guide = "# Development\n\n## Testing\n\n```python\ndocker compose up\n```\n"
        self.write("docs/contributing.md", guide)
        self.write("tests/conftest.py", "version = 1\n")
        self.commit()
        self.write("compose.yaml", "services: {private_service: {}}\n")
        self.assertFalse(self._setup_rows())
        self.write("tests/conftest.py", "version = 2\n")
        row, = self._setup_rows()
        self.assertEqual((row["file"], row["line"], row["target"]), ("docs/contributing.md", 3, "compose.yaml"))
        _, text = reports.context(self.root, ())
        self.assertIn("compare tests/conftest.py", text)
        self.assertNotIn("private_service", text + str(row))
        other = self.write("testing.md", "# Tests\n")
        self.assertFalse(self._setup_rows())
        other.unlink()
        self.write("docs/contributing.md", guide.replace("python", "sh"))
        self.assertFalse(self._setup_rows())
        self.commit()
        self.write("docs/contributing.md", guide)
        self.write("compose.yaml", "services: {}\n")
        self.write("tests/conftest.py", "version = 3\n")
        self.assertFalse(self._setup_rows())

    def test_setup_removed_manifest_excludes_history_and_other_paths(self):
        self.write("CONTRIBUTING.md", "# Testing\n\n```sh\npip install -r requirements.txt\n"
                   "pip install -r docs/requirements.txt\n```\n\n## Changelog\n\n```sh\npip install -r requirements.txt\n```\n")
        manifest = self.write("requirements.txt", "pytest\n")
        self.write("src/main.py", "version = 1\n")
        self.commit()
        manifest.unlink()
        self.assertFalse(self._setup_rows())
        self.write("pyproject.toml", "[project]\n")
        self.assertEqual([(r["line"], r["setup_change"]) for r in self._setup_rows()], [(4, "removed_requirements")])
        self.write("requirements.txt", "pytest>=8\n")
        self.assertFalse(self._setup_rows())

    def test_input_precedence_requires_title_and_adjacent_assertions(self):
        page = "# Output\n\nUse `LOG_MODE` to set the default.\n\nPass `--format=json` or `--quiet`.\n"
        path = "test/log-mode.test.js"
        title = "it('flags --format=json and --quiet override LOG_MODE', async () => {\n"
        check = "  assert.equal(run({LOG_MODE: 'private_value'}, ['--format=json']), 'private_result');\n"
        suite = title + check + check.replace("--format=json", "--quiet") + "});\n"
        self.write("README.md", page)
        self.commit()

        def matches():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_input_precedence"]

        self.write(path, suite)
        row, = matches()
        self.assertEqual((row["file"], row["line"], row["related_lines"]), ("README.md", 3, [5]))
        self.assertEqual((row["flags"], row["assertion_lines"]), (["--format", "--quiet"], [2, 3]))
        _, text = reports.context(self.root, ())
        self.assertIn("in assertions 2, 3", text)
        self.assertNotIn("private_", str(row) + text)
        for other in (suite.replace("override", "accompany"), suite.replace("LOG_MODE:", "OTHER:"),
                      suite.replace("['--", "['--other-"), suite.replace(title, title + "});\n")):
            self.write(path, other)
            self.assertFalse(matches())
        self.write(path, suite)
        for other in (page.replace("Pass", "## More\n\nPass"), page.replace("Output", "History"),
                      page.replace("LOG_MODE", "ANOTHER_MODE")):
            self.write("README.md", other)
            self.assertFalse(matches())
        self.write("README.md", page)
        self.write("docs/other.md", page)
        self.assertFalse(matches())
        self.write("docs/other.md", "# Other\n")
        self.write(path, "  run();\n")
        self.commit()
        self.write(path, title + "  run();\n" + check + "});\n")
        self.assertFalse(matches())
        self.write(path, suite)
        self.assertEqual(matches(), [row])
        self.commit()
        migrated = suite.replace("async ()", "async t").replace("assert.equal", "t.is")
        self.write(path, migrated)
        self.assertFalse(matches())
        self.write(path, migrated.replace("private_result", "new_value", 1))
        self.assertEqual(matches()[0]["assertion_lines"], [2])

    def test_operation_pair_checks_new_and_tracked_suites_without_showing_expected_values(self):
        def case(method, expected):
            return ("it('tracks shared writes during " + method + "', () => {\n"
                    "  const db = open({journal: true});\n  db." + method + "();\n"
                    "  assert.equal(db.read(), '" + expected + "');\n});\n")

        def pairs():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_test_operations"]

        path = "test/journal.test.ts"
        page = "# Options\n\n## journal\n"
        self.write("guide.md", page)
        self.write("src/store.ts", "export const active = false;\n")
        self.commit()
        self.write("src/store.ts", "export const active = true;\n")
        first = case("flush", "private_first")
        second = case("rewrite", "private_second")
        self.write(path, first + second)
        row, = pairs()
        self.assertEqual((row["line"], row["target_line"], row["related_line"], row["operations"]),
                         (3, 1, 6, ["flush", "rewrite"]))
        _, text = reports.context(self.root, ())
        self.assertIn("compare flush and rewrite", text)
        self.assertNotIn("private_first", str(row) + text)
        self.write(path, first + second + "//" + "x" * 131072)
        self.assertFalse(pairs())
        self.assertIn("condition_budget", self.view()["discovery_limits"])
        for changed in (second.replace("db.read", "db.load"), second.replace("private_second", "private_first"),
                        second.replace("true", "false"), second.replace("shared writes", "separate files")):
            self.write(path, first + changed)
            self.assertFalse(pairs())
        self.write(path, first + second)
        self.write("other.md", page)
        self.assertFalse(pairs())
        self.write("other.md", "# Other\n")
        self.write(path, "// Empty\n")
        self.commit()
        self.write(path, first + second)
        self.write("src/store.ts", "export const active = false;\n")
        self.assertEqual(pairs(), [row])

    def test_removed_terms_named_keys_across_wrapped_lines(self):
        before = "# Runtime\n\nRead the cache with\n`state['private.key']` and `state['default']`.\n"
        after = "# Runtime\n\nRead the cache with `state['default']`.\n"
        self.write("guide.md", before)
        self.commit()
        self.write("guide.md", after)
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            row, = [r for r in docs["maintenance"]["items"] if r["action"] == "review_removed_terms"]
            self.assertEqual((row["line"], row["base_lines"], row["removed_count"]), (3, [4], 1))
            self.assertNotIn("private.key", str(row))
        for fixed in (after + "\nSee `private.key`.\n", before.replace("private.key", "new.key"),
                      before.replace("with\n", "with ")):
            self.write("guide.md", fixed)
            self.assertNotIn("review_removed_terms", str(self.view().get("maintenance")))

    def test_removed_terms_member_shorthand_and_partial_rewrite(self):
        page = "Run `worker.sync()` or `worker.wait` to finish.\n"
        self.write("guide.md", page)
        self.commit()
        for spelling in ("`.wait`", "`<job>.wait`", "`worker.join`", "worker.wait"):
            self.write("guide.md", page.replace("`worker.wait`", spelling))
            self.assertNotIn("review_removed_terms", str(self.view().get("maintenance")))
        self.write("guide.md", page.replace(" or `worker.wait`", ""))
        self.assertIn("review_removed_terms", str(self.view().get("maintenance")))

    def test_removed_terms_named_keys_ignore_hidden_and_example(self):
        text = "Read `fetch('store.name')` with care."
        page = "# Demo\n\n<!-- " + text + " -->\n\n```\n" + text + "\n```\n\n## Examples\n\n" + text + "\n"
        self.write("guide.md", page)
        self.commit()
        self.write("guide.md", page.replace("`fetch('store.name')`", "it"))
        self.assertNotIn("review_removed_terms", str(self.view().get("maintenance")))

    def test_removed_terms_identify_a_partial_rewrite_without_exposing_old_names(self):
        before = ("# Transport\n\nThe worker uses `oldLoop` and `parserOne` implementations.\n\n"
                  "默认使用 `firstMode`、`secondMode`、`thirdMode` 和 `fallbackMode`。\n")
        after = ("# Transport\n\nThe worker uses automatic selection with `parserOne`, `parserTwo` or `parserThree`.\n\n"
                 "默认使用 `firstMode` 和 `fallbackMode`。\n")
        self.write("guide.md", before)
        self.commit()
        self.write("guide.md", "Intro\n\n" + after)
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            rows = [r for r in docs["maintenance"]["items"] if r["action"] == "review_removed_terms"]
            self.assertEqual([(r["line"], r["base_lines"], r["removed_count"]) for r in rows],
                             [(5, [3], 1), (7, [5], 2)])
            self.assertNotIn("oldLoop", str(rows))
            self.assertNotIn("secondMode", str(rows))
        self.write("guide.md", after.replace("automatic", "`oldLoop` and automatic").replace("和", "、secondMode、thirdMode 和"))
        self.assertNotIn("review_removed_terms", str(self.view().get("maintenance")))

    def test_removed_terms_ignore_renames_reordering_and_hidden_material(self):
        sentence = "Enable `rain` and `snow` in winter."
        rows = [sentence, sentence, sentence, "[ref](https://example.org/`rain`and`snow`)",
                "```\n" + sentence + "\n```", "## History\n\n" + sentence]
        self.write("guide.md", "\n\n".join(rows))
        self.commit()
        rows[:3] = [sentence.replace("rain", "hail"), "Enable `snow` and `rain` in winter.",
                    sentence.replace("`rain`", "rain")]
        self.write("guide.md", "\n\n".join(rows[:3] + [t.replace("`rain`", "") for t in rows[3:]]))
        self.assertNotIn("review_removed_terms", str(self.view().get("maintenance")))

    def test_link_scope_tracks_unchanged_uses_across_line_endings_and_insertions(self):
        original = ("# Links\n\n[All widgets][all]\n\n[Tabs][tabs]\n\n"
                    "[all]: https://example.org/2.1/widgets.html\n"
                    "[tabs]: https://example.org/2.1/widgets.html#tabs\n")
        self.write("guide.md", original.replace("\n", "\r\n").encode())
        self.commit()
        new = "\n" + original.replace("2.1/widgets.html#tabs", "docs/5.3/widgets/tabs/").replace(
            "2.1/widgets.html", "docs/5.3/widgets/alerts/")
        self.write("guide.md", new.encode())
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            rows = docs["maintenance"]["items"]
            row, = [r for r in rows if r["action"] == "review_link_scope"]
            self.assertEqual((row["base_line"], row["line"], row["definition_line"]), (3, 4, 8))
            self.assertNotIn("example.org", str(row))
            self.assertTrue(any(r["action"] == "review_removed_references" for r in rows))
        for text in (new.replace("widgets/alerts/", "widgets/"), new.replace("widgets/alerts/", "widgets/index.html"),
                     new.replace("[all]\n", "[all]  \n"), new.replace("[All widgets]", "[Alerts]"),
                     new + "\n[other]: https://example.org/docs/5.3/widgets/alerts/\n"):
            self.write("guide.md", text.encode())
            self.assertNotIn("review_link_scope", str(self.view().get("maintenance")))

    def test_link_scope_inline_requires_a_single_replacement_and_plain_same_host_path(self):
        url = "https://example.org/docs/v1/api/"
        body = f"[API]({url})\n\nAnother [API]({url})\n"
        self.write("guide.md", body)
        self.commit()
        child = "https://example.org/docs/v2/api/functions/"
        self.write("guide.md", body.replace(url, child, 1))
        row, = [r for r in self.view()["maintenance"]["items"] if r["action"] == "review_link_scope"]
        self.assertEqual(row["line"], 1)
        self.assertNotIn("definition_line", row)
        for alternate in (child + "?token=private", child.replace("example.org", "other.org"),
                          child.replace("functions/", ""), child + "#function", child + "../"):
            self.write("guide.md", body.replace(url, alternate, 1))
            self.assertNotIn("review_link_scope", str(self.view().get("maintenance")))
        self.write("guide.md", body.replace(url, child, 1).replace("[API]", "[Functions]", 1))
        self.assertNotIn("review_link_scope", str(self.view().get("maintenance")))

    def test_link_scope_bounds_candidates_without_dropping_removal_review(self):
        uses = "".join(f"[Section {i}][s{i}]\n\n" for i in range(17))
        refs = "".join(f"[s{i}]: https://example.org/guide/{i}/\n" for i in range(17))
        self.write("guide.md", uses + refs)
        self.commit()
        self.write("guide.md", uses + refs.replace("/\n", "/item/\n"))
        first, second = self.view(), self.view(offset=12)
        self.assertIn("link_scope_budget", first["discovery_limits"])
        rows = first["maintenance"]["items"] + second["maintenance"]["items"]
        matches = [r["definition_line"] for r in rows if r["action"] == "review_link_scope"]
        self.assertEqual(len(set(matches)), 16)
        self.assertTrue(any(r["action"] == "review_removed_references" for r in rows))

    def test_removed_references_report_base_positions_without_disclosing_destinations(self):
        original = ("# Guide\n\n[Details](https://example.org/guide?private=old-value)\n"
                    "![Map](assets/map.png)\n[Download](files/manual.zip)\n\nKeep this.\n")
        self.write("guide.md", original)
        self.write("assets/map.png", b"image")
        self.write("files/manual.zip", b"archive")
        self.write("secrets.md", original)
        self.write("CHANGELOG.md", original)
        self.commit()
        for name in ("guide.md", "secrets.md", "CHANGELOG.md"):
            self.write(name, "# Guide\n\nKeep this.\n")
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            row, = docs["maintenance"]["items"]
            self.assertEqual(row, {"action": "review_removed_references", "file": "guide.md",
                                   "line": 3, "base_lines": [3, 4, 5], "touches_edit": True,
                                   "removed": {"embed": 1, "external": 1, "file": 1}})
            self.assertNotIn("old-value", str(docs))
            self.assertNotIn("map.png", str(row))
        self.assertNotIn("maintenance", self.view("secrets.md"))
        self.write("guide.md", original)
        self.assertNotIn("maintenance", self.view())

    def test_resource_review_uses_parsed_links_and_normalizes_rewrites(self):
        body = ("# Links\n\n![图](images/help%20page.png)\n[More][ref]\n\n[ref]: https://example.org/info\n"
                "\nhttps://example.org/info\n\n~~~\nhttps://example.org/code\n~~~\n")
        self.write("images/help page.png", b"ok")
        self.write("guide.md", body)
        self.commit()

        def reviews():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_removed_references"]

        self.write("guide.md", '<img src="./images/help page.png">\n\n[New](https://example.org/info)\n')
        self.assertFalse(reviews())
        self.write("guide.md", body.replace("[More][ref]", "More").replace("\nhttps://example.org/info\n", "\n"))
        row, = reviews()
        self.assertEqual(row["removed"], {"external": 1})
        self.assertEqual(row["base_lines"], [4])
        self.write("guide.md", body.replace("![图]", "[图]"))
        self.assertEqual(reviews()[0]["removed"], {"embed": 1})
        self.write("guide.md", "~~~md\n" + body + "~~~\n")
        self.assertEqual(reviews()[0]["removed"], {"embed": 1, "external": 1})

    def test_resource_review_tracks_deletions_after_insertions_and_reports_truncation(self):
        links = "".join(f"https://example.org/item{i}\n" for i in range(6))
        self.write("guide.md", "# Guide\n\nIntro\n" + links + "End\n")
        self.commit()
        self.write("guide.md", "# Guide\nNew\nText\n\nIntro\nEnd\n")
        row, = self.view()["maintenance"]["items"]
        self.assertEqual((row["line"], row["base_lines"]), (6, [4, 5, 6, 7]))
        self.assertEqual((row["additional_base_lines"], row["removed"]), (2, {"external": 6}))
        self.write("guide.md", "")
        row, = self.view()["maintenance"]["items"]
        self.assertEqual((row["line"], row["additional_base_lines"]), (1, 2))

    def test_resource_review_reports_budget_and_respects_explicit_paths(self):
        for i in range(5):
            self.write(f"file{i}.md", "https://example.org/path\n")
        self.commit()
        for i in range(5):
            self.write(f"file{i}.md", "Text\n")
        self.assertIn("reference_unverified", self.view()["discovery_limits"])
        row, = self.view("file2.md")["maintenance"]["items"]
        self.assertEqual((row["file"], row["base_lines"]), ("file2.md", [1]))

    def test_member_lists_use_direct_siblings_and_skip_moves_and_examples(self):
        manual = "# Renderer\n\n## options\n\n### width\n\n### height\n"
        source = ("export interface Options {\n  width: number;\n  height: number;\n"
                  "  panel: {\n    hidden: string;\n  };\n  old: boolean;\n}\n"
                  "/**\n * Usage\n  pixels: 10\n * End\n */\nexport function draw(): void;\n")
        self.write("index.d.ts", source)
        self.write("readme.md", manual)
        self.commit()

        def rows():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_option_list"]

        for inserted in ("  /** @private */\n  pixels: number;\n",
                         "  /**\n  pixels: 80\n  */\n",
                         "  /** @internal */\n  pixels: number;\n"):
            self.write("index.d.ts", source.replace("  panel:", inserted + "  panel:"))
            self.assertEqual(rows(), [])
        self.write("index.d.ts", source.replace("  old: boolean;\n", "").replace("  width:", "  old: boolean;\n  width:"))
        self.assertEqual(rows(), [])
        changed = source.replace("  pixels: 10\n", "").replace("  panel:", "  readonly pixels?: number;\n  panel:")
        self.write("index.d.ts", changed)
        row, = rows()
        self.assertEqual((row["missing_keys"], row["peer_lines"], row["target_line"]), (["pixels"], [5, 7], 4))
        self.write("readme.md", manual.replace("height", "hidden"))
        self.assertEqual(rows(), [])
        self.write("readme.md", manual)
        self.write("docs/other.md", manual)
        self.assertEqual(rows(), [])
        self.write("docs/other.md", "# Other\n")
        self.write("readme.md", manual + "\n### pixels(value)\n")
        self.assertEqual(rows(), [])
        many = "".join(f"  option{i}: number;\n" for i in range(65))
        self.write("index.d.ts", changed.replace("  panel:", many + "  panel:"))
        data, summary = reports.context(self.root, ())
        self.assertIn("member_list_budget", data["architecture"]["documents"]["discovery_limits"])
        self.assertIn("Partial member comparison", summary)

    def test_member_lists_branch_requires_same_receiver_and_local_prose(self):
        source = "export interface Panel {\n  wide: boolean;\n  tall: boolean;\n}\n"
        manual = "# Panel\n\n## wide\n\nUses `tall`.\n\n## tall\n"
        self.write("index.d.ts", source)
        self.write("Panel.js", "export function run(cfg) {\n}\n")
        self.write("readme.md", manual)
        self.commit()
        self.write("index.d.ts", source.replace("}", "  resize: boolean;\n}"))
        draft = manual + "\n## resize\n\nSee `wide`.\n\n```js\ncfg.tall\n```\n"
        self.write("readme.md", draft)
        branch = "if (cfg.wide && cfg.tall) {\n  if (cfg.resize) {\n    change()\n  }\n}\n"

        def rows(body):
            self.write("Panel.js", "export function run(cfg) {\n" + body + "}\n")
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_member_condition"]

        for invalid in ("/*\n" + branch + "*/\n", branch.replace("cfg.resize", "other.resize"),
                        branch.replace("cfg.tall", "cfg.tall || cfg.extra"), branch + branch):
            self.assertEqual(rows(invalid), [])
        row, = rows(branch)
        self.assertEqual((row["operator"], row["unmentioned_keys"]), ("&&", ["tall"]))
        self.write("readme.md", draft.replace("See `wide`.", "Requires `wide` and `tall`."))
        self.assertEqual(rows(branch), [])

    def test_member_lists_require_qualified_definitions_under_the_owner(self):
        source = "export const colors: {\n  blue: string;\n  green: string;\n};\n"
        manual = "# `paint.colors` (Object)\n\n- `paint.colors.blue`: Sky\n- `paint.colors.green`: Leaf\n"
        self.write("colors.d.ts", source)
        self.write("docs/api.md", manual)
        self.commit()
        self.write("colors.d.ts", source.replace("};", "  red: string;\n};"))
        row, = [r for r in self.view()["maintenance"]["items"] if r["action"] == "review_option_list"]
        self.assertEqual((row["line"], row["missing_keys"], row["status"]), (1, ["red"], "candidate"))
        for doc in (manual.replace("paint.colors.blue", "other.colors.blue"),
                    manual + "- `paint.colors.red`: Rose\n", "```\n" + manual + "```\n"):
            self.write("docs/api.md", doc)
            self.assertNotIn("review_option_list", str(self.view().get("maintenance")))

    def test_defaults_additions_follow_the_owner_and_existing_documented_keys(self):
        yaml = "width: 3\nheight: 2\n"
        path = "themes/paper/defaults.yml"
        self.write(path, yaml)
        self.write("docs/preview.png", b"image")
        self.write("docs/secrets.png", b"private")
        body = ("- **`width`**: Width\n- __`height`__：高度\n\n"
                "![Preview](preview.png)\n\n![Hidden](secrets.png)\n\n~~~yaml\nwidth: 3\n~~~\n")
        manual = "# paper\n\n" + body + "\n# other\n\n" + body
        self.write("docs/manual.md", manual)
        self.write("docs/changes.md", manual)
        self.write("docs/secrets.md", manual)
        self.write("docs/past.md", "# History\n\n" + manual.replace("# ", "## "))
        self.commit()

        def options():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_option_list"]

        self.write(path, yaml + "contrast: 1\nborder: false\npassword: omitted\n")
        row, = options()
        self.assertEqual((row["file"], row["line"], row["peer_lines"]), ("docs/manual.md", 1, [3, 4]))
        self.assertEqual(row["missing_keys"], ["border", "contrast"])
        self.assertEqual((row["asset_lines"], row["example_lines"]), ([6], [10]))
        self.assertNotIn("site_theme_line", row)
        self.write("docs/manual.md", manual.replace("# paper", "# paper\n\n- `border`: 说明"))
        self.assertEqual(options()[0]["missing_keys"], ["contrast"])
        self.write("docs/manual.md", manual.replace("# paper", "# paper\n\n- `border`: 说明\n- `contrast`: 说明"))
        self.assertFalse(options())
        self.write("docs/manual.md", manual)
        self.write(path, yaml)
        self.assertFalse(options())

    def test_defaults_skip_test_sources_and_nested_theme_names(self):
        body = "# paper\n\n- `one`: first\n- `two`: second\n"
        base = "one: true\ntwo: false\n"
        self.write("docs/options.md", body)
        self.write("tests/paper/defaults.yml", base)
        self.write("themes/paper/mkdocs_theme.yml", base)
        self.write("mkdocs.yml", "theme:\n  other:\n    name: paper\n")
        self.commit()
        self.write("tests/paper/defaults.yml", base + "extra: true\n")
        self.assertFalse(self.view().get("maintenance"))
        self.write("themes/paper/mkdocs_theme.yml", base + "third: false\n")
        row, = self.view()["maintenance"]["items"]
        self.assertEqual(row["missing_keys"], ["third"])
        self.assertNotIn("site_theme_line", row)
        self.write("mkdocs.yml", "theme:\n  name: paper\n")
        self.assertEqual(self.view()["maintenance"]["items"][0]["site_theme_line"], 1)

    def test_defaults_require_unique_section_and_small_verified_expansion(self):
        path = "themes/paper/defaults.yaml"
        base = "width: 5\nheight: 3\n"
        body = "# paper\n\n- `width`: w\n- `height`: h\n"
        self.write(path, base)
        self.write("a.md", body)
        self.commit()
        self.write(path, base + "contrast: 5\n")
        self.write("b.md", body)
        self.assertFalse(self.view().get("maintenance"))
        self.write("b.md", "# other\n")
        self.write("a.md", body.replace("height", "length"))
        self.assertFalse(self.view().get("maintenance"))
        self.write("a.md", body)
        self.write(path, base + "height: 1\ncontrast: 5\n")
        self.assertIn("manifest_unverified", self.view()["discovery_limits"])
        self.write(path, base + "".join(f"option_{i}: 5\n" for i in range(17)))
        self.assertIn("manifest_budget", self.view()["discovery_limits"])

    def test_behavior_chinese_prose_and_source_hunk_boundaries(self):
        self.write("ledger.py", "def run():\n    pass\n    sync()\n    pass\n")
        self.write("manual.md", "发票完成后才可以办理退款。\n")
        self.commit()
        self.write("ledger.py", "def run():\n    # 发票退款检查\n    sync()\n    核实发票退款()\n")
        self.assertFalse(self.view().get("maintenance"))
        self.write("ledger.py", "def run():\n    # 发票退款检查\n    核实发票退款()\n    sync()\n    pass\n")
        hit, = self.view()["maintenance"]["items"]
        self.assertEqual((hit["match"], hit["target_line"]), ("behavior", 2))

    def test_behavior_rejects_frequent_terms_and_caps_suggestions(self):
        self.write("orders.py", "pass\n")
        self.write("common.md", "\n\n".join(f"Validate invoice number {i}." for i in range(5)))
        self.commit()
        self.write("orders.py", "# Validate invoice number\nvalidate_invoice_number()\n")
        self.assertFalse(self.view().get("maintenance"))
        self.write("common.md", "Validate invoice number.")
        self.write("orders.py", "# Validate invoice number\nvalidate_invoice_number()\n" * 30)
        docs = self.view()
        self.assertIn("behavior_budget", docs["discovery_limits"])
        self.assertEqual(len(docs["maintenance"]["items"]), 1)

    def test_changed_module_entry_requires_same_package_and_removed_condition(self):
        old = '{"name":"@demo/pkg","exports":{".":{"require":"./main.cjs","import":"./main.mjs"}}}'
        new = '{"name":"@demo/pkg","type":"module","exports":{".":{"default":"./main.js"}}}'
        example = 'const { run } = require("@demo/pkg");\n'
        self.write("package.json", old)
        self.write("guide.md", example + "\n```js\n" + example + example.replace("pkg", "pkg/sub")
                   + "// " + example + "```\n")
        self.write("secrets.md", "```js\n" + example + "```\n")
        self.commit()
        for unrelated in (new.replace("pkg", "other"), new.replace("default", "require"),
                          new.replace("main.js", "main.cjs"), new.replace("module", "commonjs")):
            self.write("package.json", unrelated)
            self.assertFalse(self.view().get("maintenance"))
        self.write("package.json", new.replace('"type"', '"type":"commonjs","type"'))
        self.assertIn("manifest_unverified", self.view()["discovery_limits"])
        self.write("package.json", new)
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            row, = docs["maintenance"]["items"]
            self.assertEqual((row["file"], row["line"], row["match"]), ("guide.md", 4, "module_format"))
        self.assertFalse(self.graph()[0].deps)

    def test_history_evidence_remains_pageable_after_current_manual(self):
        self.write("api.py", "def run(timeout: int = 2): pass\n")
        self.write("CHANGELOG.md", "```python\n" + "run(timeout=2)\n" * 14 + "```\n")
        self.write("manual.md", "```python\nrun(timeout=2)\n```\n")
        self.commit()
        self.write("api.py", "def run(timeout: int = 3): pass\n")
        work = self.view()["maintenance"]
        self.assertEqual((work["priority_total"], work["total"]), (1, 15))
        self.assertEqual(work["items"][0]["file"], "manual.md")
        rows = work["items"] + self.view(offset=12)["maintenance"]["items"]
        self.assertEqual({r["line"] for r in rows if r["file"] == "CHANGELOG.md"}, set(range(2, 16)))

    def test_release_history_marks_only_unselected_uses_and_keeps_repairs(self):
        self.write("api.py", "def run(timeout: int = 2): pass\n")
        history = ["docs/change_log/index.md", "docs/change_log/release-2.2.md",
                   "docs/release-notes/v1.2.md", "CHANGE_LOG.md", "CHANGELOG.md"]
        current = ["docs/change_log/writing.md", "docs/release-2.2.md", "docs/changes/index.md",
                   "docs/change_log/release-next.md", "guide.md"]
        example = "```python\nrun(timeout=2)\n```\n"
        for path in history + current:
            self.write(path, example)
        self.commit()
        self.write("api.py", "def run(timeout: int = 3): pass\n")
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            work = docs["maintenance"]
            self.assertEqual(work["priority_total"], len(current))
            self.assertEqual([r.get("archive", False) for r in work["items"]], [False] * 5 + [True] * 5)
            self.assertEqual({r["file"] for r in work["items"] if r.get("archive")}, set(history))
        self.write(history[0], example + "\n[details](gone.md)\n")
        selected = self.view(history[0])["maintenance"]["items"]
        self.assertEqual(selected[0]["action"], "repair_reference")
        self.assertFalse(any(row.get("archive") for row in selected))

    def test_former_declaration_needs_exact_unresolved_reference_and_module(self):
        source = "src/widget/tools.py"
        self.write(source, "class Timer: pass\n\nasync def restart(): pass\n")
        self.write("src/other/tools.py", "class Timer: pass\n")
        link = "[`Timer`][widget.tools.Timer]"
        self.write("guide.md", f"# Guide\n\n{link}\n\n[Again][widget.tools.restart]\n")
        for page, text in {"wrong": link.lower(), "other": link.replace("widget.", "other."),
                           "short": "[Timer][Timer]", "defined": link + "\n\n[widget.tools.Timer]: /guide",
                           "CHANGELOG": link, "secrets": link, "legacy": "# History\n\n" + link}.items():
            self.write(page + ".md", text)
        self.commit()
        self.write(source, "class Watch: pass\n")
        data, summary = reports.context(self.root, ())
        self.assertIn("Git base line 1", summary)
        for docs in (data["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            hits = [r for r in docs["maintenance"]["items"] if r.get("match") == "former_declaration"]
            self.assertEqual([(r["file"], r["line"], r["target"], r["base_declaration_line"]) for r in hits],
                             [("guide.md", 3, source, 1), ("guide.md", 5, source, 3)])
            self.assertTrue(all("target_line" not in r for r in hits))
        self.write("guide.md", "[Watch][widget.tools.Watch]\n")
        self.assertNotIn("former_declaration", str(self.view().get("maintenance")))
        self.assertFalse(self.graph()[0].deps)

    def test_former_declaration_skips_ambiguous_source_roots(self):
        for source in ("widget/lib.py", "src/widget/lib.py"):
            self.write(source, "def fetch(): pass\n")
        self.write("manual.md", "[fetch][widget.lib.fetch]\n")
        self.commit()
        for source in ("widget/lib.py", "src/widget/lib.py"):
            self.write(source, "class Other: pass\n" if source.startswith("src/") else "# removed\n")
        docs = self.view()
        self.assertIn("declaration_unverified", docs["discovery_limits"])
        self.assertNotIn("former_declaration", str(docs.get("maintenance")))

    def test_former_declaration_ignores_signature_edit_and_limits_removals(self):
        source = "pkg/__init__.py"
        old = "def fetch(): pass\n" + "".join(f"def load{i}(): pass\n" for i in range(16))
        self.write(source, old)
        self.write("guide.md", "[fetch][pkg.fetch]\n")
        self.commit()
        self.write(source, old.replace("fetch()", "fetch(arg)"))
        self.assertNotIn("former_declaration", str(self.view().get("maintenance")))
        self.write(source, old.split("\n", 1)[1])
        hit, = [r for r in self.view()["maintenance"]["items"] if r.get("match") == "former_declaration"]
        self.assertEqual(hit["edited_name"], "pkg.fetch")
        self.write(source, "# package\n")
        for _ in range(2):
            docs = self.view()
            self.assertIn("declaration_budget", docs["discovery_limits"])
            self.assertNotIn("former_declaration", str(docs.get("maintenance")))

    def test_history_only_matches_are_labeled_and_searchable(self):
        self.write("api.py", "def run(timeout: int = 2): pass\n")
        self.write("docs/change_log/release-v2.1.md", "Use `timeout` here.\n")
        self.commit()
        self.write("api.py", "def run(timeout: int = 3): pass\n")
        data, summary = reports.context(self.root, ())
        row, = data["architecture"]["documents"]["maintenance"]["items"]
        self.assertTrue(row["archive"])
        self.assertIn("historical reference", summary)
        self.assertTrue(self.view(query="timeout")["occurrences"][0]["archive"])

    def test_delegated_navigation_requires_one_unambiguous_public_list(self):
        site = ("nav:\n  - home.md\n  - News: news.md\n  - Guides: guides/\n"
                "plugins:\n  - literate-nav:\n      nav_file: README.md\n")
        self.write("mkdocs.yml", site)
        for name in ("home", "news", "guides/a", "guides/b", "guides/secrets"):
            self.write(f"docs/{name}.md", "# Topic\n")
        index = "docs/guides/README.md"
        links = "# 阅读\n\n- [甲](a.md)\n- [乙](b.md)\n"
        self.write(index, links)
        self.commit()
        self.write("docs/guides/new.md", "# New\n")
        self.write("docs/guides/secrets.md", "# Changed\n")

        def gaps():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_site_navigation"]

        row, = gaps()
        self.assertEqual((row["index_file"], row["index_start"], row["index_end"], row["site_group"]),
                         (index, 3, 4, 4))
        for tail in ("- [甲](a.md)", "- [无](missing.md)", "- [私](secrets.md)",
                     "- [甲](a.md) [乙](b.md)", "- [外](../home.md)", "\n- [另](new.md)"):
            self.write(index, links + tail + "\n")
            self.assertFalse(gaps(), tail)
        self.write(index, links)
        self.write("mkdocs.yml", site.replace("README.md", "../README.md"))
        self.assertFalse(gaps())
        self.write("mkdocs.yml", site)
        self.assertEqual(len(gaps()), 1)
        self.write(index, links + "- [新增](new.md)\n")
        self.assertFalse(gaps())

    def test_tutorial_page_requires_two_peers_new_literal_and_unique_source(self):
        cfg = 'nav:\n  - "":\n      - a.md\n      - b.md\n      - stale.md\n'
        self.write("mkdocs.yml", cfg)
        for topic in ("a", "b"):
            self.write(f"samples/{topic}/first.py", "print(1)\n")
            self.write(f"docs/{topic}.md", "# Topic\n\n{* samples/" + topic + "/first.py *}\n")
        self.commit()
        for topic in ("next", "stale", "secret", "generated"):
            self.write(f"samples/{topic}/first.py", "print(2)\n")

        def hints(config):
            self.write("mkdocs.yml", config)
            return [r["candidate_page"] for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_tutorial_page"]

        new = cfg + "      - next.md\n"
        self.assertEqual(hints(new), ["docs/next.md"])
        for choice in ("secret.md", "generated.md", "https://example.org/next.md", "../next.md"):
            self.assertFalse(hints(cfg + "      - " + choice + "\n"))
        self.assertFalse(hints(new + "      - Alias: next.md\n"))
        self.assertFalse(hints(new + "plugins:\n  - gen-files:\n"))
        self.assertFalse(hints(new.replace("      - b.md\n", "")))
        self.write("samples/next/second.py", "print(3)\n")
        for topic in ("a", "b"):
            self.write(f"samples/{topic}/second.py", "print(2)\n")
            self.write(f"docs/{topic}.md", (self.root / f"docs/{topic}.md").read_text()
                       + "\n{* samples/" + topic + "/second.py *}\n")
        self.assertFalse(hints(new))

    def test_external_navigation_reviews_retained_pages_only_for_a_unique_switch(self):
        config = ("nav:\n  - Start: index.md\n  - Guide: guide.md\n  - Updates: release-notes.md\n"
                  "  - Keys: secrets.md\n  - FAQ: faq.md\n")
        self.write("mkdocs.yml", config)
        for page in ("index", "guide", "release-notes", "secrets", "faq"):
            self.write(f"docs/{page}.md", "# Page\n")
        self.commit()
        remote = "https://example.org/private-detail"
        changed = config.replace("release-notes.md", remote).replace("secrets.md", remote).replace("faq.md", remote)
        self.write("mkdocs.yml", changed)
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            hits = [(r["file"], r["target_line"]) for r in docs["maintenance"]["items"]
                    if r["action"] == "review_external_navigation"]
            self.assertEqual(hits, [("docs/release-notes.md", 4), ("docs/faq.md", 6)])
            self.assertNotIn("private-detail", str(docs))
            self.assertNotIn("secrets.md", str(docs["maintenance"]))
        self.assertNotIn("review_external_navigation", str(self.view("docs/guide.md")))
        for suffix in ("  - Updates: https://example.org/other\n", "  - Keep: release-notes.md#old\n"):
            self.write("mkdocs.yml", config.replace("release-notes.md", remote) + suffix)
            self.assertNotIn("review_external_navigation", str(self.view().get("maintenance")))
        self.write("mkdocs.yml", config.replace("release-notes.md", remote))
        (self.root / "docs/release-notes.md").rename(self.root / "CHANGELOG.md")
        self.assertNotIn("review_external_navigation", str(self.view().get("maintenance")))

    def test_external_navigation_does_not_match_ambiguous_old_labels_or_renames(self):
        nav = ("nav:\n  - Start: index.md\n  - Guide: guide.md\n  - Book: a.md\n"
               "  - Book: b.md\n  - Old: c.md\n")
        self.write("mkdocs.yml", nav)
        for name in ("index", "guide", "a", "b", "c"):
            self.write(f"docs/{name}.md", "# Topic\n")
        self.commit()
        self.write("mkdocs.yml", nav.split("  - Book")[0] +
                   "  - Book: https://example.org/\n  - New: https://example.org/new\n")
        self.assertNotIn("review_external_navigation", str(self.view().get("maintenance")))

    def test_site_navigation_only_flags_new_pages_and_rechecks_config_without_cache(self):
        config = "site_name: Local\ndocs_dir: pages\nnav:\n  - 中文指南:\n    - One: a.md\n    - './b.md'\n"
        self.write("mkdocs.yml", config)
        for name in ("a", "b", "old"):
            self.write("pages/" + name + ".md", "# Title\n")
        self.commit()
        self.write("pages/old.md", "# Edited\n")
        for name in ("pages/new", "pages/secrets", "pages/CHANGELOG", "docs/other"):
            self.write(name + ".md", "# New\n")
        first = self.view()
        self.assertEqual(first["site_navigation"], {"file": "mkdocs.yml", "line": 3, "end": 6})
        self.assertEqual(first["maintenance"]["items"], [
            {"file": "pages/new.md", "line": 1, "action": "review_site_navigation",
             "site_group": 4, "touches_edit": True}])
        self.assertNotIn("site_navigation", self.view("pages/old.md"))
        self.assertNotIn("site_navigation", self.view(query="New"))
        self.write("mkdocs.yml", config + "    - New: new.md\n")
        self.assertNotIn("site_navigation", self.view())
        self.write("mkdocs.yml", config)
        self.assertIn("site_navigation", self.view())

    def test_site_navigation_does_not_choose_between_duplicate_destinations(self):
        self.write("mkdocs.yml", "nav:\n  - Guides:\n    - a.md\n    - b.md\n    - c.md\n  - Other:\n    - a.md\n")
        for key in "abc":
            self.write(f"docs/{key}.md", "# Existing\n")
        self.commit()
        self.write("docs/new.md", "# New\n")
        item, = self.view()["maintenance"]["items"]
        self.assertEqual(item["site_group"], 1)

    def test_site_navigation_skips_ambiguous_configuration_and_limits_scope(self):
        config = "nav:\n  - a.md\n  - b.md\n"
        self.write("mkdocs.yml", config)
        self.write("docs/a.md", "# A\n")
        self.write("docs/b.md", "# B\n")
        self.commit()
        self.write("docs/new.md", "# New\n")
        for extra in ("not_in_nav: new.md\n", "docs_dir: ../docs\n", "nav: []\n",
                      "INHERIT: parent.yml\n", "draft_docs: new.md\n", "  - *unknown\n"):
            self.write("mkdocs.yml", config + extra)
            self.assertNotIn("site_navigation", self.view(), extra)
        self.write("mkdocs.yml", config)
        for i in range(13):
            self.write(f"docs/topic-{i}.md", "# Next\n")
        work = self.view()["maintenance"]
        self.assertEqual((work["total"], work["priority_total"]), (14, 14))
        rows = work["items"] + self.view(offset=12)["maintenance"]["items"]
        self.assertEqual(len({r["file"] for r in rows}), 14)
        self.assertTrue(all(r["site_group"] == 1 for r in rows))
        for i in range(13, 33):
            self.write(f"docs/topic-{i}.md", "# More\n")
        limited = self.view()
        self.assertIn("site_navigation_unverified", limited["discovery_limits"])
        self.assertNotIn("site_navigation", limited)

    def test_environment_read_tracks_literal_reads_not_writes_defaults_or_moves(self):
        old = ('import os\nmode = os.getenv("APP_MODE", "OTHER_MODE")\n'
               'a = os.environ.get("LOG_LEVEL")\nb = os.environ["MAIL_PORT"]\n'
               'os.environ["WRITE_ONLY"] = "x"\n# os.getenv("COMMENT")\n'
               'msg = \'os.getenv("MESSAGE")\'\nvalue = os.getenv(key)\n')
        self.write("config.py", 'import os\nflag = os.getenv("OTHER_MODE")\n')
        self.write("reader.py", old)
        self.write("moved.py", "import os\n")
        self.write("guide.md", "# 配置\n\n## `APP_MODE`\n\n## LOG_LEVEL\n\n## MAIL_PORT\n\n"
                   "## OTHER_MODE\n## WRITE_ONLY\n## COMMENT\n## MESSAGE\n## MAIL_PORT_EXTRA\n")
        for name in ("secrets", "CHANGELOG", "old"):
            self.write(name + ".md", ("# History\n" if name == "old" else "") + "## APP_MODE\n")
        self.commit()

        def hits():
            return [(r["file"], r["line"], r["edited_name"])
                    for r in self.view().get("maintenance", {}).get("items", [])
                    if r.get("match") == "environment_read"]

        self.write("config.py", "import os\n")
        self.assertIn("private_source", self.view()["discovery_limits"])
        self.write("reader.py", old.replace("OTHER_MODE", "FALLBACK"))
        self.assertEqual(hits(), [])
        self.write("reader.py", "import os\n")
        self.write("moved.py", 'import os\nvalue = os.getenv("LOG_LEVEL")\n')
        self.assertEqual(hits(), [("guide.md", 3, "APP_MODE"), ("guide.md", 7, "MAIL_PORT")])
        self.assertEqual(hits(), [("guide.md", 3, "APP_MODE"), ("guide.md", 7, "MAIL_PORT")])
        self.write("moved.py", 'import os\nvalue = os.getenv("MAIL_PORT")\n')
        self.assertEqual(hits(), [("guide.md", 3, "APP_MODE"), ("guide.md", 5, "LOG_LEVEL")])

    def test_environment_budget_discloses_incomplete_review(self):
        self.write("reader.py", "import os\n" + "".join(f'os.getenv("NAME_{i}")\n' for i in range(17)))
        self.write("guide.md", "# NAME_0\n")
        self.commit()
        self.write("reader.py", "import os\n")
        docs = self.view()
        self.assertIn("withdrawn_budget", docs["discovery_limits"])
        self.assertFalse(any(r.get("match") == "environment_read"
                             for r in docs.get("maintenance", {}).get("items", [])))

    def test_withdrawn_sentence_requires_a_public_docstring_and_current_prose(self):
        sentence = "Use `Parcel` only when `Route` has an assigned destination."
        other = "Use `Track` only when `Route` has an assigned destination."
        old = 'class Dispatch:\n    def send(self):\n        """' + sentence + '"""\n'
        self.write("dispatch.py", old + 'NOTE = "' + other + '"\n')
        self.write("manual.md", "# Shipping\n\n" + sentence.replace(" when", "\nwhen"))
        for name, body in {"notes": other, "history": "# History\n\n" + sentence,
                           "example": "# Examples\n\n" + sentence, "secrets": sentence,
                           "fixed": sentence.replace("only", "except"), "literal": "```\n" + sentence + "\n```"}.items():
            self.write(name + ".md", body)
        self.commit()

        def hits():
            return [(r["file"], r["line"], r["edited_name"])
                    for r in self.view().get("maintenance", {}).get("items", [])
                    if r.get("match") == "withdrawn_sentence"]

        self.write("dispatch.py", old.replace("send", "receive"))
        self.assertEqual(hits(), [])
        self.write("dispatch.py", old.replace("only", "except"))
        self.assertEqual(hits(), [("manual.md", 3, "Dispatch.send")])
        self.write("manual.md", sentence.replace("only", "except"))
        self.assertEqual(hits(), [])

    def test_removed_docstrings_do_not_displace_interface_changes(self):
        for i in range(4):
            self.write(f"api{i}.py", 'def send():\n    """Send `Parcel` along the chosen `Route`."""\n')
        self.write("dispatch.py", "def send(): pass\n")
        self.write("guide.md", "# ::: dispatch.send\n")
        self.commit()
        for i in range(4):
            self.write(f"api{i}.py", "def send(): pass\n")
        self.write("dispatch.py", 'def send(): pass\nclass Sender:\n    """Like send()."""\n')
        docs = self.view()
        self.assertIn("withdrawn_budget", docs["discovery_limits"])
        self.assertIn("api_neighbor", [r.get("match") for r in docs["maintenance"]["items"]])

    def test_withdrawn_chinese_sentence_survives_different_preamble(self):
        claim = "只有 `Parcel` 处于待发货状态时，才能通过 `Route` 更改配送方式。"
        self.write("orders.py", 'def send():\n    """配送。' + claim + '"""\n')
        self.write("manual.md", "更改订单。" + claim)
        self.commit()
        self.write("orders.py", "def send():\n    pass\n")
        self.assertIn("withdrawn_sentence", [r.get("match") for r in self.view()["maintenance"]["items"]])

    def test_config_growth_keeps_the_full_parent_and_excludes_unrelated_examples(self):
        self.write("build.py", "def check(config):\n    pass\n")
        example = "# routing\n\n```yaml\nrouting:\n  paths:\n    local: yes\n    external: no\n```\n"
        items = "\n- `routing.paths.local`\n- `routing.paths.external`\n"
        self.write("manual.md", example + items)
        self.write("other.md", example.replace("paths:", "pages:") + items.replace(".paths.", ".pages."))
        self.write("history.md", "# History\n\n" + example.replace("# routing", "## routing") + items)
        self.write("secrets.md", example + items)
        self.write("incidental.md", "# routing\n" + items.replace("- ", "- See "))
        self.write("flat.md", "# routing\n\n```yaml\nrouting:\n  local: yes\n  external: no\n```\n")
        self.write("broken.md", example.replace("    external", "   external"))
        self.write("literal.md", example.replace("  paths:", "  script: |\n    paths:"))
        self.write("current.md", example.replace("    external", "    remote: warn\n    external") +
                   items + "- `routing.paths.remote`\n")
        self.commit()
        self.write("build.py", "def check(config):\n    mode = config.routing.paths.remote\n")
        for data in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            rows = [r for r in data.get("maintenance", {}).get("items", []) if r["action"] == "review_addition"]
            self.assertEqual({(r["file"], r["line"], r["match"]) for r in rows},
                             {("manual.md", 5, "config_example"), ("manual.md", 10, "config_list")})
            self.assertEqual({r["edited_name"] for r in rows}, {"routing.paths.remote"})
        self.assertFalse(self.graph()[0].deps)
        self.write("build.py", "def check(config):\n    # mode = config.routing.paths.remote\n    pass\n")
        self.assertFalse(self.view().get("maintenance"))

    def test_config_neighbor_needs_the_same_source_order_and_absent_heading(self):
        old = "a = config.get('left_key')\nb = config.get('right_key')\n"
        self.write("opts.py", old)
        self.write("guide.md", "## left_key\n\nOne.\n\n## right_key\n")
        self.write("wrong.md", "## right_key\n\n## left_key\n")
        self.write("current.md", "# new_key\n\n## left_key\n\n## right_key\n")
        self.commit()
        self.write("opts.py", old.replace("b =", "c = config.get('new_key')\nb ="))
        row, = [r for r in self.view()["maintenance"]["items"] if r["action"] == "review_addition"]
        self.assertEqual((row["file"], row["line"], row["edited_name"]), ("guide.md", 1, "new_key"))

    def test_registry_cache_checks_both_versions_and_rebinds_docs(self):
        table = 'MODES = {"plain": Plain, "quick": Quick%s}\n'
        self.write("modes.py", table % "")
        self.write("guide.md", "Use `plain` or `quick`.\n")
        self.commit()
        self.write("modes.py", table % ', "long": Long')

        def labels():
            rows = self.view("modes.py").get("maintenance", {}).get("items", ())
            return [r["edited_name"] for r in rows if r["action"] == "review_addition"]

        self.assertEqual(labels(), ["long"])
        self.write("guide.md", "Use `plain` or `quick` or `long`.\n")
        self.assertFalse(labels())
        self.write("modes.py", table % ', "short": Short')
        self.assertEqual(labels(), ["short"])
        self.write("modes.py", table % ', "long": Long')
        self.commit()
        self.write("modes.py", table % ', "short": Short')
        self.assertFalse(labels())

    def test_project_requirement_tracks_each_static_range_and_ignores_conditional_names(self):
        if sys.version_info < (3, 11):
            self.skipTest("requires tomllib")
        metadata = ("[project]\nname='sample'\ndependencies=[\n"
                    " 'db_driver>=2.1,<3.0',\n 'client>=1.1',\n 'other>=1.1',\n"
                    " \"other>=1.1; python_version<'3.11'\",\n 'plugin>=1.1; os_name==\"nt\"',\n]\n")
        self.write("pyproject.toml", metadata)
        self.write("README.md", "Requires DB-Driver >=2.1,<3.0 and Client 1.1+ and Other 1.1+ and Plugin 1.1+.\n")
        self.write("docs/index.md", "Needs Client 1.1+.\n")
        self.commit()

        def rows():
            return sorted((r["file"], r["edited_name"], r["target"], r["target_line"], r["required_range"])
                          for r in self.view().get("maintenance", {}).get("items", [])
                          if r["action"] == "review_setup_requirement")

        changed = metadata.replace("<3.0", "<2.9").replace(">=1.1", ">=1.2")
        self.write("pyproject.toml", changed)
        self.assertEqual(rows(), [("README.md", "Client", "pyproject.toml", 5, ">=1.2"),
                                  ("README.md", "DB-Driver", "pyproject.toml", 4, ">=2.1,<2.9"),
                                  ("docs/index.md", "Client", "pyproject.toml", 5, ">=1.2")])
        _, text = reports.context(self.root, ())
        self.assertIn("DB-Driver >=2.1,<3.0 against >=2.1,<2.9", text)
        self.write("README.md", "Requires DB-Driver >=2.1.0, <2.9.0 and Client 1.2+.\n")
        self.write("pyproject.toml", changed + "[tool.demo]\nexample='client>=1.2'\n")
        self.assertEqual(rows(), [("docs/index.md", "Client", "pyproject.toml", None, ">=1.2")])
        self.write("docs/index.md", "Needs Client >=1.2.\n")
        self.assertFalse(rows())

    def test_project_requirement_list_uses_series_intersection_and_current_sections(self):
        if sys.version_info < (3, 11):
            self.skipTest("requires tomllib")
        metadata = "[project]\nname='sample'\ndependencies=['spin>=1.0,<4.0']\n"
        self.write("pyproject.toml", metadata)
        self.write("README.md", "# Requirements\n\n* Spin (1.0, 2.1, 2.9, 3.0, 3.1)\n"
                   "* Spin 1.0, 2.1 on Windows\n\n# History\n\n## Requirements\n\n* Spin 1.0, 3.1\n"
                   "\n# Examples\n\n## Dependencies\n\n* Spin 1.0, 3.1\n")
        self.commit()
        self.write("pyproject.toml", metadata.replace("1.0,<4.0", "2.1.3,<3.0.2"))
        row, = [r for r in self.view()["maintenance"]["items"] if r["action"] == "review_setup_requirement"]
        self.assertEqual((row["line"], row["excluded_versions"]), (3, ["1.0", "3.1"]))

    def test_setup_requirement_checks_each_bound_without_evaluating_code(self):
        base = ("from setuptools import setup\n"
                "setup(name='demo', python_requires='>=3.9', install_requires=['widget>=2.0.0'])\n"
                "raise RuntimeError('static only')\n")
        line = "Requires Python 3.9+ and Widget 2.0+.\n"
        self.write("setup.py", base)
        self.write("README.md", line + "\nPreviously Widget 2.0+.\n\n```\n" + line + "```\n")
        self.write("docs/history.md", line)
        self.commit()

        def rows():
            return [r for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_setup_requirement"]

        changed = base.replace("3.9", "3.10").replace("2.0.0", "2.1.0,<3.0")
        self.write("setup.py", changed)
        self.assertEqual([(r["line"], r["edited_name"], r["required_range"]) for r in rows()],
                         [(1, "Python", ">=3.10"), (1, "Widget", ">=2.1.0,<3.0")])
        self.write("README.md", "Requires Python 3.10+ and Widget 2.1+.\n")
        self.assertEqual([r["edited_name"] for r in rows()], ["Widget"])
        self.write("README.md", "Requires Python 3.10+ and Widget >=2.1,<3.0.\n")
        self.assertFalse(rows())
        self.write("README.md", "Requires Widget 2.0+.\n")
        self.write("setup.py", changed.replace("['widget>=2.1.0,<3.0']", "get_deps()"))
        self.assertFalse(rows())
        self.assertIn("manifest_dependencies_unavailable", self.view()["discovery_limits"])

    def test_static_setup_expansion_checks_real_restrictions_without_running_setup(self):
        source = ("import setuptools as st\nraise RuntimeError('must not run')\n"
                  "st.setup(name='lib', extras_require={'one': 'x', 'two': ['y']})\n")
        self.write("setup.py", source)
        items = "# Dependencies\n\n- `x` with `lib[one]`\n- `y` with `lib[two]`\n"
        self.write("guide.md", items)
        self.write("CHANGELOG.md", items)
        self.write("use.md", "# Notes\n\nAt present,\nMIDI files are not yet supported.\n")
        self.write("使用.md", "当前暂不支持 MIDI。\n")
        self.write("ignore.md", "MIDI is supported. Other formats are not supported.\n\n"
                   "MiniMIDI is unsupported.\n\n~~~txt\nMIDI is unsupported.\n~~~\n\n"
                   "[MIDI is unsupported](https://example.org)\n\n# History\n\nMIDI is unsupported.\n")
        self.write("secrets.md", "MIDI is unsupported.\n")
        self.commit()
        self.write("setup.py", source.replace("})", ", 'midi': 'codec'})"))
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            rows = docs["maintenance"]["items"]
            self.assertCountEqual([(r["file"], r["line"], r["match"]) for r in rows],
                                  [("guide.md", 4, "optional_group"), ("use.md", 4, "support_statement"),
                                   ("使用.md", 1, "support_statement")])
            self.assertTrue(all(r["edited_name"] == "lib[midi]" for r in rows))
        self.write("guide.md", items + "- `codec` with `lib[midi]`\n")
        self.write("use.md", "MIDI requires the optional codec.\n")
        self.write("使用.md", "使用 MIDI 需要可选组件。\n")
        self.assertNotIn("maintenance", self.view("setup.py"))

    def test_toml_only_addition_finds_obsolete_limit_without_list(self):
        if sys.version_info < (3, 11):
            self.skipTest("requires standard TOML support")
        old = '[project]\nname="lib"\n[project.optional-dependencies]\na=["one"]\nb=["two"]\n'
        self.write("pyproject.toml", old)
        self.write("faq.md", "We do not support MIDI.\n")
        self.commit()
        self.write("pyproject.toml", old + 'midi=["codec"]\n')
        row, = self.view()["maintenance"]["items"]
        self.assertEqual((row["match"], row["edited_name"]), ("support_statement", "lib[midi]"))

    def test_setup_with_tool_only_toml_and_competing_project_metadata(self):
        if sys.version_info < (3, 11):
            self.skipTest("requires standard TOML support")
        setup = "from setuptools import setup\nsetup(name='lib', extras_require={'one':'x','two':'y'})\n"
        self.write("setup.py", setup)
        self.write("pyproject.toml", "[tool.check]\nstrict=false\n")
        self.write("guide.md", "MIDI is unsupported.\n")
        self.commit()
        self.write("setup.py", setup.replace("})", ", 'midi':'codec'})"))
        self.write("pyproject.toml", "[tool.check]\nstrict=true\n")
        self.assertEqual(self.view()["maintenance"]["items"][0]["match"], "support_statement")
        self.write("pyproject.toml", "[project]\nname='other'\n")
        docs = self.view()
        self.assertIn("setup_comparison_skipped", docs["discovery_limits"])
        self.assertNotIn("support_statement", str(docs.get("maintenance")))

    def test_setup_rejects_dynamic_or_ambiguous_groups(self):
        source = "from setuptools import setup\nsetup(name='lib', extras_require={'one':'x','two':'y'})\n"
        self.write("setup.py", source)
        self.write("notes.md", "MIDI is not supported.\n")
        self.commit()
        for entry in ("'midi':load()", "'midi':'z','midi':'w'", "**extras", "'midi':"):
            self.write("setup.py", source.replace("})", ", " + entry + "})"))
            docs = self.view()
            self.assertIn("manifest_unverified", docs["discovery_limits"])
            self.assertNotIn("support_statement", str(docs.get("maintenance")))
        self.write("setup.py", source.replace("'two'", "'midi'"))
        self.assertNotIn("maintenance", self.view())

    def test_optional_group_needs_two_distinct_list_entries_and_disappears_after_update(self):
        if sys.version_info < (3, 11):
            self.skipTest("extra comparison uses standard TOML support")
        old = '[project]\nname="lib"\n[project.optional-dependencies]\na=["one"]\nb=["two"]\n'
        self.write("pyproject.toml", old)
        items = "# Dependencies\n\n- `one` with `lib[a]`\n- `two` with `lib[b]`\n"
        self.write("guide.md", items)
        self.write("other.md", items.replace("lib[", "other["))
        self.write("single.md", items.replace("\n- `two`", " and `two`"))
        self.write("config/guide.md", items)
        self.commit()
        self.write("pyproject.toml", old.replace('b=["two"]', 'c=["three"]'))
        self.assertNotIn("maintenance", self.view())
        self.write("pyproject.toml", old + 'c=["three"]\n')
        row, = self.view()["maintenance"]["items"]
        self.assertEqual((row["file"], row["line"], row["edited_name"]), ("guide.md", 4, "lib[c]"))
        self.write("guide.md", items + "- `three` with `lib[c]`\n")
        self.assertNotIn("maintenance", self.view("pyproject.toml"))

    def test_addition_budget_is_visible_and_skips_protected_paths(self):
        for i in range(5):
            self.write(f"api{i}.py", "pass\n")
        self.write("guide.md", "# Guide\n")
        self.write("config/api.py", "pass\n")
        self.commit()
        self.write("config/api.py", "class Example: pass\n")
        for i in range(4):
            self.write(f"api{i}.py", "class Example: pass\n")
        self.assertEqual(self.view()["discovery_limits"], ["private_source"])
        self.write("api4.py", "class Example: pass\n")
        data, text = reports.context(self.root, [])
        self.assertIn("addition_budget", data["architecture"]["documents"]["discovery_limits"])
        self.assertIn("Some new interfaces", text)

    def test_additions_require_corresponding_api_or_multiple_registry_peers(self):
        source = ('def schedule(): pass\n\nHANDLERS = {"json": Json, "text": Text}\n')
        self.write("pkg/api.py", source)
        self.write("guide.md", "# ::: pkg.api.schedule\n\n支持 `json` 和 `text`。\n\n只支持 `text`。\n")
        self.write("wrong.md", "# ::: other.api.schedule\n\nUse `json` with `textual`.\n")
        self.write("secrets.md", "# ::: pkg.api.schedule\n\nUse `json` and `text`.\n")
        self.write("old.md", "# History\n\n## ::: pkg.api.schedule\n\nUse `json` and `text`.\n")
        self.write("current.md", "Use `json` and `text` or `csv`.\n")
        self.commit()
        added = source.replace('Text}', 'Text, "csv": Csv}') + '\nclass Queue:\n    """Use schedule() to enqueue."""\n'
        self.write("pkg/api.py", added)
        for data in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            rows = [r for r in data["maintenance"]["items"] if r["action"] == "review_addition"]
            self.assertEqual({(r["file"], r["line"], r["edited_name"]) for r in rows},
                             {("guide.md", 1, "pkg.api.Queue"), ("guide.md", 3, "csv")})
            self.assertTrue(all("target" not in r for r in rows))
        self.assertFalse(self.graph()[0].deps)
        self.write("guide.md", "# ::: pkg.api.schedule\n\n支持 `json`、`text`、`csv`。\n\n# ::: pkg.api.Queue\n")
        self.assertFalse(any(r["action"] == "review_addition" for r in self.view().get("maintenance", {}).get("items", ())))
        self.write("pkg/api.py", source + '\nclass Queue:\n    """Unrelated class."""\n')
        self.write("guide.md", "# ::: pkg.api.schedule\n")
        self.assertFalse(any(r["action"] == "review_addition" for r in self.view().get("maintenance", {}).get("items", ())))

    def test_dependency_removal_requires_a_current_public_list_and_matching_project(self):
        if sys.version_info < (3, 11):
            self.skipTest('dependency comparison uses standard TOML support')
        src = '[project]\nname="demo"\ndependencies=["Ab_C.d[extra]>=1", "kept>=1"]\n'
        self.write("pyproject.toml", src)
        self.write("guide.md", "# 依赖项\n\n- `ab-c-d` 负责处理文本。\n- `kept`\n- `ab-c-d-extra`\n"
                               "- `other` also references `ab-c-d`.\n\n# Usage\n\n- `ab-c-d`\n")
        for name in ("secrets.md", "config/README.md"):
            self.write(name, "# Dependencies\n\n* `ab-c-d`\n")
        for title in ("Examples", "History"):
            self.write(title + ".md", "# " + title + "\n\n## Dependencies\n\n* `ab-c-d`\n")
        self.commit()
        for after in (src.replace("Ab_C.d[extra]>=1", "ab-c-d>=2"), src.replace("demo", "other"),
                      src.replace("[project]", "[tool.test]"), "[project]\nname='demo'\ndependencies=[",
                      "[project]\nname='demo'\ndynamic=['dependencies']"):
            self.write("pyproject.toml", after)
            self.assertNotIn("maintenance", self.view())
        self.assertIn("manifest_dependencies_unavailable", self.view()["discovery_limits"])
        for invalid in (b"[project]\nname = ", b"X" * (256 * 1024 + 1), b"\xff"):
            self.write("pyproject.toml", invalid)
            docs = self.view()
            self.assertIn("manifest_unverified", docs["discovery_limits"])
            self.assertNotIn("maintenance", docs)
        self.write("pyproject.toml", src.replace("Ab_C.d[extra]>=1", "kept").replace("demo", "other"))
        self.assertNotIn("maintenance", self.view())
        self.write("pyproject.toml", src.replace('"Ab_C.d[extra]>=1", ', ''))
        data, summary = reports.context(self.root, [])
        row, = data["architecture"]["documents"]["maintenance"]["items"]
        self.assertEqual((row["file"], row["line"], row["match"]), ("guide.md", 3, "removed_dependency"))
        self.assertIn("removed direct dependency", summary)
        self.assertFalse(self.graph()[0].deps)
        self.commit()
        self.assertNotIn("maintenance", self.view())
        historical = self.check(scope="changed", base="HEAD~1")["architecture"]["documents"]
        self.assertEqual(historical["maintenance"]["items"], [row])

    def test_install_pin_distinguishes_output_context_and_api(self):
        command = "```sh\n$ python -m pip install widget==2.4.1 tools==1.0.0\n```\n"
        self.write("setup.md", command)
        self.write("usage.md", "Use `widget` at `2.4.1`.\n\nCall `widget.load()`.\n\n"
                   "```console\nwidget==2.4.1\nother==2.4.1\n```\n\n"
                   "## History\n\nUse `widget` at `2.4.1`.\n")
        self.write("other.md", "Use `widget` with `tools` at `2.4.1`.\n\n```sh\nother==2.4.1\nwidget==2.4.10\n"
                   "widget==2.4.1-rc\nmywidget==2.4.1\n```\n")
        for p in ("history.md", "tests/case.md", "secrets.md"):
            self.write(p, "Use `widget` at `2.4.1`.\n")
        self.commit()
        self.write("setup.md", command.replace("2.4.1", "3.0.0"))
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            rows = [r for r in docs["maintenance"]["items"] if r.get("match", "").startswith("package_")]
            self.assertEqual([(r["file"], r["line"], r["match"]) for r in rows], [
                ("usage.md", 6, "package_version"), ("usage.md", 1, "package_context"),
                ("usage.md", 3, "package_api")])
            self.assertTrue(all((r["target"], r["target_line"]) == ("setup.md", 2) for r in rows))
            self.assertEqual(rows[0]["unit_lines"], [5, 8])
        self.assertNotIn("package_version", str(self.view("other.md")))

    def test_inline_install_pin_needs_visible_command_and_matching_tool(self):
        source = "Install `npm install widget@2.4.1`.\n"
        self.write("install.md", source)
        self.write("usage.md", "Run `npm install widget@2.4.1`.\n")
        self.write("other.md", "`widget`\n\n```sh\ncargo add widget@2.4.1\n```\n")
        self.commit()
        self.write("install.md", source.replace("2.4.1", "3.0.0"))
        rows = self.view()["maintenance"]["items"]
        self.assertEqual([(r["file"], r["line"]) for r in rows if r.get("match") == "package_version"],
                         [("usage.md", 1)])
        self.write("install.md", "## History\n\n" + source)
        self.commit()
        self.write("install.md", "## History\n\n" + source.replace("2.4.1", "3.0.0"))
        self.assertNotIn("package_version", str(self.view()))

    def test_install_pin_shares_read_budget_and_pages_without_duplicates(self):
        cmd = "```sh\npip install widget==2.4.1\n```\n"
        self.write("install.md", cmd)
        for i in range(75):
            self.write(f"doc{i:02d}.md", "`widget`\n\n```console\nwidget==2.4.1\n```\n")
        self.commit()
        self.write("install.md", cmd.replace("2.4.1", "3.0.0"))
        docs = self.view()
        self.assertIn("example_budget", docs["discovery_limits"])
        self.assertEqual(docs["maintenance"]["total"], 64)
        rows = docs["maintenance"]["items"][:]
        for at in range(12, 64, 12):
            rows.extend(self.view(offset=at)["maintenance"]["items"])
        self.assertEqual(len(rows), 64)
        self.assertEqual(len({r["file"] for r in rows}), 64)

    def test_install_pin_skips_unverified_or_ambiguous_commands(self):
        cmd = "npm install widget@2.4.1 tools@1.0.0"
        body = "```sh\n" + cmd + "\n```\n"
        for p in ("one.md", "two.md"):
            self.write(p, body)
        self.write("usage.md", "Use `widget` at `2.4.1`.\n")
        self.commit()
        for replacement in ("tools@3.0.0", "widget@^3.0.0", "widget@3.0.0 tools@1.0.1"):
            self.write("one.md", body.replace("widget@2.4.1", replacement))
            self.assertNotIn("package_context", str(self.view()))
        for p in ("one.md", "two.md"):
            self.write(p, body.replace("2.4.1", "3.0.0"))
        self.assertNotIn("package_context", str(self.view()))
        self.write("two.md", body)
        self.assertIn("package_context", str(self.view()))

    def test_mixed_revision_ranks_untouched_occurrences_before_edited_names(self):
        source = "def make(\n): pass\n"
        self.write("api.py", source)
        prose = "Try `theme`.\n\nKeep `theme`.\n\n"
        example = "```python\nmake(theme=0)\nmake(theme=1)\n```\n"
        self.write("guide.md", prose + example)
        self.commit()
        self.write("api.py", source.replace("(\n", "(\n    theme: int = 2,\n"))
        self.write("guide.md", (prose + example).replace("Try", "Select").replace("theme=0", "theme=2"))
        data, summary = reports.context(self.root, ())
        for docs in (data["architecture"]["documents"], self.check(scope="changed")["architecture"]["documents"]):
            work = docs["maintenance"]
            self.assertEqual((work["priority_total"], work["total"], work["edited_name_only_total"]), (2, 4, 2))
            self.assertEqual([r["line"] for r in work["items"]], [3, 7, 1, 6])
            self.assertEqual([r["line"] for r in work["items"] if r.get("edited_name_only")], [1, 6])
        self.assertIn("doc_offset=2", summary)
        self.assertNotIn("guide.md:6 ", summary)
        _, rest = reports.context(self.root, (), doc_offset=2)
        self.assertIn("[rewritten line]", rest)
        self.commit()
        old = self.check(scope="changed", base="HEAD~1")["architecture"]["documents"]["maintenance"]
        self.assertEqual(old["edited_name_only_total"], 2)

    def test_removed_or_deprecated_option_stays_visible_on_rewritten_lines(self):
        self.write("api.py", "def make(\n    retries: int = 0,\n): pass\n")
        self.write("guide.md", "```python\nmake(retries=0, mode=1)\n```\n")
        self.commit()
        self.write("api.py", "def make(\n    other: int = 0,\n):\n    warn(\"'mode' is deprecated\")\n")
        self.write("guide.md", "```python\nmake(retries=2, mode=2, other=3)\n```\n")
        work = self.view()["maintenance"]
        self.assertEqual([v["edited_name"] for v in work["items"][:work["priority_total"]]], ["retries", "mode"])
        self.assertTrue(work["items"][-1]["edited_name_only"])

    def test_missing_path_on_another_page_uses_only_spare_history_capacity(self):
        old = "See [manual](../generated).\n"
        self.write("docs/a.md", old)
        for i in range(4):
            self.write(f"docs/z{i}.md", f"![Image](image{i}.png)\n")
        self.commit()
        self.write("docs/a.md", "Notice\n\n" + old + "\n[New](new.md)\n")
        for count in range(1, 5):
            self.write(f"docs/z{count-1}.md", "Revised.\n")
            work = self.view()["maintenance"]
            self.assertEqual(sum(r["action"] == "review_removed_references" for r in work["items"]), count)
            self.assertEqual(work.get("base_missing_total", 0), int(count < 4))
            self.assertTrue(all(r.get("target") != "generated" for r in work["items"][:count]))
            self.assertTrue(any(r.get("target") == "docs/new.md" for r in work["items"][:work["priority_total"]]))
        self.assertEqual(work["priority_total"], 6)

    def test_baseline_anchors_keep_new_and_lost_destinations_ahead_of_old_gaps(self):
        self.write("page.md", "# Notes\n\n[Self](#missing)\n\n## Removed\n")
        self.write("incoming.md", "[Old](page.md#absent) [Lost](page.md#removed)\n")
        self.write("other.md", "[Old](page.md#absent)\n")
        self.commit()
        self.write("page.md", "# Notes\n\n[Self](#missing)\n\n## Current\n")
        self.write("new.md", "[New](page.md#absent)\n")
        self.write("other.md", "[New](page.md#unknown)\n")
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            work = docs["maintenance"]
            self.assertEqual((work["total"], work["priority_total"], work["base_missing_anchor_total"]), (5, 3, 2))
            first, rest = work["items"][:3], work["items"][3:]
            self.assertEqual({r["file"] for r in first}, {"new.md", "incoming.md", "other.md"})
            self.assertEqual([r["base_target_line"] for r in first if "base_target_line" in r], [5])
            self.assertEqual({r["file"] for r in rest if r.get("base_missing_anchor")}, {"page.md", "incoming.md"})
        scoped = self.view("page.md")["maintenance"]["items"]
        self.assertFalse(any(r.get("base_missing_anchor") for r in scoped if r["file"] == "new.md"))

    def test_unresolved_label_needs_the_same_untouched_line_and_prior_role(self):
        old = "[Old][unknown]\n\n[Was valid][known]\n\n[Original][other]\n\n[known]: form.pdf\n"
        self.write("guide.md", old)
        self.write("form.pdf", b"form")
        self.commit()
        self.write("guide.md", "Introduction\n\n[Old][unknown]\n\n[Was valid][known]\n\n[Original][changed]\n")
        work = self.view()["maintenance"]
        self.assertEqual(work["base_missing_definition_total"], 1)
        self.assertEqual([r["line"] for r in work["items"] if r.get("base_missing_definition")], [3])
        first = work["items"][:work["priority_total"]]
        self.assertEqual({r["line"] for r in first if r.get("status") == "missing-definition"}, {5, 7})
        self.assertTrue(any(r["action"] == "review_removed_references" for r in first))

    def test_preexisting_targets_follow_new_breakage_and_keep_page_offsets(self):
        old = "".join(f"[Read](generated/{i}.html)\n" for i in range(14))
        self.write("guide.md", old + "\n[More][next]\n\n[next]: topic.html\n\n"
                   "[Download](drop.md)\n\n![Diagram](plot.png)\n")
        self.write("drop.md", "# Details\n")
        self.commit()
        (self.root / "drop.md").unlink()
        self.write("guide.md", "[New](new.md)\n" + (self.root / "guide.md").read_text(encoding="utf8"))
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            work = docs["maintenance"]
            self.assertEqual((work["total"], work["priority_total"], work["base_missing_total"]), (19, 3, 16))
            self.assertEqual({x["target"] for x in work["items"][:3]}, {"new.md", "drop.md", "plot.png"})
        all_rows = work["items"] + self.view(offset=12)["maintenance"]["items"]
        self.assertEqual(len({x["line"] for x in all_rows}), 19)
        self.assertTrue(all(x.get("base_missing_file") for x in all_rows[3:]))
        self.assertFalse(any(x.get("base_missing_file") for x in all_rows[:3]))

    def test_label_change_keeps_old_link_but_retargeting_is_urgent(self):
        self.write("guide.md", "[Read](doc.html)\n")
        self.commit()
        self.write("guide.md", "[Review](doc.html)\n")
        work = self.view()["maintenance"]
        self.assertEqual((work["priority_total"], work["base_missing_total"]), (0, 1))
        self.assertTrue(work["items"][0]["touches_edit"])
        _, summary = reports.context(self.root, ())
        self.assertIn("No priority items.", summary)
        self.write("guide.md", "[Review](other.html)\n")
        work = self.view()["maintenance"]
        self.assertNotIn("base_missing_total", work)
        self.assertTrue(any(x.get("target") == "other.html" for x in work["items"]))

    def test_unverified_navigation_never_loses_priority_under_path_budget(self):
        old = "".join(f"[Read](generated/{i}.html)\n" for i in range(129))
        self.write("guide.md", old)
        self.commit()
        self.write("guide.md", "New introduction\n\n" + old)
        work = self.view()["maintenance"]
        self.assertEqual(work["total"], 129)
        self.assertNotIn("base_missing_total", work)
        self.assertFalse(any(r.get("base_missing_file") for r in work["items"]))

    def test_namespace_on_wrapped_line_does_not_define_a_term(self):
        self.write("guide.md", "Call `storage::read`.\n")
        self.write("other.md", "Use `storage` and `cache`.\n")
        self.commit()
        self.write("guide.md", "Call `use\nstorage::reader::*;` in this example.\n\n"
                   "cache::read()\n\nquota := 12\n\nsize: 3\n\n`net::limit`: 2\n")
        facts = self.graph()[0].facts
        names = {f["detail"]["name"] for f in facts if f["kind"] == "doc.definition"}
        self.assertEqual(names, {"quota", "size", "net::limit"})
        self.assertFalse(any(r["file"] == "other.md" for r in self.view().get("maintenance", {}).get("items", [])))

    def test_heading_term_reaches_navigation_and_prose_without_binding_links(self):
        old = "# `retry now`\n"
        new = "# `retry_now`\n"
        self.write("retry.md", old)
        self.write("contents.md", "[`retry now`](retry.md)\n")
        self.write("usage.md", "Run `retry now`.\n\n```\nretry now\n```\n")
        self.write("mixed.md", "[Run `retry now`][go]<!-- note --> here\n\n[go]: retry.html\n")
        self.write("history.md", "Run `retry now`.\n")
        self.write("else.md", "[Other](retry.md)<!-- [`retry now`](retry.md) -->\n")
        self.write("other.md", old)
        self.commit()

        def hits():
            return [(r["file"], r["line"]) for r in self.view().get("maintenance", {}).get("items", [])
                    if r.get("match") == "previous_text"]

        self.write("retry.md", new)
        self.assertCountEqual(hits(), [("contents.md", 1), ("usage.md", 1), ("mixed.md", 1)])
        self.write("other.md", "# `retry later`\n")
        self.assertEqual(hits(), [])
        self.write("other.md", old)
        self.write("retry.md", "# `retry now` or `retry_now`\n")
        self.assertEqual(hits(), [])

    def test_list_expansion_uses_scope_and_ignores_examples_and_negation(self):
        base = "Export formats include `PNG` and `JPEG`.\n"
        peer = "Export formats include PNG and JPEG."
        tail = ("\n# Formats\n\n" + peer + "\n\nOnly PNG and JPEG are export formats here.\n\n"
                "Import formats include PNG and JPEG.\n\n```text\n" + peer + "\n```\n\n"
                "# Examples\n\n" + peer + "\n")
        self.write("docs/api.md", base + tail)
        self.write("README.md", "* " + peer + "\n")
        self.write("packages/other/README.md", peer)
        self.commit()

        def rows():
            return [(r["file"], r["line"]) for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_list_expansion"]

        for changed in ("Export formats exclude PNG and JPEG.\n", "Export formats include PNG and GIF.\n",
                        "Export formats do not include PNG, JPEG or GIF.\n"):
            self.write("docs/api.md", changed + tail)
            self.assertFalse(rows())
        revised = "Export formats include `PNG`, `JPEG` and `GIF`.\n"
        self.write("docs/api.md", revised + tail)
        self.assertCountEqual(rows(), [("docs/api.md", 5), ("README.md", 1)])
        self.write("README.md", "* " + revised)
        self.assertEqual(rows(), [("docs/api.md", 5)])
        self.write("docs/api.md", revised + tail.replace(peer, revised.strip(), 1))
        self.assertFalse(rows())

    def test_list_expansion_in_chinese_checks_shared_subject_and_bounds_output(self):
        self.write("docs/api.md", "导出格式支持 CSV 和 TSV。\n")
        self.write("README.md", "导入格式支持 CSV 和 TSV。\n\n" + "导出格式支持 CSV、TSV。\n\n" * 10)
        self.commit()
        self.write("docs/api.md", "导出格式支持 CSV、TSV 和 JSON。\n")
        docs = self.view()
        rows = [r for r in docs["maintenance"]["items"] if r["action"] == "review_list_expansion"]
        self.assertEqual([r["line"] for r in rows], list(range(3, 19, 2)))
        self.assertIn("document_edit_budget", docs["discovery_limits"])

    def test_previous_text_is_paged_and_reports_incomplete_comparisons(self):
        body = "导出报告须经过负责人复核并确认签字，测试环境除外。"
        for i in range(14):
            self.write(f"guide{i}.md", body)
        self.write("rules.md", body + "\n\n" + "x" * 513 + "\n")
        self.commit()
        self.write("rules.md", body.replace("导出", "归档") + "\n\nupdated\n")
        docs = self.view()
        self.assertIn("document_edit_budget", docs["discovery_limits"])
        work = docs["maintenance"]
        self.assertEqual(work["priority_total"], 14)
        rows = work["items"] + self.view(offset=12)["maintenance"]["items"]
        self.assertCountEqual([r["file"] for r in rows if r.get("match") == "previous_text"],
                              [f"guide{i}.md" for i in range(14)])

    def test_replaced_external_link_finds_other_syntax_without_revealing_the_url(self):
        base = "https://example.org/help?key=old-value"
        self.write("start.md", f"[Help]({base})\n\nKeep.\n\n[Home](https://example.org/)\n")
        self.write("faq.md", f"<{base}>\n\n[Home](https://example.org/)\n")
        self.write("tips.md", f"[Support][here]\n\n[here]: {base}\n")
        self.write("other.md", f"[Other]({base}2)\n")
        self.write("secrets.md", f"<{base}>\n")
        self.commit()
        self.write("start.md", "[Help](https://example.org/new)\n\nKeep.\n")
        rows = self.view()["maintenance"]["items"]
        self.assertCountEqual([(r["file"], r["line"], r["target_line"]) for r in rows
                               if r.get("match") == "previous_link"], [("faq.md", 1, 1), ("tips.md", 1, 1)])
        self.assertNotIn("old-value", str(rows))
        self.assertFalse(any(r.get("match") == "previous_link"
                             for r in self.view("start.md")["maintenance"]["items"]))

    def test_document_only_runtime_replacement_compares_same_owner_in_other_languages(self):
        page = self.write("start.md", "Demo requires Python 3.9+\n")
        self.write("readme.md", "Demo requires Python 3.9+.\n")
        self.write("中文.md", "Demo 要求 Python 3.9版本或更高.\n")
        self.write("other.md", "Other requires Python 3.9+.\n\nDemo requires Python 3.10+.\n")
        self.write("archive.md", "# History\n\nDemo requires Python 3.9+.\n")
        self.commit()
        page.write_bytes(b"Demo requires Python 3.10+\n")
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            rows = [r for r in docs["maintenance"]["items"] if r.get("match") == "previous_text"]
            self.assertCountEqual([(r["file"], r["line"], r["target"], r["target_line"]) for r in rows],
                                  [("readme.md", 1, "start.md", 1), ("中文.md", 1, "start.md", 1)])
        self.assertNotIn("maintenance", self.view("start.md"))
        self.assertFalse(self.graph()[0].deps)

    def test_remaining_commands_and_copies_do_not_imply_authority(self):
        statement = "Only the signed report may be shared with the auditor."
        example = "tool publish --scope old"
        caption = f"Run `{example}` now."
        self.write("start.md", statement + "\n\n" + caption)
        self.write("guide.md", statement + "\n\n" + caption + f"\n\n~~~sh\n{example}\n~~~\n")
        for file in ("CHANGELOG.md", "secrets.md", "history.md"):
            self.write(file, "# History\n\n" + statement + "\n\n" + caption + f"\n\n~~~sh\n{example}\n~~~\n")
        self.write("different.md", f"~~~sh\n{example} --dry-run\n~~~\n")
        self.commit()
        self.write("start.md", statement.replace("signed", "approved") + "\n\n" + caption.replace("old", "new"))
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            rows = [r for r in docs["maintenance"]["items"] if r.get("match") == "previous_text"]
            self.assertCountEqual([(r["file"], r["line"], r["target_line"]) for r in rows],
                                  [("guide.md", 1, 1), ("guide.md", 3, 3), ("guide.md", 6, 3)])
            self.assertNotIn(example, str(rows))
        self.assertFalse(self.graph()[0].deps)
        self.write("start.md", statement + "\n\n" + caption)
        self.assertFalse(self.view().get("maintenance"))

    def test_node_floor_uses_project_and_runtime_with_no_guess_for_ranges(self):
        old = '{"name":"@team/demo","engines":{"node":">= 16.0.0"}}'
        self.write("package.json", old)
        self.write("pyproject.toml", '[project]\nname="demo"\nrequires-python=">=3.9"\n')
        self.write("README.md", "@team/demo requires Node.js 16+.\n\nRequires Node >=16.\n\n"
                                "Other requires Node.js 16+.\n\nRequires Node.js 16.1+.\n\n"
                                "Requires Node.js 160+.\n\nRequires Node.js 16+ if enabled.\n\n"
                                "Demo requires Python 3.9+.\n\n# History\n\nRequires Node.js 16+.\n")
        self.write("docs/说明.md", "需要 Node.js 16 或以上版本。\n\n# 示例\n\n需要 Node.js 16+。\n")
        for filename in ("tools/README.md", "secrets.md", "CHANGELOG.md"):
            self.write(filename, "Requires Node.js 16+.\n")
        self.commit()
        new = old.replace("16.0.0", "18")
        for irrelevant in (new.replace("demo", "other"), old.replace("16.0.0", "16")):
            self.write("package.json", irrelevant)
            self.assertNotIn("maintenance", self.view())
        for value in ("^16 || >=18", ">=18.1.0", ">=18 <22", ">=018"):
            self.write("package.json", old.replace(">= 16.0.0", value))
            report = self.view()
            self.assertIn("manifest_node_range", report["discovery_limits"])
            self.assertNotIn("maintenance", report)
        self.write("package.json", new)
        self.write("pyproject.toml", '[project]\nname="demo"\nrequires-python=">=3.10"\n')
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            rows = docs["maintenance"]["items"]
            self.assertCountEqual([(r["file"], r["line"], r["edited_name"]) for r in rows],
                                  [("README.md", 1, "Node.js 16+"), ("README.md", 3, "Node.js 16+"),
                                   ("README.md", 13, "Python 3.9+"), ("docs/说明.md", 1, "Node.js 16+")])
        self.assertNotIn("maintenance", self.view("tools/README.md"))
        self.assertFalse(self.graph()[0].deps)

    def test_runtime_entry_lists_keep_version_scope_and_skip_unrelated_lists(self):
        base = '[project]\nname="demo"\nrequires-python=">=3.9"\n'
        self.write("pyproject.toml", base)
        self.write("demo.py", "pass\n")
        top = "# Requirements\n\n* Python 3.9+\n"
        index = "## 环境要求\n\n- Python (3.9, 3.10, 3.11)\n"
        self.write("README.md", top + "\n## Examples\n\n* Python 3.9+\n")
        self.write("docs/index.md", index + "- Python (3.9, 3.8)\n- Python 3.9+ for tools\n")
        self.write("docs/plugins.md", top)
        self.write("tools/README.md", top)
        self.commit()
        self.write("pyproject.toml", base.replace("3.9", "3.10"))
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            hits = [(r["file"], r["line"], r["edited_name"]) for r in docs["maintenance"]["items"]
                    if r.get("match") == "runtime"]
            self.assertCountEqual(hits, [("README.md", 3, "Python 3.9+"), ("docs/index.md", 3, "Python 3.9")])
        self.write("README.md", top.replace("3.9", "3.10"))
        self.write("docs/index.md", index.replace("3.9, ", ""))
        self.assertFalse(any(r.get("match") == "runtime" for r in self.view().get("maintenance", {}).get("items", [])))

    def test_runtime_examples_keep_evidence_separate_from_support_claims(self):
        project = '[project]\nname = "river"\nrequires-python = ">=3.9"\n'
        self.write("pyproject.toml", project)
        tab = "//// tab | Python 3.9+\n"
        output = "platform linux -- Python 3.9.4, pytest-7.0.0, local_note"
        self.write("docs/tests.md", tab + "\n```console\n" + output + "\n```\n\n## History\n\n" + tab)
        self.write("docs/notes.md", "For Python 3.9, use this example instead.\n")
        self.write("docs/changes.md", tab)
        self.write("docs/secrets.md", tab)
        self.write("docs/other.md", "```md\n" + tab + "```\n\nPython 3.9.4 was released.\n\n"
                   "<!-- For Python 3.9, use this example instead. -->\n\n//// tab | Python 3.90+\n")
        self.write("tools/readme.md", tab)
        self.commit()

        def rows():
            return [r for r in self.view().get("maintenance", {}).get("items", ())
                    if r["action"] == "review_runtime_example"]

        for version in ("3.8", "3.9", "3.10,<4"):
            self.write("pyproject.toml", project.replace("3.9", version))
            self.assertFalse(rows())
        self.write("pyproject.toml", project.replace("3.9", "3.10"))
        self.assertEqual([(r["file"], r["line"], r["example_kind"], r.get("related_lines")) for r in rows()],
                         [("docs/notes.md", 1, "variant", None), ("docs/tests.md", 1, "tab", [4])])
        _, text = reports.context(self.root, ())
        self.assertIn("Python floor 3.9 to 3.10", text)
        self.assertNotIn("local_note", text)
        self.assertFalse(self.graph()[0].deps)

    def test_runtime_examples_expose_truncation_without_changing_originals(self):
        project = '[project]\nname = "stream"\nrequires-python = ">=3.9"\n'
        self.write("pyproject.toml", project)
        log = "```console\n" + "platform linux -- Python 3.9.1, pytest-8.1.0\n" * 20 + "```\n"
        page = self.write("docs/test-output.md", log)
        self.commit()
        self.write("pyproject.toml", project.replace("3.9", "3.10"))
        docs = self.view()
        self.assertIn("runtime_example_budget", docs["discovery_limits"])
        row, = [r for r in docs["maintenance"]["items"] if r.get("example_kind") == "test_output"]
        self.assertEqual((row["line"], row["related_lines"]), (2, [3, 4, 5, 6]))
        self.assertEqual(page.read_bytes(), log.encode())

    def test_runtime_examples_require_retired_directory_and_public_peer(self):
        project = '[project]\nname = "stream"\nrequires-python = ">=3.9"\n'
        self.write("pyproject.toml", project)
        folder = "docs_src/demo_py39/"
        path = folder + "notes/part.md"
        peer = path.replace("py39", "py310")
        self.write(path, "Local explanation\n")
        self.write(peer, "Different explanation\n")
        self.write(folder + "notes/unique.md", "Keep this page.\n")
        first = self.write(folder + "main.py", "pass\n")
        last = self.write(folder + "setup.py", "pass\n")
        self.commit()
        self.write("pyproject.toml", project.replace("3.9", "3.10"))
        first.unlink()
        self.assertNotIn("paired_example", str(self.view()))
        last.unlink()
        row, = [r for r in self.view()["maintenance"]["items"] if r.get("example_kind") == "paired_example"]
        self.assertEqual((row["file"], row["counterpart"]), (path, peer))
        self.assertFalse(row["same_content"])
        self.assertEqual((self.root / path).read_text(), "Local explanation\n")
        self.write(peer, "Local explanation\n")
        row, = [r for r in self.view()["maintenance"]["items"] if r.get("example_kind") == "paired_example"]
        self.assertTrue(row["same_content"])
        self.assertIn("verify links", reports.context(self.root, ())[1])
        (self.root / peer).unlink()
        self.assertNotIn("paired_example", str(self.view()))

    def test_runtime_change_only_reviews_current_project_requirements(self):
        manifest = '[project]\nname = "demo"\nrequires-python = ">=3.9"\n'
        self.write("pyproject.toml", manifest)
        self.write("demo.py", "pass\n")
        self.write("README.md", "Demo requires Python 3.9+.\n\n需要 Python 3.9 或以上版本。\n\n"
                                "Old versions required Python 3.9+.\n\nDemo requires Python 3.90+.\n\n"
                                "Demo requires Python 3.9.1+.\n\n```\nDemo requires Python 3.9+.\n```\n\n"
                                "## Examples\n\nDemo requires Python 3.9+.\n")
        self.write("secrets.md", "Demo requires Python 3.9+.\n")
        self.write("tools/README.md", "Other requires Python 3.9+.\n")
        self.write("old.md", "# Release notes\n\n## Version 1\n\nDemo requires Python 3.9+.\n")
        self.commit()
        self.write("pyproject.toml", manifest.replace("3.9", "3.10"))
        for data in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            self.assertEqual([(r["file"], r["line"], r["match"]) for r in data["maintenance"]["items"]],
                             [("README.md", 1, "runtime"), ("README.md", 3, "runtime")])
        self.assertNotIn("maintenance", self.view("demo.py"))
        self.assertFalse(self.graph()[0].deps)
        self.write("pyproject.toml", manifest.replace("[project]", "[tool.docs]\n# [project]").replace("3.9", "3.10"))
        self.assertNotIn("maintenance", self.view())
        self.write("pyproject.toml", manifest + '[tool.docs]\nrequires-python = ">=3.10"\n')
        self.assertNotIn("maintenance", self.view())

    def test_option_behavior_stays_with_exact_heading_and_visible_prose(self):
        self.write("api.py", "pass\n")
        original = ("# `in_scope`\n\nNOTE: This option does *not* hide pages.\n\n"
                    "```\nThis option hides pages.\n```\n\n## Other\n\nThis option hides pages.\n")
        self.write("guide.md", original)
        self.write("zh.md", "# in_scope\n\n此选项不会隐藏页面。\n")
        self.write("example.md", "# Examples\n\n## in_scope\n\nThis setting hides pages.\n")
        self.write("secrets.md", original)
        self.commit()
        self.write("api.py", "ok = entry.is_in_scope()\n")
        for report in (service.context(self.root), self.check(scope="changed")):
            rows = report["architecture"]["documents"]["maintenance"]["items"]
            found = [(r["file"], r["line"], r["edited_name"]) for r in rows if r.get("match") == "option_behavior"]
            self.assertEqual(found, [("guide.md", 3, "is_in_scope"), ("zh.md", 3, "is_in_scope")])
            self.assertTrue(all(r["action"] == "possible_use" and "target" not in r for r in rows))
        self.assertEqual((self.root / "guide.md").read_bytes(), original.encode())
        self.assertFalse(self.graph()[0].deps)

    def test_private_change_reports_only_coverage_without_a_document_hint(self):
        self.write("config/options.py", "pass\n")
        self.write("guide.md", "# hidden_arg\n\nThis setting controls visibility.\n")
        self.commit()
        self.write("config/options.py", "warn('`hidden_arg` deprecated')\nwarn('`private_only` deprecated')\n")
        data, summary = reports.context(self.root, [])
        for report in (data, self.check(scope="changed")):
            docs = report["architecture"]["documents"]
            self.assertEqual(docs["discovery_limits"], ["private_source"])
            self.assertNotIn("maintenance", docs)
        self.assertIn("private_source", summary)
        self.assertNotIn("private_only", summary)
        self.assertNotIn("name match only: hidden_arg", summary)
        self.assertNotIn("discovery_limits", self.view("guide.md"))
        self.assertNotIn("discovery_limits", self.view(query="hidden_arg"))

    def test_call_form_generic_is_not_an_argument_or_a_required_migration(self):
        path = "packages/one/api.ts"
        before = "client.send = function (this: Client) {\n  return 1;\n};\n"
        self.write(path, before)
        body = "Use `.send<T>()` for the result.\n"
        self.write("guide.md", body)
        self.write("types.md", "> Use `client.send<T>()` for this.\n")
        self.write("wrong.md", "Use `other.send<T>()`.\n")
        self.write("archive.md", "# History\n\n" + body)
        self.write("secrets.md", body)
        self.write("packages/two/options.md", body)
        self.write("example.md", "```md\n" + body + "```\n")
        self.commit()

        def hits():
            return {r["file"] for r in self.view().get("maintenance", {}).get("items", [])
                    if r["action"] == "review_call_form"}

        self.write(path, before.replace("Client)", "Client, validator: Shape)"))
        self.assertFalse(hits())
        self.write(path, before.replace("Client)", "Client, validator?: Shape)"))
        self.assertEqual(hits(), {"guide.md", "types.md"})
        self.assertIn("optional runtime parameter validator", reports.context(self.root, ())[1])
        self.write("guide.md", body + "Use `.send(validator)` to validate.\n")
        self.assertEqual(hits(), {"types.md"})
        self.write("types.md", "## `client.send<T>()`\n\n## `client.send(validator)`\n")
        self.assertFalse(hits())

    def test_call_form_renamed_keyword_needs_decorator_and_owner(self):
        source = "def configure(*, legacy=None, label=None):\n    pass\n"
        path = "widget/options.py"
        self.write(path, source)
        body = "Call `widget.configure()` with `legacy='private text'`.\n"
        self.write("api.md", body)
        self.write("other.md", body.replace("widget.", "other."))
        self.write("separate.md", body.replace("with", "with\n\n"))
        self.write("ambiguous.md", body.replace("with", "and `widget.connect()` with"))
        self.write("both.md", body.replace("with", "with `label=None` or"))
        self.commit()
        message = "Use `label` instead of `legacy`."
        self.write(path, "# " + message + "\n" + source)
        self.assertNotIn("review_call_form", str(self.view()))
        self.write(path, f'@deprecated("{message}")\n' + source)
        rows = self.view()["maintenance"]["items"]
        [item] = [r for r in rows if r["action"] == "review_call_form"]
        self.assertEqual((item["file"], item["previous_parameter"], item["parameter"]), ("api.md", "legacy", "label"))
        self.assertNotIn("private text", str(item))
        self.write("api.md", body.replace("legacy=", "label="))
        self.assertNotIn("review_call_form", str(self.view()))

    def test_call_form_large_embedded_batch_only_adds_signature_evidence(self):
        src = "widget/params.py"
        definition = "def start(*, dry_run=None, preview=None):\n    pass\n"
        self.write(src, definition)
        for n in range(33):
            self.write(f"examples/s{n}.py", "pass\n")
        self.write("guide.md", "\n\n".join("{* examples/s%d.py *}" % n for n in range(33)))
        self.write("api.md", "Use `widget.start()` with `dry_run=True`.\n")
        self.write("other.md", "## `extra_field`\n")
        self.commit()
        for n in range(33):
            self.write(f"examples/s{n}.py", "print(1)\n")
        self.write(src, '@deprecated("Use `preview` instead of `dry_run`.")\n' + definition + "print(x.extra_field)\n")
        docs = self.view()
        self.assertIn("embedded_diff_budget", docs["discovery_limits"])
        work = docs["maintenance"]
        self.assertEqual(work["total"], 34)
        self.assertEqual(work["items"][1]["action"], "review_call_form")
        self.assertEqual(work["items"][1]["file"], "api.md")

    def test_page_matches_keep_late_manuals_and_stable_offsets(self):
        self.write("src/api.py", "pass\n")
        self.write("a.md", "\n\n".join("See `src/api.py`." for _ in range(25)))
        for i in range(15):
            self.write(f"guide{i:02d}.md", "Compare `src/api.py`.\n")
        self.write("secrets.md", "See `src/api.py`.\n")
        self.commit()
        self.write("src/api.py", "print(1)\n")
        data, text = reports.context(self.root, ())
        work = data["architecture"]["documents"]["maintenance"]
        self.assertNotIn("other matches on this page", text)
        self.assertEqual(work["items"][0]["related_lines"], [3, 5, 7])
        self.assertIn("references changed source path: src/api.py", text)
        self.assertEqual((work["total"], work["priority_total"]), (40, 40))
        rows = work["items"][:]
        self.assertEqual(len({r["file"] for r in rows[:6]}), 6)
        self.assertEqual([r["line"] for r in rows[6:]], [3, 5, 7, 9, 11, 13])
        for offset in (12, 24, 36):
            rows.extend(self.view(offset=offset)["maintenance"]["items"])
        self.assertEqual(len(rows), 40)
        self.assertEqual({(r["file"], r["line"]) for r in rows},
                         {("a.md", i * 2 + 1) for i in range(25)} | {(f"guide{i:02d}.md", 1) for i in range(15)})
        for offset in (1, 11, 19, 29):
            self.assertEqual(self.view(offset=offset)["maintenance"]["items"], rows[offset:offset + 12])
        self.assertFalse(self.graph()[0].deps)

    def test_page_matches_keep_heading_and_other_evidence_on_the_same_page(self):
        self.write("src/api.py", "pass\n")
        self.write("a.md", "See `src/api.py`.\n\n" + "\n\n".join("## `flag_%d`" % i for i in range(17)))
        self.write("b.md", "See `flag_1`.\n")
        self.write("z.md", "See `src/api.py`.\n")
        self.commit()
        self.write("src/api.py", "".join(f"print(opts.flag_{i})\n" for i in range(17)))
        work = self.view()["maintenance"]
        first, second = work["items"][:2]
        self.assertEqual((first["file"], first["match"], first["related_lines"]), ("a.md", "heading", [5, 7, 9]))
        self.assertEqual((second["file"], second["match"]), ("z.md", "source_path"))
        rows = work["items"] + self.view(offset=12)["maintenance"]["items"]
        self.assertEqual(rows[2]["file"], "a.md")
        self.assertEqual(len(rows), 20)
        self.assertEqual(len({(r["file"], r["line"]) for r in rows}), 20)

    def test_page_matches_preview_only_lines_outside_the_rendered_window(self):
        self.write("src/api.py", "pass\n")
        self.write("a.md", "\n\n".join("See `src/api.py`." for _ in range(15)))
        self.write("b.md", "See `src/api.py`.\n\nEdit `src/api.py`.\n")
        self.commit()
        self.write("src/api.py", "print(1)\n")
        _, text = reports.context(self.root, ())
        self.assertIn("other matches on this page: 3]", text)
        self.assertEqual(text.count("other matches on this page"), 1)

    def test_explicit_source_paths_prefer_the_changed_file_over_neighbors(self):
        for name in ("src/api.py", "src/base.py", "tools/api.py", "settings.py"):
            self.write(name, "pass\n")
        self.write("guide.md", "Edit `src/api.py`.\nSee `src/base.py`, `src/`, `tools/api.py`, "
                               "`settings.py`, `api.py` and `src/api.py.bak`.\n")
        self.write("windows.md", "Edit `.\\src\\api.py`.\n")
        self.write("secrets.md", "Edit `src/api.py`.\n")
        self.write("history.md", "[Old](https://example.org/v1/src/api.py)\n")
        self.commit()
        self.assertNotIn("maintenance", service.context(self.root)["architecture"]["documents"])
        for name in ("src/api.py", "settings.py"):
            self.write(name, "print(1)\n")
        for report in (service.context(self.root), self.check(scope="changed")):
            rows = report["architecture"]["documents"]["maintenance"]["items"]
            self.assertEqual([(r["file"], r["line"], r["match"], r["edited_name"]) for r in rows],
                             [(name, 1, "source_path", "src/api.py") for name in ("guide.md", "windows.md")])
        self.assertNotIn("maintenance", self.view("src/base.py"))
        self.assertFalse(self.graph()[0].deps)

    def test_return_value_needs_a_changed_signature_and_adjacent_call(self):
        old = 'def send(item) -> None:\n    pass\n'
        self.write("api.py", old)
        example = "```pycon\n>>> client.send(item)\n```\n"
        self.write("guide.md", "On success, returns `None`.\n\n" + example)
        self.write("local.md", "成功时返回 `None`。\n" + example)
        self.write("other.md", "Returns `None`.\n\n" + example.replace("send", "save"))
        self.write("scope.md", "Returns `None`.\n\n## Another method\n\n" + example)
        self.write("current.md", "Returns `Receipt`.\n\n" + example)
        self.write("wrong.md", "`other()` returns `None`.\n\n" + example)
        self.write("secrets.md", "Returns `None`.\n\n" + example)
        self.commit()

        def statements(report):
            work = report["architecture"]["documents"].get("maintenance", {})
            return {(r["file"], r["line"]) for r in work.get("items", ())
                    if r.get("match") == "return_value"}

        self.write("api.py", old.replace("item", "arg"))
        self.assertFalse(statements(service.context(self.root)))
        self.write("api.py", old.replace("None", '"Receipt"'))
        for report in (service.context(self.root), self.check(scope="changed")):
            self.assertEqual(statements(report), {("guide.md", 1), ("local.md", 1)})
        self.assertFalse(self.graph()[0].deps)
        self.write("guide.md", "On success, returns `Receipt`.\n\n" + example)
        self.assertEqual(statements(service.context(self.root)), {("local.md", 1)})

    def test_partial_example_search_is_visible_even_without_a_hit(self):
        self.write("api.py", "def send() -> None:\n    pass\n")
        for i in range(65):
            self.write(f"guide{i}.md", "```py\nother()\n```\n")
        self.commit()
        self.write("api.py", "def send() -> int:\n    return 1\n")
        docs = service.context(self.root)["architecture"]["documents"]
        self.assertEqual(docs["discovery_limits"], ["example_budget"])
        self.assertNotIn("maintenance", docs)
        self.assertNotIn("discovery_limits", self.view("guide1.md"))

    def test_link_suggestions_do_not_displace_an_edited_broken_link(self):
        self.write("cli.py", "url = 'https://example.org/manual'\n")
        self.write("guide.md", "[Help](https://example.org/manual)\n\n" * 20)
        self.write("index.md", "Home\n")
        self.commit()
        self.write("cli.py", "url = 'https://example.org/help'\n")
        self.write("index.md", "Home\n\n[Download](missing.zip)\n")
        rows = self.view()["maintenance"]["items"]
        self.assertEqual(rows[0]["action"], "repair_reference")
        self.assertEqual(rows[1]["match"], "source_address")

    def test_shared_caption_retains_each_changed_script_once(self):
        for name in ("a.js", "b.js"):
            self.write(name, "run(1)\n")
        self.write("guide.md", "示例：[B](b.js)、[A](a.js)、[B](b.js)\n\n~~~js\nrun(1)\n~~~\n")
        self.commit()
        for name in ("a.js", "b.js"):
            self.write(name, "run(2)\n")
        rows = [r for r in self.view()["maintenance"]["items"] if r.get("match") == "linked_example"]
        self.assertEqual([(r["target"], r["example_context"]["caption_links"]) for r in rows],
                         [("a.js", 3), ("b.js", 3)])

    def test_changed_script_reaches_only_linked_examples_and_their_output(self):
        script = self.write("demo/run.js", "run(1)\n")
        self.write("other/run.js", "run(1)\n")
        block = "\n\n~~~js\nrun(1)\n~~~\n\n~~~console\n1\n~~~\n"
        for page in ("usage.md", "说明.md", "CHANGELOG.md", "secrets.md"):
            self.write(page, "示例：[执行](demo/run.js)" + block)
        self.write("other.md", "[run](other/run.js)" + block)
        self.write("section.md", "[run](demo/run.js)\n\n# Else" + block)
        self.write("prose.md", "Read [source](demo/run.js) first." + block)
        self.write("mixed.md", "[run](demo/run.js) [other](other/run.js)" + block)
        self.write("unclosed.md", "[run](demo/run.js)\n\n~~~js\nrun(1)\n")
        self.commit()
        script.write_text("run(2)\n", encoding="utf-8")
        for docs in (self.view(), self.check(scope="changed")["architecture"]["documents"]):
            rows = [row for row in docs["maintenance"]["items"] if row.get("match") == "linked_example"]
            self.assertCountEqual([row["file"] for row in rows], ["usage.md", "说明.md"])
            for row in rows:
                self.assertEqual((row["line"], row["target"]), (1, "demo/run.js"))
                self.assertEqual(row["example_context"], {"line": 3, "example_end": 5,
                                                          "transcript_line": 7, "end": 9})
        self.assertNotIn("maintenance", self.view("other/run.js"))
        self.assertFalse(self.graph()[0].deps)

    def test_only_replaced_resources_prompt_review_of_unchanged_captions(self):
        guide = self.write("guide.md", "![Panel](img/p.png)\n\n[Download](v1.pdf)\n\n"
                                       "[Source](api.py) [Guide](other.md) ![Else](else/p.png)\n")
        for name in ("img/p.png", "else/p.png", "v1.pdf", "api.py", "other.md"):
            self.write(name, "before")
        self.commit()
        before = guide.read_bytes()
        self.graph()
        for name in ("img/p.png", "v1.pdf", "api.py", "other.md"):
            self.write(name, "after")
        for report in (service.context(self.root), self.check(scope="changed")):
            work = report["architecture"]["documents"]["maintenance"]
            self.assertEqual(work["priority_total"], 2)
            self.assertEqual([(r["file"], r["line"], r["target"]) for r in work["items"]
                              if r["action"] == "review_resource"],
                             [("guide.md", 1, "img/p.png"), ("guide.md", 3, "v1.pdf")])
        self.assertNotIn("maintenance", self.view("else/p.png"))
        self.assertFalse(self.graph()[0].deps)
        self.assertEqual(before, guide.read_bytes())
        (self.root / "v1.pdf").unlink()
        rows = self.view("v1.pdf")["maintenance"]["items"]
        self.assertEqual([r["action"] for r in rows], ["repair_reference"])

    def test_option_hints_are_bounded_to_public_changes_and_examples(self):
        self.write("api.py", "def run(): pass\n")
        self.write("settings.py", "pass\n")
        self.write("guide.md", "# cache_mode\n\nUse `old_arg`.\n\nAlso `old_arg`.\n\n"
                               "```python\nrun(old_arg=1)\nrun(old_arg_extra=1)\n```\n")
        self.write("other.md", "```python\nrun(hidden_arg=1)\n```\n")
        self.write("secrets.md", "```python\nrun(old_arg=1)\n```\n")
        self.commit()
        self.write("api.py", "def run():\n    warn(\"The 'old_arg' parameter is deprecated.\")\n"
                             "    return opts.cache_mode\n")
        self.write("settings.py", "warn(\"'hidden_arg' deprecated\")\n")
        for report in (service.context(self.root), self.check(scope="changed")):
            work = report["architecture"]["documents"]["maintenance"]
            self.assertEqual((work["priority_total"], work["total"]), (3, 4))
            self.assertEqual([(r["line"], r["match"]) for r in work["items"]],
                             [(1, "heading"), (3, "inline"), (8, "example"), (5, "inline")])
            self.assertTrue(all(r["file"] == "guide.md" and r["action"] == "possible_use"
                                and "target" not in r for r in work["items"]))
        self.assertNotIn("maintenance", self.view("api.py", query="unrelated"))
        self.assertFalse(self.graph()[0].deps)

    def test_removed_parameter_surfaces_without_a_live_declaration(self):
        self.write("client.py", "def send(\n    retries: int = 1,\n): pass\n")
        self.write("guide.md", "Set `retries` on the client.\n")
        self.commit()
        self.write("client.py", "def send(\n): pass\n")
        row, = self.view("client.py")["maintenance"]["items"]
        self.assertEqual((row["file"], row["edited_name"]), ("guide.md", "retries"))
        self.assertNotIn("target", row)

    def test_heading_removal_prioritizes_unedited_contents_and_callers(self):
        old = "\n".join(f"[stale](#absent{i})" for i in range(14)) + "\n"
        toc = "[步骤](#%E6%AD%A5%E9%AA%A4)\n"
        self.write("guide.md", old + toc + "\n## 步骤\n\nKeep this exception.\n")
        self.write("index.md", "[Steps](guide.md#步骤)\n")
        self.commit()
        self.write("guide.md", old + toc + "\n## 操作步骤\n\nKeep this exception.\n")
        for docs in (self.view(), self.view("guide.md"), self.check(scope="changed")["architecture"]["documents"]):
            work = docs["maintenance"]
            self.assertEqual(work["total"], 16)
            self.assertCountEqual([(r["file"], r["line"], r["base_target_line"])
                                   for r in work["items"][:2]], [("guide.md", 15, 17), ("index.md", 1, 17)])
            self.assertTrue(all(r.get("touches_edit") for r in work["items"][:2]))
            self.assertFalse(any(r.get("touches_edit") for r in work["items"][2:]))
        self.write("guide.md", old + toc + "\n## 步骤\n\nRevised exception.\n")
        self.assertFalse(any(r.get("base_target_line") for r in self.view()["maintenance"]["items"]))

    def test_prioritize_edited_premise_across_pages_and_revisions(self):
        name = "规则 [1].md"
        rule = "企业用户每天最多导出10份报表。"
        before = "\n\n".join([f"Requires [参考{i}](guide.md)" for i in range(16)] + ["完成认证后：", rule])
        self.write(name, before)
        self.write("guide.md", rule)
        self.commit()
        original = self.view(name)["maintenance"]
        self.assertGreater(original["total"], 12)
        self.write(name, before.replace("完成认证后", "仅当已付费"))
        for report in (service.context(self.root), self.check(scope="changed")):
            work = report["architecture"]["documents"]["maintenance"]
            row = work["items"][0]
            self.assertTrue(row["touches_edit"])
            self.assertEqual((row["action"], row["line"]), ("review_proposition", 35))
        _, summary = reports.context(self.root, [name])
        self.assertIn("doc_offset=1", summary)
        self.assertNotIn("constraint ", summary)
        _, rest = reports.context(self.root, [name], doc_offset=1)
        self.assertIn("constraint ", rest)
        page = self.view(name)["maintenance"]
        rows = page["items"] + self.view(name, offset=12)["maintenance"]["items"]
        self.assertEqual(len(rows), original["total"])
        self.assertEqual(len({r["line"] for r in rows}), len(rows))
        self.commit()
        self.assertEqual(self.view(name)["maintenance"], original)
        historical = self.check(scope="changed", base="HEAD~1")["architecture"]["documents"]
        self.assertTrue(historical["maintenance"]["items"][0]["touches_edit"])

    def test_document_only_edit_keeps_ambiguous_name_weak_and_limited_to_the_edit(self):
        self.write("policy.md", "RETRY: 3\n\nDELAY: 5\n")
        self.write("archive.md", "RETRY: 3\n\nDELAY: 5\n")
        self.write("example.md", "Use `RETRY`.\n\nUse `DELAY`.\n")
        self.commit()
        self.write("policy.md", "RETRY: 4\n\nDELAY: 5\n")
        work = self.view("policy.md")["maintenance"]
        self.assertEqual(work["priority_total"], 2)
        weak = [r for r in work["items"] if r["action"] == "possible_use"]
        self.assertEqual([(r["file"], r["line"], r["edited_name"]) for r in weak],
                         [("example.md", 1, "RETRY")])
        self.assertNotIn("target", weak[0])
        self.assertFalse(self.graph()[0].deps)

    def test_edited_same_topic_takes_precedence_over_first_occurrence(self):
        rule = "如果已付费，开放下载。"
        self.write("a.md", rule + "\n\n" + rule)
        self.write("b.md", rule)
        self.commit()
        self.write("a.md", rule + "\n\n如果已付费，开放下载！")
        row = self.view("a.md")["maintenance"]["items"][0]
        self.assertEqual(row["line"], 3)
        self.assertTrue(row["touches_edit"])

    def test_unparsed_dependency_surfaces_on_change_without_a_line_query(self):
        self.write("rules.md", "办卡当天起算，七日内有效。")
        self.write("faq.md", "周一办卡，周日仍能进场。")
        self.write("other.md", "雨天照常开放。")
        self.assertNotIn("proposition_review", self.view("faq.md", query=":1"))
        v = self.view()
        entry = decision(unit(v, "faq.md", 1), unit(v, "rules.md", 1), subject="入场资格的最后一天")
        entry.update(decision="示例依赖有效期", reason="周一计为第一天，周日是第七天。")
        service.record_decisions(self.root, [entry])
        self.assertEqual(self.view("rules.md")["impact"]["dependencies"], 1)
        self.commit()
        self.write("rules.md", "办卡当天起算，五日内有效。")
        for report in (service.context(self.root), self.check(scope="changed")):
            docs = report["architecture"]["documents"]
            row, = docs["maintenance"]["items"]
            self.assertEqual((row["file"], row["target"], row["action"]), ("faq.md", "rules.md", "recheck_relation"))
        self.assertEqual(self.view("rules.md")["impact"]["dependencies"], 0)
        self.write("faq.md", "周一办卡，周五仍能进场。")
        v = self.view()
        old, = v["relations"]
        entry = decision(unit(v, "faq.md", 1), unit(v, "rules.md", 1), subject=old["subject"], replaces=old["key"])
        entry.update(decision="同步示例", reason="周一计为第一天，周五是第五天。")
        service.record_decisions(self.root, [entry])
        restored = service.context(self.root)["architecture"]["documents"]["maintenance"]["items"]
        self.assertEqual([r["action"] for r in restored], ["constraint"])
        self.assertEqual(self.view("rules.md")["impact"]["dependencies"], 1)

    def test_one_lead_per_topic_ignores_private_and_reviewed_pairs(self):
        rule = "如果已付费，开放下载。"
        self.write("a.md", rule)
        self.write("secrets.md", rule)
        self.write("demo.md", "例如，" + rule)
        self.assertNotIn("maintenance", self.view("a.md"))
        self.write("b.md", rule)
        v = self.view("a.md", "b.md")
        subject = self.view("a.md", query=":1")["proposition_review"]["subject"]
        entry = decision(unit(v, "a.md", 1), unit(v, "b.md", 1), "independent", subject=subject)
        service.record_decisions(self.root, [entry])
        self.assertNotIn("maintenance", self.view("a.md"))
        for i in range(20):
            self.write(f"group{i}.md", rule)
        row, = self.view("a.md")["maintenance"]["items"]
        self.assertTrue(row["target"].startswith("group"))
        self.assertEqual(row["action"], "review_proposition")

    def test_changed_rule_finds_related_prose_without_prompt_or_recorded_edge(self):
        rule = "企业用户每天最多导出10份报表。"
        self.write("rules.md", "完成认证后：\n\n" + rule)
        self.write("guide.md", rule)
        self.write("notes.md", "员工每月最多创建10个项目。")
        self.commit()
        self.write("rules.md", "仅当已付费：\n\n" + rule)
        self.assertNotIn("maintenance", service.context(self.root, query="billing")["architecture"]["documents"])
        for report in (service.context(self.root), self.check(scope="changed")):
            docs = report["architecture"]["documents"]
            row, = docs["maintenance"]["items"]
            self.assertEqual((row["action"], row["file"], row["line"]), ("review_proposition", "rules.md", 3))
            self.assertEqual((row["target"], row["target_line"]), ("guide.md", 1))
        self.assertEqual(self.view("rules.md")["impact"]["dependencies"], 0)
        self.assertFalse(self.graph()[0].deps)
        self.write("rules.md", "仅当已付费：\n\n" + rule.replace("10", "5"))
        row, = self.view("rules.md")["maintenance"]["items"]
        self.assertEqual(row["action"], "compare")


class PropositionDecisions(Knowledge):
    rule = "企业用户每天最多导出10份报表。"

    def setUp(self):
        super().setUp()
        self.write("a.md", "完成认证后：\n\n" + self.rule)
        self.write("b.md", self.rule)

    def review(self, name="a.md", line=3):
        return self.view(name, query=f":{line}")["proposition_review"]

    def record(self, kind, reverse=False, **options):
        review = self.review()
        a, b = unit(self.view("a.md"), "a.md", 3), unit(self.view("b.md"), "b.md", 1)
        if reverse:
            a, b = b, a
        options.setdefault("subject", review["subject"])
        entry = decision(a, b, kind, **options)
        entry.update(decision="已核对适用范围", reason="两条限额的适用对象已经逐一核实。")
        service.record_decisions(self.root, [entry])

    def test_reuse_is_bidirectional_and_does_not_override_numeric_uncertainty(self):
        self.record("equivalent")
        for name, line, direction in (("a.md", 3, "outgoing"), ("b.md", 1, "incoming")):
            pair, = self.review(name, line)["items"]
            self.assertEqual(pair["constraint"]["reason"], "condition_scope")
            review = pair["semantic_review"]
            self.assertEqual((review["status"], review["role"]), ("confirmed", "equivalent"))
            self.assertEqual(review["direction"], direction)
            self.assertIn("适用对象", review["reason"])
        self.write("a.md", "\n\n完成认证后：\n\n" + self.rule)
        self.assertEqual(self.review(line=5)["items"][0]["semantic_review"]["status"], "confirmed")

    def test_changed_premise_reopens_and_can_be_rejudged(self):
        self.record("sync")
        key = self.review()["items"][0]["semantic_review"]["key"]
        self.write("a.md", "仅当已付费：\n\n" + self.rule)
        for review in (self.review(), self.review("b.md", 1)):
            self.assertEqual(review["items"][0]["semantic_review"], {"status": "stale", "key": key})
        self.record("conflict", replaces=key)
        current = self.review()["items"][0]["semantic_review"]
        self.assertEqual((current["status"], current["role"], current["key"]), ("confirmed", "conflict", key))

    def test_stale_conflict_precedes_an_unchanged_unresolved_label(self):
        original = "完成认证后：\n\n" + self.rule + "\n\n[Old][missing]\n"
        self.write("a.md", original)
        self.record("conflict")
        self.commit()
        self.write("a.md", original + "\n补充说明。\n")
        work = self.view()["maintenance"]
        self.assertEqual(work["priority_total"], 1)
        first, last = work["items"]
        self.assertEqual((first["action"], first["role"]), ("recheck_relation", "conflict"))
        self.assertTrue(last["base_missing_definition"])

    def test_opposing_decision_cannot_hide_conflict_in_either_direction(self):
        self.record("independent")
        self.assertEqual(self.review()["count"], 0)
        self.record("conflict", reverse=True)
        for review in (self.review(), self.review("b.md", 1)):
            pair, = review["items"]
            self.assertEqual(pair["semantic_review"]["status"], "ambiguous")
            self.assertEqual(set(pair["semantic_review"]["roles"]), {"conflict", "independent"})

    def test_unrelated_topic_source_and_compound_are_not_pair_verdicts(self):
        self.record("equivalent", subject="另一个问题")
        self.record("uses")
        self.assertNotIn("semantic_review", self.review()["items"][0])
        self.write("a.md", "完成认证后：\n\n" + self.rule + "企业用户每月最多创建20个项目。")
        self.record("independent")
        self.assertNotIn("semantic_review", self.review("b.md", 1)["items"][0])


class FormattedConditions(Knowledge):
    def test_review_preserves_admonition_and_marks_inferred_boundary(self):
        for text, line in (("> NOTE:\n> If you're using a `cache` you should flush it.", 2),
                           ("!!! note\n    Read this first.\n\n    If you're using a `cache` you should flush it.", 4)):
            self.write("a.md", text)
            row, = self.view("a.md", query=f":{line}")["proposition_review"]["selected"]
            self.assertEqual(row["boundary"], "inferred")
            self.assertEqual(row["role"], "unknown")
            self.assertEqual(row["sentence_line"], line)
            self.assertEqual(row["evidence"]["condition"], "you're using a `cache`")
            self.assertEqual(row["evidence"]["consequence"], "you should flush it")
            self.assertEqual((self.root / "a.md").read_bytes(), text.encode())

    def test_ordinary_quotes_indented_code_and_nested_clauses_are_not_notes(self):
        for text in ("> If ready, continue.", "    If ready, continue.", "> NOTE:\n>     If ready, continue.",
                     "!!! note\n    ```\n    If ready, continue.\n    ```",
                     "!!! note\n    Read this.\n\n        If ready, continue.",
                     "!!! note\n    <!-- If ready, continue. -->",
                     "If you're using a tool that you should update it may fail.",
                     "If you're using a tool you should update you must restart.",
                     "Ask if you're using a tool you should update.",
                     "If you're using a tool you should update it?",
                     "If you're using a tool or service you should update it."):
            self.write("a.md", text)
            self.assertFalse(any(f["detail"].get("propositions") for f in self.graph()[0].facts
                                 if f["kind"] == "doc.unit"), text)

    def test_punctuation_is_masked_only_for_parsing_and_different_keys_stay_distinct(self):
        body = "If `f(x, y). ok?` is set, see [the guide](guide.md#go) and ![map](pic.png)."
        self.write("a.md", body)
        self.write("b.md", body.replace("x, y", "y, x"))
        self.write("guide.md", "# Go")
        self.write("pic.png", b"image")
        review = self.view("a.md", query=":1")["proposition_review"]
        self.assertEqual(review["count"], 0)
        row, = review["selected"]
        self.assertEqual(row["evidence"]["condition"], "`f(x, y). ok?` is set")
        self.assertEqual(row["evidence"]["consequence"], body.split("set, ")[1][:-1])
        self.assertEqual(row["evidence"], {k: body[a:b] for k, (a, b) in row["fields"].items()})
        links = {f["detail"]["raw"] for f in self.graph()[0].facts if f["kind"] == "doc.link"}
        self.assertTrue({"guide.md#go", "pic.png"} <= links)
        self.assertEqual((self.root / "a.md").read_bytes(), body.encode())

    def test_marked_literals_never_supply_triggers_or_numeric_constraints(self):
        for body in ("`If paid, delete the file.`", "[If paid, delete it.](a.md)", "If `paid, delete it`.",
                     "If `paid`, delete it?", "Members must borrow at most five books daily. See [info](a.md).",
                     "# 示例\n\n如果已支付，打开[文档](a.md)。"):
            self.write("a.md", body)
            self.assertFalse(any(f["detail"].get("propositions") for f in self.graph()[0].facts
                                 if f["kind"] == "doc.unit"), body)

    def test_visible_condition_in_later_sentence_and_warning(self):
        for body in ("用 `x` 传值。如果已认证，打开[控制台](ui.md)。", "WARNING:\n如果已认证，打开[控制台](ui.md)。"):
            self.write("a.md", body)
            row, = self.view("a.md", query=":1")["proposition_review"]["selected"]
            self.assertEqual(row["evidence"]["condition"], "已认证")
            self.assertEqual(row["sentence_line"], 1 + body.count("\n"))
            self.assertEqual(row["kind"], "conditional")


class ConditionScope(Knowledge):
    rule = "企业用户每天最多导出10份报表。"

    def review(self, line, file="a.md"):
        return self.view(file, query=f":{line}")["proposition_review"]

    def test_lead_blocks_false_equivalence_in_both_directions_until_removed(self):
        self.write("b.md", self.rule)
        hashes = set()
        for lead in ("完成实名认证后", "仅当已付费", "除非已过期"):
            self.write("a.md", lead + "：\n\n" + self.rule)
            for file, line in (("a.md", 3), ("b.md", 1)):
                pair, = self.review(line, file)["items"]
                self.assertEqual(pair["constraint"]["relation"], "unknown")
                self.assertEqual(pair["constraint"]["reason"], "condition_scope")
                self.assertIn("condition_scope", pair["differences"])
            row, = self.review(3)["selected"]
            hashes.add(row["hash"])
            self.assertEqual(row["condition_candidates"], [
                {"source": "lead", "line": 1, "span": [0, len(lead)], "text": lead}])
            self.assertNotIn("condition", row["evidence"])
        self.assertEqual(len(hashes), 3)
        self.write("a.md", self.rule)
        self.assertEqual(self.review(1)["items"][0]["constraint"]["relation"], "equivalent")

    def test_nested_conditions_keep_sources_and_inline_condition_separate(self):
        self.write("a.md", "# 完成认证后 {#plan}\n\n## 如果已付费\n\n限额生效时：\n\n若正常登录，" +
                   self.rule + "\n\n" + self.rule + "\n\n# 其他\n\n" + self.rule)
        for line in (7, 9):
            row, = self.review(line)["selected"]
            self.assertEqual([(c["line"], c["text"]) for c in row["condition_candidates"]],
                             [(1, "完成认证后"), (3, "如果已付费"), (5, "限额生效时")])
        self.assertEqual(self.review(7)["selected"][0]["evidence"]["condition"], "正常登录")
        self.assertNotIn("condition_candidates", self.review(13)["selected"][0])

    def test_lead_stops_at_context_boundaries(self):
        for barrier in ("# 新章", "说明。", "例如，" + self.rule, "> 引文", "未解析。" + self.rule):
            self.write("a.md", "完成认证后：\n\n" + self.rule + "\n\n" + barrier + "\n\n" + self.rule)
            self.assertIn("condition_candidates", self.review(3)["selected"][0])
            self.assertNotIn("condition_candidates", self.review(7)["selected"][0])
        for lead in ("当前：", "若干说明：", "完成认证后？", "限额：", "Examples:", "# 请求超时", "网络延时："):
            self.write("a.md", lead + "\n\n" + self.rule)
            self.assertNotIn("condition_candidates", self.review(3)["selected"][0])

    def test_unparsed_sentence_and_example_interrupt_same_paragraph(self):
        for gap in ("另有说明。", "例如，" + self.rule):
            self.write("a.md", "完成认证后：\n\n" + self.rule + gap + self.rule)
            rows = self.review(3)["selected"]
            self.assertIn("condition_candidates", rows[0])
            self.assertNotIn("condition_candidates", rows[-1])

    def test_wrapped_english_lead_preserves_offsets(self):
        body = "Only if verified:\nMembers must borrow at most five books daily."
        self.write("a.md", body)
        row, = self.review(2)["selected"]
        self.assertEqual(row["condition_candidates"][0]["text"], "Only if verified")
        self.assertEqual(row["sentence_line"], 2)
        self.assertEqual(row["evidence"], {k: body[a:b] for k, (a, b) in row["fields"].items()})


class HeadingActors(Knowledge):
    rule = "每天最多导出 10 份报表。"

    def review(self, line=3, path="a.md"):
        return self.view(path, query=f":{line}")["proposition_review"]

    def test_body_and_heading_have_distinct_source_coordinates(self):
        title = "## 企业用户 {#plan}"
        body = self.rule + "\n每月最多创建 20 个项目。"
        self.write("a.md", title + "\n\n" + body)
        rows = self.review()["selected"]
        self.assertEqual([(r["sentence_line"], r["value"]) for r in rows], [(3, "10"), (4, "20")])
        for row in rows:
            actor = row["actor_candidate"]
            self.assertEqual(actor, {"source": "heading", "line": 1, "span": [3, 7], "text": "企业用户"})
            self.assertEqual(title[slice(*actor["span"])], actor["text"])
            self.assertNotIn("actor", row["evidence"])
            self.assertEqual(row["evidence"], {k: body[a:b] for k, (a, b) in row["fields"].items()})

    def test_rename_retargets_only_implicit_subject_and_keeps_inference_unknown(self):
        for name in ("免费用户", "企业用户"):
            self.write(name + ".md", name + self.rule)
        hashes = set()
        for name in ("企业用户", "免费用户"):
            self.write("a.md", f"# {name} {{#plan}}\n\n{self.rule}\n\n免费用户{self.rule}")
            review = self.review()
            row, = review["selected"]
            hashes.add(row["hash"])
            pair, = [p for p in review["items"] if p["other"]["file"] != "a.md"]
            self.assertEqual(pair["other"]["file"], name + ".md")
            self.assertIn("actor_source", pair["differences"])
            self.assertEqual(pair["constraint"]["reason"], "actor_scope")
            self.assertIsNone(pair["constraint"]["other_preserves_source"])
            explicit, = self.review(5)["selected"]
            self.assertEqual(explicit["evidence"]["actor"], "免费用户")
            self.assertNotIn("actor_candidate", explicit)
        self.assertEqual(len(hashes), 2)
        self.assertFalse(self.graph()[0].deps)

    def test_moving_between_nested_scopes_and_combining_with_exemptions(self):
        for title, actor, at in (("限额", "企业用户", 1), ("免费用户", "免费用户", 3)):
            self.write("a.md", f"# 企业用户\n\n## {title}\n\n{self.rule}\n\n管理员不受上述限制。")
            row, = self.review(5)["selected"]
            self.assertEqual(row["actor_candidate"]["text"], actor)
            self.assertEqual(row["actor_candidate"]["line"], at)
            self.assertEqual(row["possible_exemption"]["line"], 7)
            self.assertEqual(self.review(7)["selected"][0]["limit_scope"]["count"], 1)
        self.write("a.md", f"# 企业用户\n\n# 其他\n\n{self.rule}")
        self.assertNotIn("proposition_review", self.view("a.md", query=":5"))

    def test_unknown_and_example_headings_do_not_supply_a_subject(self):
        for prefix in ("", "# 企业用户和免费用户", "# 如何添加用户", "# 企业用户\n\n## 测试环境",
                       "# 示例\n\n## 企业用户", "# 企业用户\n\n## 示例", "# 限额"):
            self.write("a.md", prefix + "\n\n" + self.rule)
            query = ":" + str(prefix.count("\n") + 3)
            self.assertNotIn("proposition_review", self.view("a.md", query=query), prefix)

    def test_heading_stops_at_subject_change_or_unparsed_clause_until_next_paragraph(self):
        for first in ("免费用户" + self.rule, "免费用户另有安排。", "访客呢？", "示例：企业用户" + self.rule):
            self.write("a.md", f"# 企业用户\n\n{first}每月最多创建 20 个项目。\n\n{self.rule}")
            review = self.view("a.md", query=":3").get("proposition_review", {})
            self.assertFalse(any("actor_candidate" in r for r in review.get("selected", [])), first)
            self.assertEqual(self.review(5)["selected"][0]["actor_candidate"]["text"], "企业用户")
        self.write("a.md", "# 企业用户\n\n企业用户" + self.rule + "每月最多创建 20 个项目。")
        explicit, implicit = self.review()["selected"]
        self.assertEqual(explicit["evidence"]["actor"], implicit["actor_candidate"]["text"])

    def test_moving_conditional_rule_preserves_body_fields(self):
        rule = "若完成认证，" + self.rule
        for body, line, actor in ((f"# 企业用户\n\n{rule}\n\n# 免费用户", 3, "企业用户"),
                                  (f"# 企业用户\n\n# 免费用户\n\n{rule}", 5, "免费用户")):
            self.write("a.md", body)
            row, = self.review(line)["selected"]
            self.assertEqual(row["actor_candidate"]["text"], actor)
            self.assertEqual(row["evidence"]["condition"], "完成认证")
            self.assertEqual(row["evidence"]["literal"], "10")

    def test_english_setext_and_same_heading_are_still_candidates(self):
        for path in ("a.md", "b.md"):
            self.write(path, "Members\n=======\n\nMust borrow at most five books daily.")
        review = self.review(4)
        self.assertEqual(review["selected"][0]["actor_candidate"]["text"], "Members")
        self.assertEqual(review["items"][0]["constraint"]["reason"], "actor_scope")


class ExemptionScope(Knowledge):
    first = "企业用户每天最多导出10份报表。"
    second = "免费用户每天最多导出3份报表。"
    exception = "管理员不受上述限制。"

    def review(self, line, path="a.md"):
        return self.view(path, query=f":{line}")["proposition_review"]

    def test_scope_is_bidirectional_and_recomputed_after_edits(self):
        self.write("b.md", self.first)
        self.write("a.md", "\n\n".join((self.first, self.second, self.exception)))
        row, = self.review(5)["selected"]
        self.assertEqual(row["evidence"], {"actor": "管理员", "cue": "不受", "reference": "上述限制"})
        scope = row["limit_scope"]
        self.assertEqual(scope["status"], "ambiguous")
        self.assertEqual([t["sentence_line"] for t in scope["targets"]], [1, 3])
        for path in ("a.md", "b.md"):
            pair, = self.review(1, path)["items"]
            self.assertEqual(pair["constraint"], {"relation": "unknown", "reason": "exception_scope",
                                                  "other_preserves_source": None})
        self.assertEqual(self.review(3)["selected"][0]["possible_exemption"]["line"], 5)
        self.assertFalse(self.graph()[0].deps)
        self.write("a.md", self.first + "\n\n" + self.exception)
        self.assertEqual(self.review(3)["selected"][0]["limit_scope"]["status"], "candidate")
        self.write("a.md", self.first)
        self.assertEqual(self.review(1)["items"][0]["constraint"]["relation"], "equivalent")

    def test_scope_stops_at_unparsed_content_and_structural_boundaries(self):
        for barrier in ("# 新章节", "未解析的说明。", "例如，" + self.second, "超时默认为3秒。",
                        "> 引用", "```\nexample\n```", "[其他](b.md)"):
            with self.subTest(barrier=barrier):
                self.write("a.md", "\n\n".join((self.first, barrier, self.exception)))
                row, = self.review(5 + barrier.count("\n"))["selected"]
                self.assertEqual(row["limit_scope"]["status"], "unresolved")
                self.assertNotIn("possible_exemption", self.review(1)["selected"][0])
        self.write("a.md", self.first + "仅供讨论。" + self.exception)
        self.assertEqual(self.review(1)["selected"][-1]["limit_scope"]["count"], 0)

    def test_single_paragraph_and_english(self):
        for rule, exception in ((self.first, self.exception),
                                ("Members must borrow at most five books daily.",
                                 "Admins are exempt from this limit.")):
            self.write("a.md", rule + "\n" + exception)
            limit, exempt = self.review(2)["selected"]
            self.assertEqual(limit["possible_exemption"], {"line": 1, "ordinal": 1})
            self.assertEqual(exempt["limit_scope"]["targets"], [{"line": 1, "ordinal": 0, "sentence_line": 1}])
            self.assertEqual(exempt["sentence_line"], 2)

    def test_display_cap_does_not_remove_guard_on_earlier_rules(self):
        self.write("a.md", (self.first + "\n\n") * 13 + self.exception)
        scope = self.review(27)["selected"][0]["limit_scope"]
        self.assertEqual((scope["count"], len(scope["targets"])), (13, 8))
        self.assertEqual(self.review(1)["selected"][0]["possible_exemption"]["line"], 27)

    def test_consecutive_exemptions_share_candidates_and_recompute_after_deletion(self):
        extra = "教师不受该限制。"
        self.write("b.md", self.first)
        self.write("a.md", "\n\n".join((self.first, self.second, self.exception, extra)))
        for line in (5, 7):
            scope = self.review(line)["selected"][0]["limit_scope"]
            self.assertEqual(scope["status"], "ambiguous")
            self.assertEqual([t["line"] for t in scope["targets"]], [1, 3])
        for line in (1, 3):
            ref = self.review(line)["selected"][0]["possible_exemption"]
            self.assertEqual((ref["line"], ref["count"]), (5, 2))
            self.assertEqual([t["line"] for t in ref["targets"]], [5, 7])
        pair, = self.review(1, "b.md")["items"]
        self.assertEqual(pair["constraint"]["reason"], "exception_scope")
        self.assertEqual(pair["other"]["possible_exemption"]["count"], 2)
        self.write("a.md", self.first + "\n\n" + extra)
        self.assertEqual(self.review(1)["selected"][0]["possible_exemption"], {"line": 3, "ordinal": 0})
        self.assertEqual(self.review(3)["selected"][0]["limit_scope"]["count"], 1)

    def test_consecutive_exemptions_reset_on_new_rule_or_barrier(self):
        for barrier in (self.second, "说明。", "# 新章", "例如，" + self.exception):
            self.write("a.md", "\n\n".join((self.first, self.exception, barrier, self.exception)))
            self.assertEqual(self.review(1)["selected"][0]["possible_exemption"], {"line": 3, "ordinal": 0})
            targets = self.review(7)["selected"][0]["limit_scope"]["targets"]
            self.assertEqual([t["line"] for t in targets], [5] if barrier == self.second else [])

    def test_consecutive_english_exemptions_keep_ordinals_and_bound_reverse_display(self):
        self.write("a.md", "Members must borrow at most five books daily.\n"
                   "Admins are exempt from this limit.\nTeachers are exempt from this limit."
                   + "\n\nGuests are exempt from this limit." * 10)
        limit, first, second = self.review(1)["selected"]
        self.assertEqual(first["limit_scope"], second["limit_scope"])
        ref = limit["possible_exemption"]
        self.assertEqual((ref["count"], len(ref["targets"])), (12, 8))
        self.assertEqual([(t["line"], t["ordinal"]) for t in ref["targets"][:2]], [(1, 1), (1, 2)])
        self.assertEqual(self.review(23)["selected"][0]["limit_scope"]["count"], 1)

    def test_conditional_question_and_example_do_not_exempt(self):
        for text in ("若管理员不受上述限制。", "管理员是否不受该限制。", "管理员不受上述限制？",
                     "When admins are exempt from this limit.", "例如，管理员不受以上限制。"):
            with self.subTest(text=text):
                self.write("a.md", self.first + "\n\n" + text)
                self.assertNotIn("possible_exemption", self.review(1)["selected"][0])
                rows = self.view("a.md", query=":3").get("proposition_review", {}).get("selected", [])
                self.assertTrue(all(r["role"] == "example" and "limit_scope" not in r for r in rows))


class ConstraintPairs(Knowledge):
    """Expected relation of the left constraint to the right under one shared scope."""

    cases = (
        ("会员每天最多导出三份报表。", "会员每天至多导出3份报表。", "equivalent"),
        ("会员每天最多导出3份报表。", "会员每天最多导出5份报表。", "entails"),
        ("会员每天至少导出3份报表。", "会员每天至少导出5份报表。", "entailed_by"),
        ("会员每天恰好导出3份报表。", "会员每天至少导出3份报表。", "entails"),
        ("会员每天恰好导出3份报表。", "会员每天最多导出2份报表。", "disjoint"),
        ("会员每天最多导出3份报表。", "会员每天至少导出4份报表。", "disjoint"),
        ("会员每天最多导出3份报表。", "会员每天至少导出3份报表。", "overlap"),
        ("会员每天最多导出5份报表。", "会员每天至少导出3份报表。", "overlap"),
        ("会员每天最多导出0份报表。", "会员每天恰好导出零份报表。", "equivalent"),
        ("超时默认为1分钟。", "超时默认值为60秒。", "equivalent"),
        ("超时默认为0.001秒。", "超时默认为1毫秒。", "equivalent"),
        ("超时默认为1.001秒。", "超时默认为1秒。", "disjoint"),
        ("The default timeout is five seconds.", "The default timeout is 5000 milliseconds.", "equivalent"),
        ("The default timeout is one hour.", "The default timeout is 61 minutes.", "disjoint"),
        ("Members must borrow at least four books daily.", "Members must borrow exactly two books daily.", "disjoint"),
        ("若已注册，会员每天最多导出三份报表，嘉宾除外。", "若已注册，会员每天最多导出5份报表，嘉宾除外。", "entails"),
        ("会员每天最多导出三份报表，嘉宾除外。", "会员每天最多导出3份报表。", "unknown"),
        ("若已注册，会员每天最多导出三份报表。", "会员每天最多导出3份报表。", "unknown"),
        ("会员每天最多导出3份报表。", "会员每个自然日最多导出3份报表。", "unknown"),
        ("会员滚动24小时最多导出3份报表。", "会员每隔24小时最多导出3份报表。", "unknown"),
        ("会员每天最多导出3次报表。", "会员每天最多导出3份报表。", "unknown"),
        ("超时默认为0秒。", "超时默认为1分钟。", "unknown"),
        ("超时默认为1天。", "超时默认为24小时。", "unknown"),
        ("超时默认为1秒。仅限测试。", "超时默认为1秒。", "unknown"),
        ("超时默认为1秒。重试默认为3次。", "超时默认为1秒。", "unknown"),
        ("# 测试\n\n超时默认为1秒。", "# 生产\n\n超时默认为2秒。", "unknown"),
        ("如果已登记，则允许进入，否则拒绝。", "如果已登记，则允许进入。", "unknown"),
        ("只有已登记，才允许进入。", "如果已登记，则允许进入。", "unknown"),
        ("Staff must keep receipts.", "Staff must not keep receipts.", "unknown"),
        ("Members may borrow up to three books daily.", "Members must borrow up to three books daily.", "unknown"),
    )

    def test_nested_and_explicit_heading_scope(self):
        for prefix, other in (("# 科研", "# 商业"), ("# 旧版 {#api}", "# 新版 {#api}")):
            self.write("a.md", prefix + "\n\n## 默认值\n\n超时默认为1秒。")
            self.write("b.md", other + "\n\n## 默认值\n\n超时默认为2秒。")
            pair, = self.view("a.md", query=":5")["proposition_review"]["items"]
            self.assertEqual(pair["constraint"]["relation"], "unknown")
            self.assertEqual(pair["constraint"]["reason"], "section")

    def test_counts_against_finite_sets(self):
        # One witness above the largest boundary represents the entire unbounded tail.
        def predicate(op, value):
            return {"kind": "limit", "value": str(value), "operator": op, "section": "",
                    "evidence": {"unit": "份"}, "compound": False, "unparsed": []}

        allowed = {(op, n): {x for x in range(9) if check(x, n)}
                   for op, check in (("le", int.__le__), ("ge", int.__ge__), ("eq", int.__eq__))
                   for n in range(8)}
        for (left, a), (right, b) in product(allowed.items(), repeat=2):
            result = knowledge.compare_constraints(predicate(*left), predicate(*right))
            expected = ("equivalent" if a == b else "entails" if a < b else "entailed_by" if b < a
                        else "disjoint" if a.isdisjoint(b) else "overlap")
            self.assertEqual(result["relation"], expected, (left, right))
            self.assertEqual(result["other_preserves_source"], b <= a, (left, right))

    def test_labelled_pairs_in_both_directions(self):
        inverse = {"entails": "entailed_by", "entailed_by": "entails"}
        for i, (left, right, expected) in enumerate(self.cases):
            for name, body in (("a.md", left), ("b.md", right)):
                self.write(name, body)
            for name, body, label in (("a.md", left, expected), ("b.md", right, inverse.get(expected, expected))):
                with self.subTest(pair=i, source=name):
                    data = self.view(name, query=f":{len(body.splitlines())}")
                    pair, = data["proposition_review"]["items"]
                    result = pair.get("constraint", {})
                    self.assertEqual(result.get("relation"), label)
                    self.assertEqual(result["other_preserves_source"],
                                     None if label == "unknown" else label in ("equivalent", "entailed_by"))
                    if label == "unknown":
                        self.assertTrue(result["reason"])
            self.assertEqual((self.root / "a.md").read_bytes(), left.encode())
            self.assertEqual((self.root / "b.md").read_bytes(), right.encode())


class ProseQuantities(Knowledge):
    def test_common_number_does_not_extend_normal_pagination(self):
        self.write("seed.md", "每天可以申请三次。\n")
        self.write("book.md", "\n\n".join(f"每日报名3次，区域 {chr(65+i)}。" for i in range(25)))
        first = self.view("seed.md", query=":1")
        self.assertNotIn("next_offset", first)
        q = first["quantity_review"]
        self.assertTrue(q["broad"])
        self.assertEqual((q["count"], len(q["items"]), q["next_offset"]), (25, 12, 12))
        second = self.view("seed.md", query=":1", offset=q["next_offset"])["quantity_review"]
        self.assertEqual(second["next_offset"], 24)

    def test_compare_only_one_number_with_all_other_words_unchanged(self):
        self.write("rules.md", "馆员每周最多借阅十二本书。\n")
        self.write("issue.md", "馆员每周最多借阅15本书。\n")
        self.write("library.md", "Retain invoices for at least 3 years.\n")
        self.write("tax.md", "Retain invoices for at least 4 years.\n")
        self.write("other.md", "馆员每月最多借阅十本书。\n\n访客每周最多借阅十本书。\n\n"
                   "馆员每周最多借阅二本书，节假日除外。\n\n馆员每周最少借阅三本书。\n\n"
                   "`馆员每周最多借阅三本书。`\n\n~~~\n馆员每周最多借阅三本书。\n~~~\n")
        rows = self.view()["candidates"]
        self.assertCountEqual([sorted((x["file"], x["target"])) for x in rows],
                              [["issue.md", "rules.md"], ["library.md", "tax.md"]])
        self.assertFalse(self.graph()[0].deps)

    def test_weak_parallels_page_and_reopen_only_after_a_reviewed_endpoint_changes(self):
        self.write("plan.md", "每个自然日最多办理三次。\n")
        for n in range(15):
            self.write(f"case{n:02}.md", f"会员{chr(65 + n)}每隔24小时可预约3次。\n")
        self.write("secrets/key.md", "每隔24小时可预约3次。\n")
        self.write("decoy.md", "每天最多保留3天。\n\n每周办理三次。\n\n每日3次或5次。\n")
        first = self.view("plan.md", query=":1")
        q = first["quantity_review"]
        self.assertEqual(q["count"], 15)
        self.assertTrue(q["more"])
        last = self.view("plan.md", query=":1", offset=first["next_offset"])["quantity_review"]
        self.assertFalse(last["more"])
        self.assertEqual(len({i["file"] for i in q["items"] + last["items"]}), 15)
        self.assertNotIn("candidates", first)
        a = unit(first, "plan.md", 1)
        b = unit(self.view("case00.md"), "case00.md", 1)
        service.record_decisions(self.root, [decision(b, a, "independent", subject=q["subject"])])
        self.assertEqual(self.view("plan.md", query=":1")["quantity_review"]["count"], 14)
        self.assertEqual(self.view("case00.md", query=":1")["quantity_review"]["count"], 14)
        self.write("case00.md", "管理员每隔24小时可预约3次。\n")
        self.assertEqual(self.view("plan.md", query=":1")["quantity_review"]["count"], 15)
        self.assertFalse(self.graph()[0].deps)


class DeclarationSearch(Knowledge):
    def test_document_only_field_lookup_keeps_captions_and_code_examples_out(self):
        self.write("spec.md", "fetch.timeout defaults to 30 s.\n\nPAGE_SIZE: 20\n")
        self.write("usage.md", "Read `fetch.timeout`.\n\nSet `PAGE_SIZE`.\n\n"
                   "[`PAGE_SIZE`](spec.md)\n\n`page_size`\n\n~~~\n`fetch.timeout`\n~~~\n")
        for n, target in ((1, 1), (3, 3)):
            view = self.view("spec.md", query=f":{n}")
            self.assertEqual([(o["file"], o["line"]) for o in view["occurrences"]], [("usage.md", target)])
        self.assertFalse(self.graph()[0].deps)

    def test_selected_public_signature_discovers_scoped_uses_without_keywords(self):
        self.write("api.py", "def fetch(timeout=3): pass\n")
        self.write("other.py", "def fetch(): pass\n")
        self.write("guide.md", "请检查\nfetch.timeout 参数。\n\nCall `fetch` with `fetch.timeout`.\n")
        self.write("elsewhere.md", "fetch data.\n\n`timeout`\n\n`Fetch`\n\nother.fetch.timeout\n\n"
                   "fetch.timeout_ms\n\nfetch.timeout.more\n\n[fetch.timeout](other.md)\n\n"
                   "<!-- fetch.timeout -->\n\n~~~\nfetch.timeout\n~~~\n")
        self.write("secrets/key.md", "fetch.timeout\n")
        v, summary = reports.context(self.root, ["api.py"], query=":1")
        self.assertIn("Possible document uses", summary)
        docs = v["architecture"]["documents"]
        self.assertEqual(docs["search"]["kind"], "possible_code_usage")
        self.assertEqual(docs["search"]["declarations"], {"fetch": 2, "fetch.timeout": 1})
        self.assertTrue(docs["search"]["limited"])
        self.assertEqual([(o["file"], o["match_line"]) for o in docs["occurrences"]],
                         [("guide.md", 2), ("guide.md", 4)])
        self.assertEqual([m["kind"] for m in docs["occurrences"][0]["matches"]], ["prose"])
        self.assertEqual([m["declarations"] for m in docs["occurrences"][1]["matches"]], [2, 1])
        self.assertEqual(docs["impact"]["dependencies"], 0)
        self.assertFalse(self.graph()[0].deps)
        self.assertNotIn("search", self.view("api.py", "other.py", query=":1"))
        self.assertNotIn("search", self.view("api.py", query=":2"))

    def test_parameter_on_another_line_needs_its_owner_in_the_same_unit(self):
        self.write("api.py", "def fetch(\n    timeout=3,\n): pass\n")
        self.write("manual.md", "`timeout` for `send`.\n\n`fetch`\n\n`timeout`\n\n"
                   "For `fetch` set\n`timeout` in seconds.\n\nSet `fetch.timeout` to 10.\n")
        data = self.view("api.py", query=":2")
        self.assertEqual(data["search"]["declarations"], {"fetch.timeout": 1})
        self.assertEqual([(o["match_line"], o["matches"][0]["kind"]) for o in data["occurrences"]],
                         [(8, "co_mention"), (10, "inline_code")])

    def test_confirmed_use_reopens_on_change_and_pages_do_not_repeat(self):
        self.write("api.py", "PAGE_SIZE = 25\n")
        self.write("guide.md", "\n\n".join(f"PAGE_SIZE controls page {n}." for n in range(13)))
        first = self.view("api.py", query=":1")
        self.assertEqual(first["next_offset"], 12)
        last = self.view("api.py", query=":1", offset=12)
        self.assertEqual([o["line"] for o in last["occurrences"]], [25])
        dst = {"file": "api.py", "line": 1, "hash": first["code"][0]["hash"]}
        service.record_decisions(self.root, [decision(unit(self.view("guide.md"), "guide.md", 1), dst)])
        now = self.view("api.py", query=":1")
        self.assertEqual([o["line"] for o in now["occurrences"]], list(range(3, 26, 2)))
        self.assertFalse(now["search"]["more"])
        self.write("api.py", "PAGE_SIZE = 50\n")
        changed = self.view("api.py", query=":1")
        self.assertEqual(changed["occurrences"][0]["line"], 1)
        self.assertEqual(changed["relations"][0]["status"], "stale")

    def test_many_names_are_bounded_and_hidden_sources_do_not_trigger_discovery(self):
        self.write("api.py", "def save(" + ", ".join(f"opt{i}=0" for i in range(10)) + "): pass\n")
        self.write("settings.py", "SECRET_KEY = 123\n")
        self.write("guide.md", "save.opt0 and save.opt9.\n\nSECRET_KEY\n")
        data = self.view("api.py", query=":1")
        self.assertTrue(data["search"]["truncated"])
        self.assertTrue(data["search"]["limited"])
        self.assertEqual(len(data["search"]["declarations"]), 8)
        self.assertNotIn("search", self.view("settings.py", query=":1"))


class GroupedSearch(Knowledge):
    def test_task_words_reach_the_exact_setting_and_its_own_yaml_blocks(self):
        sample = "~~~yaml\nplugins:\n  - alpha\n~~~\n"
        self.write("a.md", "Add a new option.\n\n" * 20)
        self.write("b.md", "## plugins\n\n" + sample + "\n## Other\n\n" + sample)
        self.write("c.md", "## plugins\n\n" + sample.replace("plugins:", "plugins2:"))
        self.write("d.md", "## plugins\n\n" + sample[:-4])
        self.write("secrets.md", "## plugins\n\n" + sample)
        docs = self.view(query="Add a new option for plugins")
        row = docs["occurrences"][0]
        self.assertEqual((row["file"], row["line"], row["setting_examples"]),
                         ("b.md", 1, [{"start": 3, "end": 6}]))
        for page in ("c.md", "d.md"):
            item, = self.view(page, query="option for plugins")["occurrences"]
            self.assertNotIn("setting_examples", item)
        self.assertFalse(self.graph()[0].deps)

    def test_task_search_keeps_test_material_pageable_with_one_strong_pointer(self):
        self.write("docs/index.md", "# Overview\n")
        self.write("docs/tests/guide.md", "Automatic checks.\n\n" * 13)
        self.write("tests/README.md", "Automatic testing.\n")
        self.write("spec/usage.md", "Automatic handling.\n")
        self.write("tests/input.md", "Automatic links and protocols.\n\nAutomatic links.")
        self.write("tests/other.md", "Automatic links and protocols.")
        self.write("CHANGELOG.md", "Automatic links and protocols.")
        self.write("tests/secrets.md", "Automatic links and protocols.")
        query = "Automatic links protocols"
        data, summary = reports.context(self.root, (), query=query)
        first = data["architecture"]["documents"]
        self.assertEqual(first["test_hits"], [{"file": "tests/input.md", "line": 1}])
        self.assertEqual(first["manual_entry"], "docs/index.md")
        self.assertIn("test material", summary)
        self.assertNotIn("docs/index.md", {r["file"] for r in first["occurrences"]})
        last = self.view(query=query, offset=12)
        self.assertNotIn("test_hits", last)
        self.assertNotIn("next_offset", last)
        rows = first["occurrences"] + last["occurrences"]
        self.assertEqual(len({(r["file"], r["line"]) for r in rows}), 19)
        self.assertEqual({r["file"] for r in rows[:15]}, {"docs/tests/guide.md", "tests/README.md", "spec/usage.md"})
        self.assertTrue(all(r.get("test_material") for r in rows[15:-1]))
        self.assertTrue(rows[-1]["archive"])
        direct = self.view("tests/input.md", query=query)
        self.assertNotIn("manual_entry", direct)
        self.assertEqual([r["match_line"] for r in direct["occurrences"]], [1, 3])
        self.assertFalse(any("test_material" in r for r in direct["occurrences"]))
        self.write("docs/index.md", "Automatic links and protocols.\n")
        self.assertNotIn("manual_entry", self.view(query=query))

    def test_task_search_prefers_a_contiguous_phrase_over_incidental_substrings(self):
        self.write("a.md", "WikiLinks are automatically assigned a label in text.\n")
        self.write("b.md", "* __Automatic links__\n")
        docs = self.view(query="Recognize additional URL schemes in automatic links")
        self.assertEqual([r["file"] for r in docs["occurrences"]], ["b.md", "a.md"])

    def test_short_connective_does_not_promote_an_unrelated_phrase(self):
        self.write("a.md", "Support the existing ASGI adapter.")
        self.write("b.md", "Support for HTTP.")
        docs = self.view(query="Drop support for ASGI")
        self.assertEqual(docs["occurrences"][0]["file"], "a.md")

    def test_single_and_grouped_search_keep_test_material_before_archives(self):
        for path in ("__tests__/input.md", "guide.md", "test/data.txt", "history.md"):
            self.write(path, "Read `entry` in this guide.")
        for docs in (self.view(query="entry"), self.find(terms=[["Read"], ["`entry`"]])):
            rows = docs["occurrences"]
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[0]["file"], "guide.md")
            self.assertTrue(rows[-1]["archive"])
            self.assertTrue(all(r["test_material"] for r in rows[1:3]))
            self.assertNotIn("test_hits", docs)

    def test_task_query_prioritizes_inline_terms_across_pages_and_keeps_offsets(self):
        self.write("LICENSE.md", "To use this library.\n\n" * 26)
        self.write("docs/z.md", "To use it,\nreplace `read_lines` with `read_chunk`.\n")
        self.write("CHANGELOG.md", "To use `read_lines` with `read_chunk`.\n\n" * 16)
        self.write("secrets.md", "To use `read_lines` with `read_chunk`.\n")
        query = "To use this library we want to replace `read_lines` with `read_chunk`"
        pages = [self.view(query=query, offset=i)["occurrences"] for i in range(0, 43, 12)]
        hits = [(r["file"], r["match_line"]) for page in pages for r in page]
        self.assertEqual(hits, [("docs/z.md", 2)] + [("LICENSE.md", i) for i in range(1, 52, 2)]
                         + [("CHANGELOG.md", i) for i in range(1, 32, 2)])

    def test_chinese_task_can_name_inline_methods_without_spaces(self):
        self.write("guide.md", "保留 `open_file`。\n\n移除 `read_lines`。\n")
        docs = self.view(query="请更新`read_lines`的说明。")
        self.assertEqual([r["match_line"] for r in docs["occurrences"]], [3])

    def test_task_query_only_surfaces_named_arguments_in_calls(self):
        self.write("guide.md", "~~~py\nmax_items = 1\nrun(max_items == 1)\nrun(max_items_count=1)\n"
                   "run(one, max_items=2)\n~~~\n")
        docs = self.view(query="修正`max_items`参数")
        self.assertEqual([r["line"] for r in docs["example_hits"]], [5])
        self.assertFalse(docs["occurrences"])

    def test_related_manuals_require_distinct_examples_and_respect_scope(self):
        samples = ["```py\nx = %d\nprint(x)\n```\n\n" % i for i in range(3)]
        self.write("a.md", "# Needle\n\n" + "".join(samples))
        for name in ("b.md", "secrets.md", "CHANGELOG.md"):
            self.write(name, "# Other\n\n" + "".join(samples))
        self.write("repeat.md", samples[0].replace("0", "9") * 10)
        for data in (self.view(query="Needle"), self.find(terms=[["Needle"]])):
            peer, = data["related_manuals"]
            self.assertEqual((peer["source"], peer["file"], peer["shared"]), ("a.md", "b.md", 3))
        self.assertNotIn("related_manuals", self.view("a.md", query="Needle"))
        for i in range(100):
            self.write(f"common{i}.md", "".join(samples))
        self.assertNotIn("related_manuals", self.view(query="Needle"))

    def test_grouped_site_positions_are_scoped_to_current_search_page(self):
        self.write("mkdocs.yml", "nav:\n  - a.md\n  - b.md\n  - secrets.md\n")
        self.write("docs/a.md", "# One\n\n" + "Marker.\n\n" * 12)
        self.write("docs/b.md", "# Two\n\nMarker.\n")
        self.write("docs/secrets.md", "Marker.\n")
        first = self.find(terms=[["Marker"]])
        self.assertEqual(first["site_navigation"]["pages"], {"docs/a.md": {"site_line": 2, "site_group": 1}})
        self.assertNotIn("site_line", first["occurrences"][0])
        more = service.context(self.root, doc_terms=[["Marker"]], doc_offset=12)["architecture"]["documents"]
        self.assertEqual(set(more["site_navigation"]["pages"]), {"docs/b.md"})
        scoped = service.context(self.root, ["docs/b.md"], doc_terms=[["Marker"]])["architecture"]["documents"]
        self.assertNotIn("site_navigation", scoped)

    def test_grouped_navigation_collapses_contents_and_body_hits_without_changing_evidence(self):
        self.write("guide.md", "# Guide\n\n- [Alpha](#alpha)\n- [Billing](#billing)\n- [Gamma](#gamma)\n\n"
                   "## Alpha\n\n## Billing\n\nBilling is monthly.\n\n### Gamma\n")
        view = self.find(terms=[["Billing"]])
        self.assertEqual([r["line"] for r in view["occurrences"]], [4, 9, 11])
        self.assertEqual(view["sections"], [{"file": "guide.md", "heading_line": 9,
                                            "next_heading_line": 13, "toc_line": 4, "hits": [4, 9, 11]}])
        self.assertFalse(self.view(query="Billing").get("sections"))
        self.assertFalse(self.find(terms=[["missing"]]).get("sections"))

    def test_exact_api_reading_context_preserves_links_offsets_and_scope(self):
        body = ("# Query\n\nUse `.fetch()` to retry.\n\n示例：[文件](client.js)、[说明](guide.md)\n\n"
                "~~~js\nclient.fetch(123);\n~~~\n\n```console\nretrying\n```\n")
        self.write("client.js", "function fetch(id) {}\n")
        self.write("guide.md", body)
        self.write("CHANGELOG.md", body)
        self.write("old.md", body.replace("# Query", "# History"))
        self.write("secrets.md", body)
        self.write("other.md", body.replace("client.fetch(123)", "client.fetchMore(123)"))
        terms = [["`.fetch()`"], ["retry"]]
        data, summary = reports.context(self.root, ["client.js"], doc_terms=terms)
        docs = data["architecture"]["documents"]
        rows = {r["file"]: r for r in docs["occurrences"]}
        self.assertEqual(set(rows), {"guide.md", "CHANGELOG.md", "old.md", "other.md"})
        self.assertEqual([(name, row["example_context"]) for name, row in rows.items() if "example_context" in row],
                         [("guide.md", {"caption_line": 5, "line": 7, "example_end": 9, "transcript_line": 11, "end": 13})])
        self.assertIn("guide.md:5-9 adjacent example", summary)
        self.assertIn("output at 11-13", summary)
        self.assertEqual({(r["line"], r["end"]) for r in docs["units"]}, {(3, 3)})
        self.assertNotIn("123", str(rows["guide.md"]["example_context"]))
        self.assertEqual((self.root / "guide.md").read_bytes(), body.encode())
        self.assertFalse(self.find(terms=[["retrying"]])["occurrences"])

    def test_example_context_stops_at_other_prose_and_nonterminal_fences(self):
        claim = "See `Router`.\n\n"
        fence = "```js\nnew Router();\n```\n"
        terms = [["`Router`"]]
        for index, sep in enumerate(["## Elsewhere", "Nothing to do with this.", "Note: [link](a.md) is optional.",
                                     "<!-- omitted -->", "- another topic", "\n\n", "```js\nnew Routers();\n```"]):
            self.write(f"unrelated{index}.md", claim + sep + "\n\n" + fence)
        self.write("unclosed.md", claim + fence[:-4])
        self.write("long.md", claim + fence.replace("new", "x\n" * 48 + "new"))
        self.write("two.md", claim + fence + "\n" + fence)
        rows = self.find(terms=terms)["occurrences"]
        self.assertEqual(len(rows), 10)
        self.assertEqual([(r["file"], r["example_context"]) for r in rows if "example_context" in r],
                         [("two.md", {"line": 3, "end": 5})])
        self.assertFalse(any("example_context" in r for r in self.find(terms=[["See"]])["occurrences"]))

    def test_source_task_finds_exact_method_forms_with_document_scope_controls(self):
        self.write("lib/command.js", "export function fetch() {}\n")
        self.write("lib/config.js", "export const token = 1;\n")
        self.write("guide.md", "To retry, call\n`.fetch()` with `--offline`.\n")
        self.write("docs/api.md", "Retry using [`.fetch()`](guide.md) and `--offline`.\n")
        self.write("secrets.md", "Retry `.fetch()` with `--offline`.\n")
        self.write("skip.md", "\n\n".join("Retry `--offline` " + x for x in [
            "`.fetch(url)`", "`fetch()`", "`.Fetch()`", "`api.fetch()`", "`.fetch`",
            "`.fetch() || fallback`", "[text](api.md `.fetch()`)", "<!-- `.fetch()` -->"]))
        terms = [["retry"], ["`.fetch()`"], ["`--offline`"]]
        docs = self.find("lib/command.js", terms=terms)
        self.assertEqual(docs["search"]["scope"], "project_documents")
        self.assertEqual({o["file"] for o in docs["occurrences"]}, {"guide.md", "docs/api.md"})
        self.assertEqual([m["line"] for o in docs["occurrences"] if o["file"] == "guide.md"
                          for m in o["matches"]], [1, 2, 2])
        self.assertNotIn("maintenance", docs)
        for selection in (("lib",), ("lib/config.js",), ("missing.js",)):
            view = self.find(*selection, terms=terms)
            self.assertFalse(view["occurrences"])
            self.assertNotIn("scope", view["search"])
        view = self.find("lib/command.js", "docs", terms=terms)
        self.assertEqual([r["file"] for r in view["occurrences"]], ["docs/api.md"])
        self.assertFalse(self.graph()[0].deps)

    def test_task_phrases_prefer_manual_and_keep_history_in_page_order(self):
        self.write("CHANGELOG.md", "\n\n".join(f"Retry `client.send()` {i}" for i in range(14)))
        self.write("manual.md", "Retry `client.send()` with `-q`.\n")
        terms = [["retry"], ["`client.send()`"]]
        first = self.find(terms=terms)
        self.assertEqual(first["occurrences"][0]["file"], "manual.md")
        self.assertNotIn("archive", first["occurrences"][0])
        self.assertEqual(first["next_offset"], 12)
        last = self.find(terms=terms, offset=12)
        self.assertNotIn("next_offset", last)
        for page in (first, last):
            self.assertEqual([u["hash"] for u in page["units"]], [o["hash"] for o in page["occurrences"]])
        rows = first["occurrences"][1:] + last["occurrences"]
        self.assertTrue(all(r["archive"] for r in rows))
        self.assertEqual([r["line"] for r in rows], list(range(1, 28, 2)))
        self.assertEqual(len(self.find(terms=[["`-q`"]])["occurrences"]), 1)

    terms = [["免费用户", "免费账号"], ["导出", "下载"], ["每天", "一天"]]

    def find(self, *paths, terms=None, offset=0):
        v, summary = reports.context(self.root, paths, doc_terms=self.terms if terms is None else terms,
                                     doc_offset=offset)
        self.assertIn("phrase groups", summary)
        return v["architecture"]["documents"]

    def test_grouped_search_exposes_variants_and_negation_without_guessing_authority(self):
        for i in range(32):
            self.write(f"notes/{i:03}.md", f"免费用户查看第 {i} 条提醒。\n" if i % 2 else f"导出第 {i} 份付费记录。\n")
        self.write("faq.md", "免费账号一天能下载 5 份报表。\n")
        self.write("policy.md", "免费用户每天最多导出 3 次。\n")
        self.write("legacy.md", "免费用户\n每天不能导出报表。\n")
        self.write("sample.md", "免费用户每天查看账单。\n\n付费用户导出账单。\n")
        hits = []
        for offset in (0, 12, 24, 36):
            hits.extend(self.view(query="免费用户 免费账号 导出 下载", offset=offset)["occurrences"])
        self.assertEqual(len(hits), 37)
        v = self.find()
        self.assertEqual(v["search"]["kind"], "grouped_terms")
        self.assertEqual([o["file"] for o in v["occurrences"]], ["faq.md", "legacy.md", "policy.md"])
        self.assertEqual([m["line"] for m in v["occurrences"][1]["matches"]], [1, 2, 2])
        self.assertEqual([m["term_index"] for m in v["occurrences"][0]["matches"]], [1, 1, 1])
        self.assertEqual([r["hash"] for r in v["units"]], [o["hash"] for o in v["occurrences"]])
        self.assertNotIn("next_offset", v)
        self.assertFalse(self.graph()[0].deps)
        self.assertFalse(self.find("notes")["occurrences"])

    def test_task_query_keeps_example_pointers_separate_from_prose(self):
        block = "~~~js\nbus.on('task:*', receive)\nclient.publishItem('hidden-argument')\n~~~\n"
        self.write("CHANGELOG.md", "Deprecated.\n\n" * 14 + block)
        self.write("changelogs/CHANGELOG-v1.2.md", "Deprecated.\n\n" * 14 + block)
        self.write("docs/retired.md", "# Deprecated\n")
        self.write("README.md", block + "\n# History\n\n" + block)
        self.write("中文.md", block)
        self.write("secrets.md", block)
        self.write("noise.md", "~~~js\n// publishItem()\nclient.publishItems()\nbus.on('task:added', cb)\n~~~\n"
                               "\n~~~console\npublishItem()\n~~~\n\n~~~js\npublishItem()\n")
        for term, line in (("task:*", 2), ("publishItem", 3), (".publishItem()", 3)):
            data, summary = reports.context(self.root, [], query="deprecate " + term)
            d = data["architecture"]["documents"]
            self.assertEqual(d["occurrences"][0]["file"], "docs/retired.md")
            self.assertCountEqual([(r["file"], r["line"]) for r in d["example_hits"]],
                                  [("README.md", line), ("中文.md", line)])
            self.assertNotIn("hidden-argument", str(data) + summary)
            self.assertIn("example only", summary)
        self.assertEqual([r["file"] for r in self.view("中文.md", query="task:*")["example_hits"]], ["中文.md"])
        self.assertNotIn("example_hits", self.find(terms=[["publishItem"]]))
        self.assertFalse(self.graph()[0].deps)

    def test_example_query_respects_qualified_call_and_case(self):
        self.write("api.md", "~~~py\nnotapi.Client()\nother.api.Client()\napi.client()\napi.Client (42)\n~~~\n")
        for query in ("api.Client", "api.Client()"):
            hit, = self.view(query=query)["example_hits"]
            self.assertEqual(hit["line"], 5)
        self.assertNotIn("example_hits", self.view(query="api.*"))
        self.assertNotIn("example_hits", self.view(query="api.Clients"))

    def test_example_search_shares_a_bounded_page_across_manuals(self):
        self.write("a.md", "~~~py\nfetchData(1)\n~~~\n\n" * 15)
        self.write("b.md", "~~~py\nfetchData(2)\n~~~\n")
        docs = self.view(query="fetchData")
        self.assertEqual(len(docs["example_hits"]), 6)
        self.assertEqual([r["file"] for r in docs["example_hits"][:2]], ["a.md", "b.md"])
        self.assertTrue(docs["search"]["examples_limited"])
        self.assertFalse(docs["occurrences"])

    def test_explicit_inline_name_is_local_exact_and_preserves_witness_lines(self):
        self.write("rules.md", "完成检查后请修复\n所有 `blocking` 项。\n\n阻断时重查。\n")
        self.write("workflow.md", "`blocking` 非空时修复后重查。\n")
        terms = [["阻断", "blocking"], ["修复", "重查"]]
        self.assertEqual(len(self.find(terms=terms)["occurrences"]), 1)
        terms[0].append("`blocking`")
        rows = self.find(terms=terms)["occurrences"]
        self.assertEqual([(r["file"], r["line"]) for r in rows],
                         [("rules.md", 1), ("rules.md", 4), ("workflow.md", 1)])
        self.assertEqual(rows[0]["matches"][0], {"line": 2, "term_index": 2, "kind": "inline_code"})
        self.assertFalse(self.graph()[0].deps)

    def test_inline_field_excludes_destinations_comments_literals_and_partial_names(self):
        terms = [["`job.limit`"], ["retry"]]
        self.write("skip.md", "\n\n".join([
            "retry job.limit", "retry `Job.limit`", "retry `job.limit_ms`", "retry `job.limit = 50`",
            'retry [doc](a.md "`job.limit`")', "retry ![`job.limit`](a.png)",
            "retry <!-- `job.limit` -->", 'retry <span title="`job.limit`">x</span>',
            "~~~\nretry `job.limit`\n~~~", "retry\n\n`job.limit`", "retry \\`job.limit`"]))
        self.assertFalse(self.find(terms=terms)["occurrences"])
        self.write("guide.md", "\n\n".join(f"Retry {n} [``job.limit``](a.md)." for n in range(13)))
        first = self.find(terms=terms)
        self.assertEqual(first["next_offset"], 12)
        last = self.find(terms=terms, offset=12)
        self.assertEqual([r["line"] for r in last["occurrences"]], [25])

    def test_word_boundaries_markup_private_paths_and_scan_limits(self):
        terms = [["account", "visitor"], ["A+B", "download"]]
        self.write("ok.md", "Visitor may use A+B but cannot download a PDF.\n")
        self.write("other.md", "accounting: A+B\n\naccount: AAB\n\naccount: downloads\n")
        self.write("opaque.md", "<!-- account A+B -->\n\n~~~\naccount A+B\n~~~\n\naccount `A+B`\n")
        self.write("ref.md", "account [docs](download.md) https://example.org/download\n")
        self.write("passwords.md", "account download\n")
        self.write("large.md", "account download\n" + " " * 262144)
        result = self.find(terms=terms)
        self.assertEqual([o["file"] for o in result["occurrences"]], ["ok.md"])
        self.assertTrue(result["search"]["limited"])
        self.assertGreaterEqual(result["search"]["skipped"], 2)
        self.assertEqual(result["units"][0]["line"], 1)

    def test_wrapped_phrase_and_readable_link_label_keep_original_start_lines(self):
        self.write("one.md", "A free\naccount can [download](manual.md) files.\n")
        self.write("two.md", "A free account can [read](manual.md#download) files.\n")
        self.write("three.md", "A free\n\naccount can download files.\n")
        self.write("manual.md", "# Download\n")
        row, = self.find(terms=[["free account"], ["download"]])["occurrences"]
        self.assertEqual(row["file"], "one.md")
        self.assertEqual([item["line"] for item in row["matches"]], [1, 2])

    def test_group_only_uses_rendered_captions_never_addresses_examples_or_titles(self):
        cases = {
            "literal": "download",
            "linked": "[download](api/guide.md)",
            "alias": "[[manual|download]]",
            "wiki": "[[download]]",
            "caption": "[see [download] notes](manual.md)",
            "code": "``x` download``",
            "sample": "[`download`](manual.md)",
            "url": "[https://host/download](manual.md)",
            "ftp": "ftp://host/download",
            "wiki_url": "[[manual|https://host/download]]",
            "image": "![download](manual.png)",
            "nested_image": "[![download](manual.png)](example.md)",
            "address": "[read](attachments/charts(download).pdf)",
            "title": '[read](file.md "download (v2)")',
            "destination": "[see [notes] please](download.md)",
            "renamed": "[[download|read]]",
            "transclusion": "![[download|read]]",
            "annotation": "<a title='download >' href='x'>read</a>",
        }
        for name, phrase in cases.items():
            self.write(name + ".md", f"The account may {phrase}.\n")
        result = self.find(terms=[["account"], ["download"]])
        self.assertEqual([o["file"] for o in result["occurrences"]],
                         ["alias.md", "caption.md", "linked.md", "literal.md", "wiki.md"])
        self.assertFalse(any("prose_spans" in unit for unit in result["units"]))
        self.assertEqual(self.view("address.md", query="download")["occurrences"][0]["line"], 1)

    def test_multiline_reference_captions_preserve_lines_and_text_boundaries(self):
        self.write("terms.md", "A free [account][basic] may [download](assets/manual(2).md\n"
                               ' "premium (tier)")\nreports.\n\n[basic]: docs/basic.md\n')
        self.write("code.md", "A free `blocked` account may download reports.\n")
        v = self.find(terms=[["free account"], ["download"], ["reports"]])
        row, = v["occurrences"]
        self.assertEqual(row["file"], "terms.md")
        self.assertEqual([item["line"] for item in row["matches"]], [1, 1, 3])
        self.assertFalse(self.find(terms=[["account"], ["premium", "manual", "basic"]])["occurrences"])

    def test_complex_unit_is_reported_as_skipped_without_hiding_other_units(self):
        self.write("dense.md", "account download " + "`value` " * 1025 + "\n\naccount download\n")
        v = self.find(terms=[["account"], ["download"]])
        self.assertEqual([o["line"] for o in v["occurrences"]], [3])
        self.assertTrue(v["search"]["limited"])
        self.assertEqual((v["search"]["skipped_units"], v["search"]["skipped"]), (1, 0))
        self.assertEqual(len(self.view("dense.md", query="download")["occurrences"]), 2)

    def test_derived_term_lookup_ignores_links_and_code_but_keeps_unmarked_uses(self):
        self.write("definition.md", "download: 5\n")
        self.write("body.md", "``x` download``\n\n[download](docs/read(2).md)\n\n"
                              "[manual](docs/download(2).md)\n\nOrdinary download usage.\n")
        v = self.view("definition.md", query=":1")
        self.assertEqual([(o["file"], o["line"]) for o in v["occurrences"]], [("body.md", 7)])

    def test_group_pages_only_include_matching_units_and_preserve_original_hashes(self):
        for i in range(27):
            self.write(f"guides/{i:02}.md", f"# 规则 {i}\n\n免费用户每天导出上限为 {i} 次。\n\n无关说明。\n")
        self.write("elsewhere.md", "免费账号一天只能下载一次。\n")
        rows = []
        for offset in (0, 12, 24):
            v = self.find("guides", offset=offset)
            self.assertEqual(v.get("next_offset"), offset + 12 if offset != 24 else None)
            self.assertEqual([r["line"] for r in v["units"]], [3] * len(v["occurrences"]))
            rows.extend(v["occurrences"])
        self.assertEqual([r["file"] for r in rows], [f"guides/{i:02}.md" for i in range(27)])
        self.assertEqual(rows[0]["hash"], unit(self.view("guides/00.md"), "guides/00.md", 3)["hash"])
        self.assertFalse(self.find("guides", offset=99)["occurrences"])

    def test_invalid_phrase_groups_are_rejected_before_access(self):
        for terms in ([], [""], [[]], [[" "]], [["x\nx"]], [["x" * 97]], [[None]],
                      [["a"] * 9], [["a"]] * 7, [["a"] * 6] * 3):
            with self.subTest(terms=terms), self.assertRaisesRegex(service.ServiceError, "doc_terms"):
                service.context(self.root, doc_terms=terms)
        with self.assertRaisesRegex(service.ServiceError, "query"):
            service.context(self.root, query=":3", doc_terms=self.terms)
        self.assertFalse((self.root / "arch.yml").exists())
