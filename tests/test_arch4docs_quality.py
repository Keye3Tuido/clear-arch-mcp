"""Offline acceptance cases. Run python -m tests.test_arch4docs_quality for JSON observations."""
import json
import unittest

from cleararch.core import doc_maintenance, service
from tests.test_arch4docs import Documents


# The expected editions are specified independently of Arch4Docs's parser and preview.
BILLING = "团队账户按月计费。"
WIKI = {
    "guide.md": ("# 账户指南\n\n## 计费\n\n团队账户按月计费。\n\n团队账户按月计费。\n\n"
                 "## 限制\n\n查看 `额度` 的余额。\n\n## 条款\n\n[详情](https://example.org/p?v=2#terms)\n"),
    "policy.md": "# Terms\n\n额度默认值为 5 次。\n\n仅限团队账户，教育账户除外。\n",
    "faq.txt": "团队账户按月计费。\n",
}
WIKI_EXPECTED = {
    **WIKI,
    "guide.md": ("# 账户指南\n\n## 计费\n\n团队账户按月计费。\n\n## 限制\n\n"
                 "查看 [`额度`](policy.md#terms) 的余额。\n\n## 条款\n\n[详情](https://example.org/p?v=2#terms)\n"),
}
RUNBOOK = {
    "restore.md": ("# 恢复\n\n1. 备份原件。\n2. 验证校验和。\n3. 仅在验证通过后替换。\n\n"
                   "警告：不得删除备份。\n\n警告：不得删除备份。\n\n"
                   "![界面](old.png?lang=zh#view)\n"),
    "media/ui.png": b"\x89PNG\r\n\x1a\n\x00\xff",
}
RUNBOOK_EXPECTED = {**RUNBOOK, "restore.md": RUNBOOK["restore.md"].replace("old.png", "media/ui.png")}

# Gold labels are deliberately separate from the query. A clock window is not a calendar day.
POLICIES = {
    "plan.md": "免费用户每天最多导出三次报表。\n",
    "manual.md": "免费用户每天最多导出五次报表。\n",
    "faq.md": "基础账户每隔二十四小时拥有三个下载配额。\n",
    "desktop.md": "免费用户每天都可以下载客户端。\n",
    "reset.md": "试用账号每天可以重置三次密码。\n",
}
REVIEW = {"manual.md", "faq.md"}
TERMS = [["免费用户", "基础账户"], ["每天", "二十四小时"], ["导出", "下载"]]


def encoded(book):
    return {path: content.encode() if isinstance(content, str) else content for path, content in book.items()}


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and p != root / "arch.yml" and not {".cleararch", ".git"}.intersection(p.relative_to(root).parts)}


def differences(actual, expected):
    return sorted(path for path in actual.keys() | expected.keys() if actual.get(path) != expected.get(path))


def measure(files):
    prose = [content for name, content in files.items() if name.endswith((".txt", ".md"))]
    metrics = {"text_bytes": sum(map(len, prose))}
    if "guide.md" in files:
        metrics["billing_copies"] = sum(content.count(BILLING.encode()) for content in prose)
        if "faq.txt" in files:
            metrics["direct_quota_link"] = ("[`额度`](policy.md#terms)".encode() in files["guide.md"]
                                            and files.get("policy.md") == WIKI["policy.md"].encode())
    if "restore.md" in files:
        metrics["screen_available"] = ("![界面](media/ui.png?lang=zh#view)".encode() in files["restore.md"]
                                       and files.get("media/ui.png") == RUNBOOK["media/ui.png"])
    return metrics


def emit(case, **data):
    if __name__ == "__main__":
        print(json.dumps({"case": case, **data}, ensure_ascii=True, sort_keys=True))


