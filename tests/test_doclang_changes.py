"""Changes should reveal review work without manufacturing architecture dependencies."""
from itertools import combinations, product

from cleararch.adapters import reports
from cleararch.core import service
from cleararch.domain import knowledge
from tests.test_core import git
from tests.test_doclang import Documents
from tests.test_doclang_semantics import decision, unit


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
