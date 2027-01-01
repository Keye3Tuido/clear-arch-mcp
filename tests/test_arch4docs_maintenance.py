"""Plans bind reviewed source bytes, linked resources and the requested destination."""
import hashlib
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from cleararch.adapters import reports
from cleararch.core import service
from cleararch.infra import storage
from tests.test_arch4docs import Documents
from tests.test_arch4docs_semantics import decision, unit
from tests.test_core import git


class Centralize(Documents):
    statement = "Members pay annually."

    def plan(self, **options):
        return reports.organize(self.root, "web/guide.md", actions=["centralize"], canonical="core/Plan A.md",
                                start_line=3, **options)[0]

    def test_stale_target_export_and_replay(self):
        src = self.write("web/guide.md", b"\xef\xbb\xbf# Guide\r\n\r\nMembers pay annually.\r\n")
        destination = self.write("core/Plan A.md", "# Fees\n\nMembers pay annually.\n")
        before = src.read_bytes()
        token = self.plan()["apply_token"]
        destination.write_text("# Membership\n\nMembers pay annually.\n", encoding="utf-8")
        with self.assertRaisesRegex(service.ServiceError, "stale"):
            self.plan(apply_token=token)
        self.assertEqual(src.read_bytes(), before)
        expected = b"\xef\xbb\xbf# Guide\r\n\r\nUses: [Membership](../core/Plan%20A.md#membership)\r\n"
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp).resolve() / "edition"
            preview = self.plan(output_dir=str(folder))
            self.plan(apply_token=preview["apply_token"], output_dir=str(folder))
            self.assertEqual((folder / "web/guide.md").read_bytes(), expected)
            self.assertEqual((folder / "core/Plan A.md").read_bytes(), destination.read_bytes())
            self.assertEqual(src.read_bytes(), before)
        self.plan(apply_token=self.plan()["apply_token"])
        self.assertEqual(src.read_bytes(), expected)
        self.assertEqual(self.plan()["status"], "unchanged")

    def test_unsafe_or_uncertain_targets_preserve_source(self):
        src = self.write("web/guide.md", "# Guide\n\nMembers pay annually.\n")
        for target in ["# Fees\n\nMembers pay monthly.", "Members pay annually.",
                       "# Fees\n\nMembers pay annually.\n\nMembers pay annually.",
                       "# Fees\n\nMembers pay annually.\n\n## Fees\n\nOther.",
                       "# Fees\n\nMembers pay annually.\n\nWarning: never delete.",
                       "# Fees\n\nMembers pay annually.\n\nExcept guests.",
                       "# Fees\n\nMembers pay annually.\n\nUses: [guide](../web/guide.md)"]:
            with self.subTest(target=target), self.assertRaises(service.ServiceError):
                self.write("core/Plan A.md", target)
                self.plan()
        self.assertEqual(src.read_bytes(), b"# Guide\n\nMembers pay annually.\n")

    def test_inbound_dependency_local_exceptions_and_architecture_boundary(self):
        self.write("web/guide.md", "# Guide\n\nMembers pay annually.\n")
        self.write("core/Plan A.md", "# Fees\n\nMembers pay annually.\n")
        self.write("web/help.md", "Uses: [guide](guide.md#guide)\n")
        with self.assertRaisesRegex(service.ServiceError, "other readers"):
            self.plan()
        self.write("web/help.md", "# Help\n")
        self.write("web/guide.md", "# Guide v2\n\nMembers pay annually.\n")
        with self.assertRaisesRegex(service.ServiceError, "local scope"):
            self.plan()
        self.write("web/guide.md", "# Guide\n\nMembers pay annually.\n")
        self.write("core/public.md", "# Public\n")
        service.layout(self.root, updates=[{"component": "core", "public": ["core/public.md"]}], confirm=True)
        with self.assertRaisesRegex(service.ServiceError, "DEP-08"):
            self.plan()

    def test_keep_steps_anchors_definitions_and_existing_reviews(self):
        for line in ["1. Save files.", "Warning: do not proceed.", "limit: 3", "See [fees](fees.md).",
                     "First back up the account.", "`code`", "Members pay annually.\nwith an exception."]:
            with self.subTest(line=line), self.assertRaises(service.ServiceError):
                self.write("core/Plan A.md", "# Fees\n\n" + line)
                self.write("web/guide.md", "# Guide\n\n" + line)
                self.plan()
        self.write("core/Plan A.md", "# Fees\n\n" + self.statement)
        self.write("web/guide.md", "# Guide\n\n" + self.statement)
        view = service.context(self.root)["architecture"]["documents"]
        service.record_decisions(self.root, [decision(unit(view, "web/guide.md", 3),
                                                      unit(view, "core/Plan A.md", 3), "independent")])
        with self.assertRaises(service.ServiceError):
            self.plan()