class LibraryQuality(Documents):
    def test_quota_change_prioritizes_contract_and_ambiguous_example(self):
        constants = "".join(f"VALUE_{i} = {i+1}\n" for i in range(20))
        book = {f"config{i}.md": f"VALUE_{i}: {i+1}\n" for i in range(20)}
        book.update({
            "config.py": constants + "EXPORT_LIMIT = 5\n",
            "policy.md": "EXPORT_LIMIT: 5\n\n教育账户除外。\n",
            "quick.md": "基础版每天最多导出 5 次（`EXPORT_LIMIT`）。\n\n[条款](https://example.org/?v=2#terms)\n",
            "legacy.md": "旧版每天最多导出 5 次。\n",
            "secrets.md": "`EXPORT_LIMIT`\n",
            "diagram.png": b"\x89PNG\r\n\x1a\n\x00\xff",
        })
        for name, body in book.items():
            self.write(name, body)
        self.commit()
        expected = {**book, "config.py": constants + "EXPORT_LIMIT = 10\n",
                    "policy.md": "EXPORT_LIMIT: 10\n\n教育账户除外。\n",
                    "quick.md": book["quick.md"].replace(" 5 ", " 10 ")}
        self.write("config.py", book["config.py"].replace("LIMIT = 5", "LIMIT = 10"))
        for report in (service.context(self.root), self.check(scope="changed")):
            work = report["architecture"]["documents"]["maintenance"]
            self.assertEqual((work["priority_total"], work["total"]), (2, 22))
            contract, example = work["items"][:2]
            self.assertEqual((contract["file"], contract["same_literal"]), ("policy.md", False))
            self.assertEqual((example["file"], example["status"], example["edited_name"]),
                             ("quick.md", "ambiguous", "EXPORT_LIMIT"))
            self.assertNotIn("target", example)
        for row in work["items"][:work["priority_total"]]:
            # Simulate the editor applying the approved value at the returned position.
            name = row["file"]
            lines = book[name].splitlines(keepends=True)
            lines[row["line"] - 1] = lines[row["line"] - 1].replace(" 5", " 10")
            self.write(name, "".join(lines))
        checked = self.check(scope="changed")["architecture"]["documents"]["maintenance"]
        self.assertTrue(next(r["same_literal"] for r in checked["items"] if r["file"] == "policy.md"))
        actual = snapshot(self.root)
        missed = differences(actual, encoded(expected))
        unexpected = set(differences(actual, encoded(book))) - {"config.py", "policy.md", "quick.md"}
        emit("quota", priority=work["priority_total"], total=work["total"],
             mismatched=missed, unexpected=sorted(unexpected))
        self.assertEqual(missed, [])
        self.assertFalse(self.graph()[0].deps)

    def test_formal_notation_in_a_heading_needs_evidence_before_repair(self):
        self.write("spec.md", "### [[Slot]]\n\nThe field is `[[Slot]]`.\n")
        self.write("wiki.md", "See [[Slot]].\n")
        def links():
            graph, _ = self.graph()
            return {f["file"]: f["detail"]["status"] for f in graph.facts if f["kind"] == "doc.link"}
        self.assertEqual(links(), {"spec.md": "ambiguous", "wiki.md": "missing-file"})
        d = service.context(self.root, ["spec.md"])["architecture"]["documents"]
        self.assertEqual(d["maintenance"]["items"][0]["action"], "disambiguate")
        self.write("Slot.md", "# Slot\n")
        self.assertEqual(links(), {"spec.md": "resolved", "wiki.md": "resolved"})

    def test_api_options_stay_opaque_but_do_not_hide_remaining_contracts(self):
        self.write("api.md", "# Manual\n\n::: package.events.on_build\n"
                   "    options:\n        sample: [demo](hidden.md)\n\n"
                   "## Events\n\n> #### custom_dir\n\nUses: [Terms](terms.md)\n")
        self.write("terms.md", "# Terms\n")
        self.write("guide.md", "[Events](api.md#events) and [option](api.md#custom_dir)\n")
        self.write("extension.md", "::: example.panel\n\n[hidden](hidden.md)\n\n:::\n")
        graph, issues = self.graph()
        self.assertFalse(issues)
        self.assertEqual([(e.src, e.dst) for e in graph.deps], [("api.md", "terms.md")])
        self.assertFalse(any(f["kind"] == "doc.unit" and f["detail"].get("title") == "custom_dir"
                             for f in graph.facts))

    def test_manual_index_and_reference_captions_supply_only_weak_evidence(self):
        self.write("lib.py", "class UploadError(Exception): pass\n")
        self.write("ref.md", "# UploadError\n")
        self.write("client.md", "See [the exception][err].\n\n[err]: ref.md#uploaderror\n")
        self.write("index.md", "* Public\n    * UploadError\n")
        self.write("indented.md", "    * UploadError\n")
        self.write("sample.md", "```\n* UploadError\n```\n")
        view = service.context(self.root, ["lib.py"], query="UploadError")["architecture"]["documents"]
        items = view["maintenance"]["items"]
        self.assertEqual({r["file"] for r in items}, {"ref.md", "client.md", "index.md"})
        self.assertEqual({r["action"] for r in items}, {"possible_use"})
        self.assertFalse(self.graph()[0].deps)

    def test_ordinary_change_surfaces_contract_even_with_a_different_task_identifier(self):
        self.write("lib.py", "LIMIT = 20\n")
        self.write("policy.md", "# Rate\n\nLIMIT: 20\n")
        self.write("guide.md", "Uses: [Rate](policy.md#rate)\n")
        self.commit()
        view = service.context(self.root, ["lib.py"], query="redirects")["architecture"]["documents"]
        self.assertEqual(view["maintenance"]["items"][0]["file"], "policy.md")
        self.write("lib.py", "LIMIT = 30\n")
        for report in (service.context(self.root), self.check(scope="changed")):
            items = report["architecture"]["documents"]["maintenance"]["items"]
            self.assertEqual([(p["file"], p["action"]) for p in items], [("policy.md", "compare")])
        view = service.context(self.root, ["policy.md"])["architecture"]["documents"]
        self.assertEqual(view["maintenance"]["items"][0]["action"], "constraint")
        self.assertEqual(view["impact"]["dependencies"], 1)

    def test_ordinary_symbol_lookup_includes_qualified_spellings_without_creating_edges(self):
        self.write("client.py", "class UploadError(Exception): pass\n")
        for i in range(15):
            self.write(f"guide{i}.md", "Catch `api.UploadError` here.\n")
        self.write("more.md", "Catch `OtherUploadError` here.\n")
        self.write("notes.md", "```py\nraise UploadError()\n```\n")
        def view(name, offset=0):
            return service.context(self.root, [name], query="UploadError",
                                   doc_offset=offset)["architecture"]["documents"]
        page = view("client.py")
        rows = page["maintenance"]["items"] + view("client.py", page["next_offset"])["maintenance"]["items"]
        self.assertEqual({x["file"] for x in rows}, {f"guide{i}.md" for i in range(15)})
        self.assertTrue(all(x["action"] == "possible_use" for x in rows))
        self.assertNotIn("maintenance", view("more.md"))
        self.assertFalse(self.graph()[0].deps)

    def test_plan_prioritizes_evidence_and_converges_after_verified_edits(self):
        self.write("README.md", "# Help\n\n[Join](join.md)\n\n![Logo](old.png)\n")
        self.write("logo.png", b"image")
        self.write("join.md", "# Join\n\nMembers pay annually.\n")
        self.write("fees.md", "# Fees\n\nMembers pay annually.\n")

        def plan():
            data = service.context(self.root, doc_plan=True)["architecture"]["documents"]
            self.assertNotIn("units", data)
            return data["plan"]

        original = snapshot(self.root)
        todo = plan()
        reachable_before = todo["reachable"]
        self.assertEqual(snapshot(self.root), original)
        self.assertEqual([i["action"] for i in todo["items"]], ["repair_reference", "review_copy", "review_access"])
        self.assertEqual((todo["reachable"], todo["selected_files"]), (2, 3))
        for name, options in [
            ("README.md", dict(actions=["repair"], moves={"old.png": "logo.png"})),
            ("join.md", dict(actions=["centralize"], start_line=3, canonical="fees.md")),
        ]:
            preview = doc_maintenance.organize(self.root, name, **options)
            doc_maintenance.organize(self.root, name, apply_token=preview["apply_token"], **options)
            self.assertLess(plan()["total"], todo["total"])
            todo = plan()
        self.assertEqual((todo["reachable"], todo["total"]), (3, 0))
        self.assertEqual((self.root / "logo.png").read_bytes(), b"image")
        self.assertEqual((self.root / "fees.md").read_bytes(), original["fees.md"])
        emit("plan", reachable_before=reachable_before, reachable_after=todo["reachable"], remaining=todo["total"])

    def test_access_uses_navigation_from_the_entry_even_with_scoped_queries(self):
        self.write("index.md", "# About\n\n[Topics](list.md)\n")
        self.write("list.md", "# List\n\n[Read](notes/found.md)\n")
        self.write("notes/found.md", "# Found\n\n## A\n\n## B\n\n## C\n")
        self.write("notes/lost.md", "# Lost\n\n[Cycle](cycle.md)\n")
        self.write("notes/cycle.md", "# Cycle\n\n[Lost](lost.md)\n")
        self.write("notes/order.md", "# Order\n\n## A\n\n1. Check\n2. Restore\n\n## B\n\n## C\n")
        view = service.context(self.root, ["notes"], doc_plan=True)["architecture"]["documents"]["plan"]
        self.assertEqual((view["selected_files"], view["reachable"]), (4, 1))
        self.assertEqual(view["counts"], {"review_access": 3, "outline": 1})
        rows = {r["file"]: r for r in view["items"]}
        self.assertEqual(rows["notes/found.md"]["action"], "outline")
        self.assertTrue(rows["notes/order.md"]["preserve_order"])
        self.assertFalse(self.graph()[0].deps)

    def test_plan_limits_pages_and_keeps_conflicts_ahead_of_layout(self):
        for i in range(25):
            self.write(f"pages/{i:02}.md", f"# Entry {i}\n\n[missing](gone{i}.pdf)\n")
        self.write("a.md", "quota: 1\n")
        self.write("b.md", "quota: 2\n")
        offset, rows = 0, []
        while True:
            docs = service.context(self.root, doc_plan=True, doc_offset=offset)["architecture"]["documents"]
            page = docs["plan"]
            self.assertTrue(page["consider_entry"])
            self.assertLessEqual(len(page["items"]), 12)
            rows.extend(page["items"])
            if "next_offset" not in docs:
                break
            self.assertEqual(docs["next_offset"], offset + 12)
            offset = docs["next_offset"]
        self.assertEqual([i["action"] for i in rows[:26]], ["repair_reference"] * 25 + ["compare"])
        self.assertEqual(len({i["file"] for i in rows[:25]}), 25)
        self.assertEqual(len(rows), page["total"])
        for options in ({"query": "quota"}, {"doc_terms": [["quota"]]}):
            with self.assertRaisesRegex(service.ServiceError, "doc_plan"):
                service.context(self.root, doc_plan=True, **options)

    def test_central_edition(self):
        book = {"policy.md": "# 计费规则\n\n团队账户按月计费。\n",
                "guide.md": "# 账户设置\n\n团队账户按月计费。\n\n检查账单时请核对币种。\n"}
        expected = {**book, "guide.md": "# 账户设置\n\n依据：[计费规则](policy.md#%E8%AE%A1%E8%B4%B9%E8%A7%84%E5%88%99)\n\n检查账单时请核对币种。\n"}
        before, after = self.edition(book, expected, "guide.md", actions=["centralize"],
                                     start_line=3, canonical="policy.md")
        self.assertEqual((before["billing_copies"], after["billing_copies"]), (2, 1))
        self.assertEqual([(d.src, d.dst) for d in self.graph()[0].deps], [("guide.md", "policy.md")])
        self.write("policy.md", "# 计费规则\n\n团队账户按季度计费。\n")
        view = service.context(self.root, ["policy.md"], query=":1")["architecture"]["documents"]
        self.assertEqual(view["unit_impact"]["dependencies"], 1)
        emit("central", before=before, after=after, affected=view["unit_impact"]["dependencies"])

    def edition(self, book, expected, path, **options):
        for name, value in book.items():
            self.write(name, value)
        before = snapshot(self.root)
        self.assertEqual(before, encoded(book))

        def plan(**extra):
            return doc_maintenance.organize(self.root, path, **options, **extra)

        preview = plan()
        self.assertEqual(preview, plan())
        self.assertEqual(snapshot(self.root), before)
        if preview["changes"]:
            self.assertEqual(plan(apply_token=preview["apply_token"])["status"], "applied")
        after = snapshot(self.root)
        self.assertEqual(differences(after, encoded(expected)), [])
        self.assertEqual(plan()["status"], "unchanged")
        self.assertEqual(snapshot(self.root), after)
        return measure(before), measure(after)

    def test_wiki_removes_local_copy_and_adds_direct_route(self):
        before, after = self.edition(WIKI, WIKI_EXPECTED, "guide.md")
        self.assertEqual((before["billing_copies"], after["billing_copies"]), (3, 2))
        self.assertFalse(before["direct_quota_link"])
        self.assertTrue(after["direct_quota_link"])
        self.assertFalse(self.graph()[0].deps)
        emit("wiki", before=before, after=after)

    def test_runbook_restores_asset_without_changing_the_procedure(self):
        before, after = self.edition(RUNBOOK, RUNBOOK_EXPECTED, "restore.md",
                                     actions=["repair"], moves={"old.png": "media/ui.png"})
        self.assertFalse(before["screen_available"])
        self.assertTrue(after["screen_available"])
        self.assertFalse(doc_maintenance.organize(self.root, "restore.md")["changes"])
        emit("runbook", before=before, after=after)

    def test_paraphrase_candidates_and_verified_change_are_separate(self):
        before, after = self.edition(POLICIES, POLICIES, "plan.md")

        def docs(*paths, **options):
            return service.context(self.root, paths, **options)["architecture"]["documents"]

        original = docs()
        candidates = original.get("candidates", [])
        self.assertNotIn("next_offset", original)
        self.assertEqual(original["totals"]["file"], len(POLICIES))
        comparison, = candidates
        self.assertEqual({comparison["file"], comparison["target"]}, {"manual.md", "plan.md"})
        review = docs("plan.md", query=":1")["quantity_review"]
        parallels = {row["file"] for row in review["items"]}
        self.assertEqual(review["window"], "每天")
        self.assertIn("faq.md", parallels)
        self.assertNotIn("desktop.md", parallels)
        self.assertEqual(next(row["window"] for row in review["items"] if row["file"] == "faq.md"),
                         "每隔二十四小时")

        def retrieval(**options):
            hits = docs(**options)
            self.assertFalse(hits["search"]["limited"])
            found = {o["file"] for o in hits["occurrences"]} - {"plan.md"}
            return {"found": sorted(found), "missed": sorted(REVIEW - found), "extra": sorted(found - REVIEW)}

        literal = retrieval(query="免费用户")
        grouped = retrieval(doc_terms=TERMS)
        self.assertFalse(grouped["missed"])
        self.assertNotIn("reset.md", grouped["found"])
        self.assertFalse(self.graph()[0].deps)

        def point(name):
            row, = [u for u in original["units"] if u["file"] == name]
            return {k: row[k] for k in ("file", "line", "hash")}

        # Only the manual is stipulated to use this policy. FAQ scope is unresolved.
        service.record_decisions(self.root, [{
            "rule": "CMP-06", "decision": "The manual uses the plan.",
            "reason": "The manual is assigned to this plan in the fixture, even if the values differ.",
            "doc_relations": [{"kind": "uses", "subject": "report exports",
                               "source": point("manual.md"), "target": point("plan.md")}]}])
        self.assertIn("compare", docs(doc_plan=True)["plan"]["counts"])
        self.assertEqual(docs("plan.md", query=":1")["unit_impact"]["dependencies"], 1)
        self.write("desktop.md", "免费用户每天都可以下载桌面客户端。\n")
        unaffected = docs("plan.md", query=":1")
        self.assertEqual(unaffected["relations"][0]["status"], "confirmed")
        self.assertEqual(unaffected["unit_impact"].get("review", {}).get("additional", 0), 0)
        self.write("plan.md", "免费用户每天最多导出四次报表。\n")
        changed = docs("plan.md", query=":1")
        self.assertEqual([(r["file"], r["status"]) for r in changed["relations"]], [("manual.md", "stale")])
        self.assertEqual(changed["unit_impact"]["review"]["additional"], 1)
        self.assertEqual(docs(doc_plan=True)["plan"]["items"][0]["action"], "recheck_relation")
        emit("policy", before=before, after=after, automatic_candidates=len(candidates), expected=sorted(REVIEW),
             literal=literal, grouped=grouped, parallels=sorted(parallels),
             review_after_change=changed["unit_impact"]["review"]["additional"])

    def test_field_control_detects_a_different_value_but_not_a_unit_conversion(self):
        settings = {"spec.md": "export_limit: 3\n\ntimeout: 60 s\n",
                    "guide.txt": "export_limit: 5\n\ntimeout: 1 min\n"}
        before, after = self.edition(settings, settings, "spec.md")
        docs = service.context(self.root)["architecture"]["documents"]
        self.assertEqual(docs["totals"]["definition"], 4)
        self.assertEqual(docs["totals"]["candidate"], 1)
        row, = docs["candidates"]
        self.assertEqual({row["file"], row["target"]}, set(settings))
        self.assertEqual(row["subject"], "export_limit (definition)")
        self.assertFalse(self.graph()[0].deps)
        emit("fields", before=before, after=after, automatic_candidates=1, subject=row["subject"])

    def test_loss_controls_fail_even_when_the_result_is_shorter(self):
        for fixture, name, old, new in [
            (WIKI_EXPECTED, "policy.md", "教育账户除外", ""),
            (WIKI_EXPECTED, "policy.md", "5 次", "6 次"),
            (WIKI_EXPECTED, "guide.md", "?v=2#terms", ""),
            (WIKI_EXPECTED, "guide.md", "#terms", "#other"),
            (RUNBOOK_EXPECTED, "restore.md", "1. 备份原件。\n2. 验证校验和。", "1. 验证校验和。\n2. 备份原件。"),
            (RUNBOOK_EXPECTED, "restore.md", "不得", ""),
            (RUNBOOK_EXPECTED, "restore.md", "警告：不得删除备份。\n\n", ""),
        ]:
            with self.subTest(name=name, old=old):
                gold = encoded(fixture)
                bad = {**gold, name: gold[name].replace(old.encode(), new.encode(), 1)}
                self.assertLessEqual(measure(bad)["text_bytes"], measure(gold)["text_bytes"])
                self.assertEqual(differences(bad, gold), [name])
        gold = encoded(RUNBOOK_EXPECTED)
        for damaged in ({"restore.md": gold["restore.md"]}, {**gold, "media/ui.png": b"wrong"}):
            self.assertEqual(differences(damaged, gold), ["media/ui.png"])
            self.assertFalse(measure(damaged)["screen_available"])


if __name__ == "__main__":
    unittest.main()
