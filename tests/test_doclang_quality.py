"""Offline acceptance cases. Run python -m tests.test_doclang_quality for JSON observations."""
import json
import unittest

from cleararch.core import doc_maintenance, service
from tests.test_doclang import Documents


# The expected editions are specified independently of DocLang's parser and preview.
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
            if p.is_file() and p != root / "arch.yml" and ".cleararch" not in p.relative_to(root).parts}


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
        self.assertEqual(docs("plan.md", query=":1")["unit_impact"]["dependencies"], 1)
        self.write("desktop.md", "免费用户每天都可以下载桌面客户端。\n")
        unaffected = docs("plan.md", query=":1")
        self.assertEqual(unaffected["relations"][0]["status"], "confirmed")
        self.assertEqual(unaffected["unit_impact"].get("review", {}).get("additional", 0), 0)
        self.write("plan.md", "免费用户每天最多导出四次报表。\n")
        changed = docs("plan.md", query=":1")
        self.assertEqual([(r["file"], r["status"]) for r in changed["relations"]], [("manual.md", "stale")])
        self.assertEqual(changed["unit_impact"]["review"]["additional"], 1)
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