class Maintenance(Documents):
    def test_lazy_continuations_are_not_independent_repetitions(self):
        for lead in ("> 草案称：", "- 本地套餐", "1. 本地套餐", "> - 本地套餐"):
            with self.subTest(lead=lead):
                raw = f"# 条件\n\n{lead}\n税率为 5%。\n\n税率为 5%。\n"
                path = self.write("guide.md", raw)
                self.assertEqual(self.plan("guide.md")["status"], "unchanged")
                self.assertEqual(path.read_bytes(), raw.encode())

    def test_numbered_headings_cannot_reverse_steps(self):
        for left, right in (("1. 备份", "2. 恢复"), ("1、备份", "2、恢复"), ("一、备份", "二、恢复"),
                            ("Day 1", "Day 2"), ("第 1 天", "第 2 天"), ("1) Export", "2) Import")):
            with self.subTest(left=left):
                raw = f"# 数据库迁移\n\n## {left}\n\n导出数据。\n\n## {right}\n\n导入数据。\n"
                path = self.write("guide.md", raw)
                units = service.context(self.root)["architecture"]["documents"]["units"]
                order = [u["section"] for u in units if u.get("level") == 2][::-1]
                with self.assertRaisesRegex(service.ServiceError, "order"):
                    self.plan("guide.md", actions=["reorder"], section_order=order)
                self.assertEqual(path.read_bytes(), raw.encode())

    def test_export_all_rendered_media_in_lists_captions_and_multiline_targets(self):
        cases = [
            "1. Open the app.\n\n    ![Panel](panel.png)", "- Open.\n\n    ![Panel](panel.png)",
            "1. Open.\n\n   ![Panel](panel.png)", "1. Open.\n\n    [Panel](panel.png)",
            "1. Open.\n\n    [label]: panel.png\n\n    ![Panel][label]",
            "![Open `]` now](panel.png)", '![Open](panel.png "label with (")',
            '![Open](panel.png "label with )")', '[`open` <img src="panel.png">](https://example.org/)',
            '[<img src="panel.png">](https://example.org/)', "![x](<panel.png>)", "![x](\n    panel.png\n)",
            "`<a id=\"abc\">` ![x](panel.png)", "![Panel][id]\n\n[id]:\n  <panel.png>",
            '![Panel][id]\n\n[id]: panel.png "title"', "![Panel](panel.png)",
            "- Topic\n    - Setup\n\n      ![Nested](panel.png)",
            "> ![Panel](\npanel.png\n)", "a <!-- start\n -->\n    ![panel](panel.png)",
            '![Plot](panel.png "%s")' % ("x" * 8192), '<img alt="x <code>" src="panel.png">',
        ]
        data = b"\x89PNG\r\n\x1a\n\xff"
        self.write("panel.png", data)
        with tempfile.TemporaryDirectory() as tmp:
            for i, body in enumerate(cases):
                with self.subTest(body=body):
                    raw = (body + "\n").encode()
                    src = self.write("guide.md", raw)
                    out = Path(tmp).resolve() / str(i)
                    plan = self.plan("guide.md", output_dir=str(out))
                    self.assertEqual(plan["resources"], ["guide.md", "panel.png"])
                    self.plan("guide.md", output_dir=str(out), apply_token=plan["apply_token"])
                    self.assertEqual((out / "panel.png").read_bytes(), data)
                    self.assertEqual((out / "guide.md").read_bytes(), raw)
                    self.assertEqual(src.read_bytes(), raw)

    def test_list_relative_code_and_repair_positions(self):
        body = ("1. Open.\n\n    [panel]: old.png\n\n    ![Panel][panel]\n\n"
                "    ```md\n    ![literal](old.png)\n    ```\n\n"
                "        ![literal](old.png)\n\n"
                "    [<img src=\"old.png\">](https://example.org/)\n")
        path = self.write("guide.md", body)
        self.write("updated.png", b"asset")
        args = {"actions": ["repair"], "moves": {"old.png": "updated.png"}}
        plan = self.plan("guide.md", **args)
        self.assertEqual(len(plan["changes"]), 2)
        self.plan("guide.md", apply_token=plan["apply_token"], **args)
        expected = body.replace(": old.png", ": updated.png").replace('src="old.png"', 'src="updated.png"')
        self.assertEqual(path.read_bytes(), expected.encode())
        self.assertFalse(self.graph()[1])

    def test_repair_wrapped_targets_ignores_literal_attribute_values_and_raw_markdown(self):
        body = ('<div>\n![Example](old.png)\n<img title="try src=old.png " src="old.png">\n</div>\n\n'
                '> ![Plot](\n>   old.png\n> )\n\n'
                '![panel image]\n\n[panel\nimage]: old.png\n')
        path = self.write("guide.md", body)
        self.write("new.png", b"asset")
        options = {"actions": ["repair"], "moves": {"old.png": "new.png"}}
        plan = self.plan("guide.md", **options)
        self.assertEqual([c["line"] for c in plan["changes"]], [3, 7, 13])
        self.plan("guide.md", apply_token=plan["apply_token"], **options)
        expected = body.replace('src="old.png"', 'src="new.png"').replace(" old.png\n", " new.png\n")
        self.assertEqual(path.read_bytes(), expected.encode())
        self.assertFalse(self.graph()[1])

    def test_markup_in_titles_and_image_descriptions_is_literal(self):
        body = ('![<a id="alt">](panel.png "<!--")\n\n'
                '![x](panel.png "text\n    <code>")\n\n'
                '![x](\n  panel.png\n  "<!--")\n\n'
                '![<span id="label">][ref]\n\n[ref]: panel.png "<code>"\n\n'
                """[<span id="real">Read</span>](panel.png "<a id='example'>")\n\n"""
                '![ignored](bad.png "start\n<!-- stops the paragraph -->")\n\n'
                '![last](second.png)\n')
        path = self.write("guide.md", body)
        self.write("panel.png", b"first")
        self.write("second.png", b"second")
        graph, issues = self.graph()
        self.assertFalse(issues)
        anchors = [f["detail"]["name"] for f in graph.facts if f["kind"] == "doc.anchor"]
        self.assertEqual(anchors, ["real"])
        targets = [f["detail"]["target"] for f in graph.facts if f["kind"] == "doc.link"]
        self.assertEqual(targets, ["panel.png"] * 6 + ["second.png"])
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp).resolve() / "book"
            plan = self.plan("guide.md", output_dir=str(out))
            self.assertEqual(plan["resources"], ["guide.md", "panel.png", "second.png"])
            self.plan("guide.md", output_dir=str(out), apply_token=plan["apply_token"])
            self.assertEqual((out / "guide.md").read_bytes(), path.read_bytes())

    def test_repair_include_keeps_prefix_and_both_selectors(self):
        original = b"# Guide\r\n\r\n{* ./demo/old.py ln[1:2,4] hl[2] *}\r\n"
        src = self.write("docs/guide.md", original)
        self.write("new/item.py", "a = 1\nb = 2\nc = 3\nd = 4\n")
        args = {"actions": ["repair"], "moves": {"demo/old.py": "new/item.py"}}
        plan = self.plan("docs/guide.md", **args)
        self.assertEqual(src.read_bytes(), original)
        self.plan("docs/guide.md", apply_token=plan["apply_token"], **args)
        self.assertEqual(src.read_bytes(), original.replace(b"demo/old.py", b"new/item.py"))

    def test_repair_include_keeps_project_relative_path_and_highlights(self):
        src = self.write("docs/guide.md", b"# Guide\r\n\r\n{* demo/old.py hl[1,2:3] *}\r\n")
        self.write("new/item.py", "a = 1\nb = 2\nc = 3\n")
        args = {"actions": ["repair"], "moves": {"demo/old.py": "new/item.py"}}
        plan = self.plan("docs/guide.md", **args)
        self.assertEqual(set(plan["resources"]), {"docs/guide.md", "new/item.py"})
        self.plan("docs/guide.md", apply_token=plan["apply_token"], **args)
        self.assertEqual(src.read_bytes(), b"# Guide\r\n\r\n{* new/item.py hl[1,2:3] *}\r\n")

    def test_repair_changes_only_destinations_and_reuses_reference_definitions(self):
        original = """# Guide

Uses: [old.md](old.md?lang=zh#terms "Read this")

[![image](old.png)](old.md#terms)
![icon][pic]
[pic]:
  <old.png>
<img src="old.png" srcset="old.png 1x, large.png 2x">
![[old#terms|terms]]
https://example.org/old.md
`[sample](old.md)`
<!-- [draft](old.md) -->
"""
        src = self.write("docs/guide.md", b"\xef\xbb\xbf" + original.replace("\n", "\r\n").encode())
        self.write("docs/large.png", b"unmoved")
        self.write("domain/rules.md", "# Terms\n")
        img = self.write("media/a 1.png", b"img")
        old = src.read_bytes()
        args = {"actions": ["repair"], "moves": {"docs/old.md": "domain/rules.md", "docs/old.png": "media/a 1.png"}}
        p = self.plan("docs/guide.md", **args)
        self.assertEqual(src.read_bytes(), old)
        self.assertEqual(len(p["changes"]), 7)
        self.assertEqual(set(p["resources"]), {"docs/guide.md", "domain/rules.md", "media/a 1.png"})
        img.write_bytes(b"other")
        with self.assertRaisesRegex(service.ServiceError, "stale"):
            self.plan("docs/guide.md", apply_token=p["apply_token"], **args)
        self.assertEqual(src.read_bytes(), old)
        img.write_bytes(b"img")
        self.plan("docs/guide.md", apply_token=p["apply_token"], **args)
        expected = old.replace(b"(old.md?", b"(../domain/rules.md?").replace(
            b"(old.md#", b"(../domain/rules.md#").replace(b"old.png", b"../media/a%201.png").replace(
            b"[[old#", b"[[../domain/rules.md#")
        self.assertEqual(src.read_bytes(), expected)
        self.assertFalse(self.graph()[1])
        self.assertEqual(self.plan("docs/guide.md", **args)["status"], "unchanged")

    def test_repair_rejects_unverifiable_paths_ranges_and_anchors(self):
        src = self.write("page.md", "[a](lost.md#topic)\n\n[ok](keep.md)\n")
        old = src.read_bytes()
        self.write("keep.md", "# Topic")
        self.write("new.md", "# Not the same anchor")
        self.write("binary.md", b"\xff")
        self.write("new.py", "limit = 20\n")
        for moves in ({}, {"lost.md": "new.md"}, {"lost.md": "missing.md"},
                      {"lost.md": "../keep.md"}, {"/lost.md": "keep.md"}, {"lost.md": ".hidden"},
                      {"lost.md": "binary.md"}):
            with self.subTest(moves=moves), self.assertRaises(service.ServiceError):
                self.plan("page.md", actions=["repair"], moves=moves)
        self.assertEqual(src.read_bytes(), old)
        self.assertEqual(self.plan("page.md", actions=["repair"], moves={"keep.md": "new.md"})["status"],
                         "unchanged")
        self.write("page.md", "[config](old.py#L1-L5)")
        with self.assertRaisesRegex(service.ServiceError, "anchor"):
            self.plan("page.md", actions=["repair"], moves={"old.py": "new.py"})
        self.assertEqual(src.read_bytes(), b"[config](old.py#L1-L5)")

    def test_repair_can_export_a_linked_copy_without_rewriting_the_original(self):
        src = self.write("index.md", "![pic](old.jpg)\n")
        self.write("photo.jpg", b"photo")
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp).resolve() / "new"
            kw = {"actions": ["repair"], "moves": {"old.jpg": "photo.jpg"}, "output_dir": str(dest)}
            p = self.plan("index.md", **kw)
            self.plan("index.md", apply_token=p["apply_token"], **kw)
            self.assertEqual(src.read_bytes(), b"![pic](old.jpg)\n")
            self.assertEqual((dest / "index.md").read_bytes(), b"![pic](photo.jpg)\n")
            self.assertEqual((dest / "photo.jpg").read_bytes(), b"photo")

    def test_inline_comments_and_condition_or_time_context_protect_repetition(self):
        for opening in ("Notes <!--", "第 1 步", "如果成功", "2025-03-01", "At 15:30", "Only if allowed"):
            content = f"{opening}\n\nRecord the result.\n\nRecord the result.\n\n"
            if "<!--" in opening:
                content += "--> [visible](next.md)\n"
            path = self.write("guard.md", content)
            with self.subTest(opening=opening):
                self.assertEqual(self.plan("guard.md")["status"], "unchanged")
                self.assertEqual(path.read_bytes(), content.encode())

    def test_unreadable_journal_cannot_remove_semantic_guards(self):
        src = self.book()
        old = src.read_bytes()
        plan = self.plan()
        self.write(".cleararch/decisions.jsonl", b"broken")
        with self.assertRaisesRegex(service.ServiceError, "decision journal"):
            self.plan(apply_token=plan["apply_token"])
        self.assertEqual(src.read_bytes(), old)

    def test_opaque_blocks_and_temporal_lists_preserve_repetition(self):
        for opening, closing in (("<pre>", "</pre>"), ("<script>", "</script>"), ("$$", "$$"),
                                 (":::warning", ":::"), ("{% raw %}", "{% endraw %}"),
                                 ("---", ""), ("- 先打开阀门，再观察压力。", ""), ("- Before retrying", "")):
            content = f"{opening}\n\nTick.\n\nTick.\n\n{closing}\n"
            path = self.write("guard.md", content)
            with self.subTest(opening=opening):
                self.assertFalse(self.plan("guard.md")["changes"])
                self.assertEqual(path.read_bytes(), content.encode())

    def test_unknown_dependencies_and_absolute_paths_prevent_incomplete_copies(self):
        self.write("legacy.md", b"\xff")
        self.write("photo.jpg", b"image")
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp).resolve() / "new"
            for content in ("[chapter](legacy.md)", "![pic](/photo.jpg)", "[doc](file:///D:/doc.md)",
                            "See file:///D:/doc.md", "[photo](C:/photos/sun.jpg)",
                            "---\ncover: photo.jpg\n---\n# Book", ":::include external.md\n:::"):
                self.write("page.md", content)
                with self.subTest(content=content), self.assertRaisesRegex(service.ServiceError, "complete export"):
                    self.plan("page.md", output_dir=str(dest))
                self.assertFalse(dest.exists())

    def test_cannot_invalidate_a_reviewed_claim_in_the_same_section(self):
        self.write("terms.md", "# Terms\nQuota: 5\n")
        self.write("notes.md", "# Notes\nThis uses the quota.\n\nDouble.\n\nDouble.\n")
        v = service.context(self.root)["architecture"]["documents"]
        service.record_decisions(self.root, [decision(unit(v, "notes.md", 2), unit(v, "terms.md", 2))])
        with self.assertRaisesRegex(service.ServiceError, "semantic"):
            self.plan("notes.md")
        self.assertEqual(len(self.graph()[0].deps), 1)

    def test_preserves_non_generated_assessment_file(self):
        path = self.write("docs/adr/architecture-assessment.md", "Hand-written notes.")
        self.write("index.md", "# Library")
        result = service.check(self.root, refresh_adr=True)
        self.assertEqual(path.read_bytes(), b"Hand-written notes.")
        self.assertTrue(any("cannot update" in s for s in result["notes"]))

    def test_reviewed_section_order_preserves_prose_and_attachments(self):
        src = self.write("index.md", "# 词典\n\n## 附录\n\n![图](chart.png)\n\n## 定义\n\n额度不超过 5 次。")
        self.write("chart.png", b"\xff")
        args = {"actions": ["reorder"], "section_order": ["定义", "附录"]}
        p = self.plan("index.md", **args)
        self.assertEqual(p["changes"][0]["action"], "reorder")
        self.plan("index.md", apply_token=p["apply_token"], **args)
        self.assertEqual(src.read_text(encoding="utf-8"), "# 词典\n\n## 定义\n\n额度不超过 5 次。\n\n"
                         "## 附录\n\n![图](chart.png)\n\n")
        self.assertEqual(self.plan("index.md", **args)["status"], "unchanged")
        self.assertFalse(self.graph()[1])

    def test_cannot_reorder_an_incomplete_or_ordered_set_of_sections(self):
        for body in ("1. First", "前提：已授权", "~~~\nmetadata\n~~~", "### Nested", "[x](#b)", "Then stop."):
            doc = self.write("i.md", f"# X\n\n## A\n\n{body}\n\n## B\n\nFact\n")
            old = doc.read_bytes()
            for order in (["b"], ["b", "b"], ["b", "a"]):
                with self.subTest(body=body, order=order), self.assertRaises(service.ServiceError):
                    self.plan("i.md", actions=["reorder"], section_order=order)
                self.assertEqual(doc.read_bytes(), old)

    def plan(self, name="docs/指南.md", **kwargs):
        return reports.organize(self.root, name, **kwargs)[0]

    def book(self):
        self.write("docs/规则 书.md", "# 规范\n## 限制\n额度默认值为 5 次。\n")
        self.write("附件/图.png", b"\0\x01\xff")
        self.write("docs/other.md", "# More\n[返回](指南.md)\n![图](../附件/图.png)\n")
        src = """# 使用指南

## 范围

账户按月计费。

账户按月计费。

## 账单

检查 `额度` 的余额。

## 详情

[网站](https://example.invalid/?x=1&y=2#intro)
[附录][details]

[details]: other.md
"""
        return self.write("docs/指南.md", b"\xef\xbb\xbf" + src.replace("\n", "\r\n").encode())

    def test_one_reviewed_application_is_byte_stable_and_preserves_resources(self):
        src = self.book()
        old = src.read_bytes()
        actions = ["link", "outline", "deduplicate"]
        p = self.plan(actions=actions)
        self.assertEqual(src.read_bytes(), old)
        self.assertEqual(p, self.plan(actions=actions))
        self.assertEqual([d["action"] for d in p["changes"]], ["outline", "deduplicate", "link"])
        r = self.plan(actions=actions, apply_token=p["apply_token"])
        self.assertEqual(r["status"], "applied")
        new = src.read_bytes()
        self.assertEqual(hashlib.sha256(new).hexdigest(), p["after"])
        self.assertTrue(new.startswith(b"\xef\xbb\xbf# "))
        self.assertNotIn(b"\n", new.replace(b"\r\n", b""))
        self.assertEqual(new.count("账户按月计费。".encode()), 1)
        self.assertIn("[`额度`](".encode(), new)
        self.assertTrue(new.endswith(old[old.index("[网站]".encode()):]))
        self.assertFalse(self.graph()[1])
        self.assertFalse(self.graph()[0].deps)
        repeat = self.plan(actions=actions)
        self.assertEqual(repeat["status"], "unchanged")
        self.assertFalse(repeat["changes"])
        self.assertNotIn("apply_token", repeat)
        self.assertFalse(list(src.parent.glob("*.tmp")))

    def test_export_follows_transitive_links_and_never_replaces_a_directory(self):
        src = self.book()
        old = src.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp).resolve() / "copy"
            p = self.plan(output_dir=str(out))
            self.assertFalse(out.exists())
            self.assertEqual(set(p["resources"]), {"docs/指南.md", "docs/规则 书.md", "docs/other.md", "附件/图.png"})
            with self.assertRaisesRegex(service.ServiceError, "stale"):
                self.plan(apply_token=p["apply_token"])
            r = self.plan(output_dir=str(out), apply_token=p["apply_token"])
            self.assertEqual(r["status"], "exported")
            self.assertEqual(old, src.read_bytes())
            for name in r["resources"]:
                if name != r["file"]:
                    self.assertEqual((self.root / name).read_bytes(), (out / name).read_bytes())
            self.assertFalse([w for w in service.check(out)["warnings"] if w["rule"] == "DOC-LINK"])
            with self.assertRaises(service.ServiceError):
                self.plan(output_dir=str(out), apply_token=p["apply_token"])

    def test_stale_plan_after_edit_target_change_or_choice_change(self):
        src = self.book()
        p = self.plan()
        with self.assertRaisesRegex(service.ServiceError, "stale"):
            self.plan(actions=["link"], apply_token=p["apply_token"])
        self.write("docs/规则 书.md", "# 规范\n## 限制\n额度默认值为 8 次。\n")
        with self.assertRaisesRegex(service.ServiceError, "stale"):
            self.plan(apply_token=p["apply_token"])
        new = self.plan()
        now = src.read_bytes() + b"Local edit.\n"
        src.write_bytes(now)
        with self.assertRaisesRegex(service.ServiceError, "stale"):
            self.plan(apply_token=new["apply_token"])
        self.assertEqual(src.read_bytes(), now)

    def test_export_detects_attachment_change_and_broken_reference(self):
        self.book()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp).resolve() / "copy"
            p = self.plan(output_dir=str(out))
            image = self.write("附件/图.png", b"\1\x02\x00")
            with self.assertRaisesRegex(service.ServiceError, "stale"):
                self.plan(output_dir=str(out), apply_token=p["apply_token"])
            self.assertFalse(out.exists())
            image.unlink()
            with self.assertRaisesRegex(service.ServiceError, "complete export"):
                self.plan(output_dir=str(out))
            self.assertFalse(out.exists())

    def test_procedures_opaque_regions_and_repeated_links_are_out_of_bounds(self):
        content = """---
key: value
---
# Runbook

## 操作步骤
1. Confirm identity.
2. Restart.

重复执行。

重复执行。

### 复核
Repeat the check.

Repeat the check.

## 其他
[附件](plot.png)

[附件](plot.png)

<!-- comment -->

```
Some future syntax.

Some future syntax.
```

> Quoted

> Quoted

:::unknown
:::unknown
"""
        path = self.write("guide.md", content)
        r = self.plan("guide.md", actions=["deduplicate", "outline"])
        self.assertEqual(r["status"], "unchanged")
        self.assertEqual(path.read_bytes(), content.encode())

    def test_explicit_range_multiple_repeats_and_preservation_on_io_error(self):
        path = self.write("doc.txt", "Alpha\n\nAlpha\n\nBeta\n\nBeta\n\nBeta")
        old = path.read_bytes()
        p = self.plan("doc.txt", start_line=5)
        self.assertEqual(len(p["changes"]), 2)
        with patch.object(storage.os, "replace", side_effect=OSError("read only")):
            with self.assertRaisesRegex(service.ServiceError, "read only"):
                self.plan("doc.txt", start_line=5, apply_token=p["apply_token"])
        self.assertEqual(path.read_bytes(), old)
        self.assertFalse(list(self.root.glob("*.tmp")))
        self.plan("doc.txt", start_line=5, apply_token=p["apply_token"])
        self.assertEqual(path.read_bytes(), b"Alpha\n\nAlpha\n\nBeta\n")
        self.assertFalse(self.plan("doc.txt", start_line=5)["changes"])

    def test_relation_endpoints_are_not_deduplicated(self):
        self.write("a.md", "One claim.\n\nOne claim.\n")
        self.write("b.md", "A related claim.")
        v = service.context(self.root)["architecture"]["documents"]
        service.record_decisions(self.root, [decision(unit(v, "a.md", 3), unit(v, "b.md", 1), "sync")])
        self.assertFalse(self.plan("a.md")["changes"])

    def test_rejects_non_document_output_inside_project_and_invalid_actions(self):
        self.book()
        self.write("tool.py", "pass\n")
        for path in ("tool.py", "附件/图.png", "../unrelated.md", "missing.txt"):
            with self.subTest(path=path), self.assertRaises(service.ServiceError):
                self.plan(path)
        with self.assertRaises(service.ServiceError):
            self.plan(output_dir=str(self.root / "copy"))
        with self.assertRaises(service.ServiceError):
            self.plan(actions=["erase"])

    def test_hardlinked_source_not_replaced(self):
        src = self.book()
        old = src.read_bytes()
        os.link(src, src.parent / "linked.bin")
        p = self.plan()
        with self.assertRaisesRegex(service.ServiceError, "hard-linked"):
            self.plan(apply_token=p["apply_token"])
        self.assertEqual(src.read_bytes(), old)

    def test_git_restore_is_sufficient_to_revert_the_document(self):
        src = self.book()
        self.commit()
        old = src.read_bytes()
        p = self.plan()
        self.plan(apply_token=p["apply_token"])
        self.assertNotEqual(src.read_bytes(), old)
        git(self.root, "restore", "--", p["file"])
        self.assertEqual(src.read_bytes(), old)
        self.assertEqual(self.plan()["apply_token"], p["apply_token"])
