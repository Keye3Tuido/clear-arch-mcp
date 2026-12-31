"""Changes should reveal review work without manufacturing architecture dependencies."""
from cleararch.adapters import reports
from cleararch.core import service
from tests.test_core import git
from tests.test_doclang import Documents
from tests.test_doclang_semantics import decision, unit


class ReviewRoutes(Documents):
    def view(self, *paths, query="", offset=0):
        data, _ = reports.context(self.root, paths, query=query, doc_offset=offset)
        return data["architecture"]["documents"]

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
