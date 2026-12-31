"""Arch4Docs is exercised across the subprocess protocol and the normal project checks."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cleararch.core import service
from cleararch.infra import plugins
from tests.test_core import git


class Documents(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def write(self, name, text):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
        return file

    def graph(self):
        service.prepare(self.root)
        return service.build_graph(self.root, service._load(self.root), None)

    def commit(self):
        git(self.root, "init", "-q")
        git(self.root, "config", "--local", "core.autocrlf", "false")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "fixture")

    def check(self, **kw):
        return service.check(self.root, refresh_adr=False, **kw)


class Adapter(Documents):
    def test_legacy_language_selection_does_not_duplicate_documents(self):
        self.write("guide.md", "# Guide\n")
        for languages in ("doclang", "doclang, arch4docs", "arch4docs"):
            self.write("arch.yml", f"version: 1\nlayers: [docs]\nlanguages: [{languages}]\n")
            cfg = service._load(self.root)
            self.assertEqual(cfg.languages, ["arch4docs"])
            graph, _ = service.build_graph(self.root, cfg, None)
            self.assertEqual([r["file"] for r in graph.facts if r["kind"] == "doc.file"], ["guide.md"])

    def test_link_visibility_in_containers_titles_and_html_attributes(self):
        asset = "![Plot](panel.png)"
        visible = [
            r"\![Plot](panel.png)", "![%s](panel.png)" % ("x" * 5000),
            '![Plot](panel.png "%s")' % ("x" * 8192), "![Plot](panel.png (%s))" % ("x" * 8192),
            "> ![Plot](\npanel.png\n)", "- ![Plot](\npanel.png\n)", "![Plot\n2. Text](panel.png)",
            "![panel image]\n\n[panel\nimage]: panel.png", "> [p]:\n>    panel.png\n\n![Plot][p]",
            "a <!-- comment -->\n    " + asset, "a <!-- start\n  -->\n    " + asset,
            "a <code>sample</code> ![Plot](\n    panel.png\n)", "a <!-- note --> ![Plot](\n    panel.png\n)",
            '<img alt="x <!--" src="panel.png">', '<img alt="x <code>" src="panel.png">',
            '[![``x ` ] y``](panel.png)](https://example.org/)', "``Example ` <code>`` " + asset,
            "> ~~~md\n> example\n\n" + asset, "> > ![plot](\n> > panel.png\n> > )",
        ]
        hidden = [
            "<!----> " + asset, "<div>\n" + asset + "\n</div>", r"\<img src='panel.png'>",
            '<a href="https://example.org/" title="try src=panel.png ">x</a>',
            """<span title='<img src="panel.png">'>x</span>""", "``code `\n" + asset + "``",
            "> > ~~~\n> > " + asset + "\n> > ~~~", "![text " + asset + "](real.png)",
        ]
        for marker in ("- ", "1. ", "11) ", "  * ", "+ ", "  3. "):
            for extra in (0, 1, 2, 3, 4, 6):
                pad = " " * (len(marker) + extra)
                visible.append(marker + "Top\n" + pad + asset)
                (visible if extra < 4 else hidden).append(marker + "Top\n\n" + pad + asset)
        self.write("panel.png", b"visible")
        self.write("real.png", b"image")
        for i, body in enumerate(visible + hidden):
            self.write(f"p{i}.md", body + "\n")
        graph, issues = self.graph()
        self.assertFalse(issues)
        rendered = {f["file"] for f in graph.facts
                    if f["kind"] == "doc.link" and f["detail"].get("target") == "panel.png"}
        for i, body in enumerate(visible + hidden):
            with self.subTest(index=i, text=body[:50]):
                self.assertEqual(f"p{i}.md" in rendered, i < len(visible))

    def test_missing_resources_in_list_containers_are_diagnosed(self):
        self.write("guide.md", "1. Open.\n\n    ![Panel](panel.png)\n\n- Other.\n\n    [x](readme.md)\n")
        paths = [self.write("panel.png", b"image"), self.write("readme.md", "# Readme\n")]
        self.check(scope="full")
        for path in paths:
            path.unlink()
        result = self.check(scope="full")
        self.assertEqual({(v["line"], v["subject"]) for v in result["warnings"] if v["rule"] == "DOC-LINK"},
                         {(3, "missing-file:panel.png"), (7, "missing-file:readme.md")})

    def test_inline_code_cannot_define_a_real_anchor(self):
        self.write("defs.md", '# Topic\n\nSee `<a id="fake"></a>` and <a id="real"></a>.\n\n'
                   'Try ``code ` and\n<span id="other">demo</span>`` here.\n\n'
                   """<span title='<a id="sample">'>Text</span> and \\<a id="escaped">.\n\n"""
                   '<a\n name = "multiline">Visible</a>\n')
        self.write("guide.md", "Requires: [a](defs.md#fake)\nRequires: [b](defs.md#other)\n")
        graph, issues = self.graph()
        self.assertFalse(graph.deps)
        self.assertEqual(len(issues), 2)
        self.assertEqual([(f["line"], f["detail"]["name"]) for f in graph.facts if f["kind"] == "doc.anchor"],
                         [(3, "real"), (10, "multiline")])
        allowed = service.can_depend(self.root, "guide.md", ["defs.md#fake", "defs.md#other", "defs.md#real"])
        self.assertEqual([r["allowed"] for r in allowed["results"]], [None, None, True])

    def test_target_only_change_activating_cycle_is_in_scope(self):
        self.write("domain/a.md", "# A\n\nRequires: [quota](../entities/target.md#quota)\n")
        target = self.write("entities/target.md", "# T\n\n## Old\n")
        self.write("entities/consumer.md", "# Consumer\n\nRequires: [A](../domain/a.md)\n")
        self.write("entities/other.md", "# Other\n")
        self.assertFalse(self.check(scope="full")["blocking"])
        self.commit()
        target.write_bytes(b"# T\n\n## Quota\n")
        git(self.root, "add", "entities/target.md")
        cycle = [v for v in self.check(scope="full")["blocking"] if v["rule"] == "DEP-02"]
        self.assertEqual(len(cycle), 1)
        for scope in ("changed", "files", "staged"):
            with self.subTest(scope=scope):
                result = self.check(scope=scope, files=["entities/target.md"] if scope == "files" else [])
                self.assertEqual([v for v in result["blocking"] if v["rule"] == "DEP-02"], cycle)
        unrelated = self.check(scope="files", files=["entities/other.md"])
        self.assertFalse(unrelated["blocking"])

    def test_title_only_links_follow_removals_staged_edits_and_ignore_unrelated_orphans(self):
        spec = self.write("domain/rules.md", "# 套餐\n")
        self.write("web/example.md", "依据：[[套餐]]\n")
        self.write("web/unrelated.md", "[[无关词条]]\n")
        self.graph()
        self.commit()
        spec.write_bytes("# 预算\n".encode())
        git(self.root, "add", "domain/rules.md")
        spec.write_bytes("# 套餐\n".encode())

        def callers(scope, **kw):
            result = self.check(scope=scope, use_baseline=False, **kw)
            return [i["file"] for i in result["warnings"] if i["rule"] == "DOC-LINK"]

        self.assertEqual(callers("staged"), ["web/example.md"])
        self.assertEqual(callers("changed"), [])
        spec.unlink()
        self.assertEqual(callers("changed"), ["web/example.md"])
        self.assertEqual(callers("files", files=["domain/rules.md"]), ["web/example.md"])
        self.assertEqual(callers("full"), ["web/example.md", "web/unrelated.md"])

    def test_disappearing_wiki_candidate_can_activate_an_outward_dependency(self):
        self.write("domain/index.md", "![[套餐]]\n")
        spec = self.write("domain/terms.md", "# 套餐\n")
        self.write("web/guide.md", "# 套餐\n")
        self.assertTrue(self.graph()[1])
        self.commit()
        spec.unlink()
        changed = self.check(scope="changed", use_baseline=False)
        self.assertIn(("DEP-01", "domain/index.md"),
                      [(w["rule"], w["file"]) for w in changed["warnings"]])
        self.assertEqual(changed["architecture"]["documents"]["links"][0]["target"], "web/guide.md")

    def test_standalone_and_large_wiki_edits_fall_back_to_name_lookups_only(self):
        self.write("domain/rules.md", "# 新套餐\n")
        self.write("guide.md", "[[套餐]]\n")
        self.write("other.md", "[broken](deleted.png)\n")
        for paths in (["domain/rules.md"], [f"old{n}.md" for n in range(5)]):
            result = self.check(scope="files", files=paths, use_baseline=False)
            self.assertTrue(any("prior Wiki titles" in line for line in result["notes"]))
            self.assertEqual([w["file"] for w in result["warnings"] if w["rule"] == "DOC-LINK"], ["guide.md"])

    def test_unreadable_markdown_does_not_prove_an_anchor_or_become_a_code_target(self):
        self.write("page.md", "Requires: [title](broken.md#topic)\nRequires: [line](broken.md#L1)\n")
        self.write("broken.md", b"\xff")
        graph, issues = self.graph()
        self.assertFalse(graph.deps)
        self.assertEqual([v.subject.split(":")[0] for v in issues], ["unverified-anchor"] * 2)
        for item in service.can_depend(self.root, "page.md", ["broken.md#topic", "broken.md#L1"])["results"]:
            self.assertIsNone(item["allowed"])
            self.assertIn("unverified-anchor", item["reason"])

    def test_document_dependencies_obey_public_test_and_configured_severity_rules(self):
        for path in ("domain/internal.md", "domain/public.md", "web/guide.md", "tests/example.md"):
            self.write(path, "# Start\n")
        service.layout(self.root, updates=[{"component": "domain", "public": ["domain/public.md"]}],
                       tests=["tests"], confirm=True)
        self.write("web/guide.md", "依赖：[私有](../domain/internal.md)\n依据：[公开](../domain/public.md)\n"
                                   "依赖：[测试](../tests/example.md)\n[断链](missing.md)\n[导航](../domain/internal.md)\n")
        cfg = service._load(self.root)
        self.assertEqual(cfg.severity["DOC-LINK"], "warning")
        for severity in ("warning", "blocking", "off"):
            cfg.severity["DOC-LINK"] = severity
            with self.subTest(severity=severity), patch.object(service, "_load", return_value=cfg):
                result = self.check(scope="full", use_baseline=False)
                expected = [("DEP-08", 1), ("TST-01", 3)]
                if severity == "blocking":
                    expected.append(("DOC-LINK", 4))
                self.assertEqual([(r["rule"], r["line"]) for r in result["blocking"]], expected)
                self.assertEqual([r["rule"] for r in result["warnings"]], ["DOC-LINK"] if severity == "warning" else [])
                rows = {r["id"]: r for r in result["standard"]["assessment"]["rules"]}
                for rule in ("DEP-08", "STR-02", "TST-01"):
                    self.assertEqual(rows[rule]["status"], "fail")
                    self.assertEqual(rows[rule]["arch4docs"]["basis"], "shared")

    def test_plain_preflight_checks_the_same_inventory_alone_or_with_anchors(self):
        self.write("domain/guide.md", "# Start\n")
        self.write("domain/plan.md", "# Plan\n")
        self.write("domain/chart.png", b"image")
        self.graph()
        paths = ["missing.md", "./missing.png", "../../other.txt", "plan.md?view=1",
                 "https://example.org/page", "chart.png"]

        def preflight(extra):
            return service.can_depend(self.root, "domain/guide.md", paths + extra)["results"]

        with patch.object(plugins, "extract", wraps=plugins.extract) as extract:
            alone = preflight([])
            extract.assert_not_called()
        self.assertEqual(alone, preflight(["plan.md#plan"])[:-1])
        for n, status in ((0, "missing-file"), (1, "missing-file"), (2, "outside"), (4, "external")):
            self.assertIsNone(alone[n]["allowed"])
            self.assertIn(status, alone[n]["reason"])
        self.assertEqual(alone[3]["resolved"], "domain/plan.md")
        self.assertEqual(alone[5]["resolved"], "domain/chart.png")

    def test_file_inventory_is_local_to_one_read_pass(self):
        self.write("page.md", "[image](image.png)")
        self.graph()
        files = service.ports.files()
        with patch.object(files, "list_files", wraps=files.list_files) as listing:
            result = self.check(scope="files", files=["page.md"], use_baseline=False)
            self.assertEqual(len([w for w in result["warnings"] if w["rule"] == "DOC-LINK"]), 1)
            # An independent auto-layout pass precedes the read-only analysis.
            self.assertLessEqual(listing.call_count, 2)
            listing.reset_mock()
            self.write("image.png", b"image")
            result = self.check(scope="files", files=["page.md"], use_baseline=False)
            self.assertFalse([w for w in result["warnings"] if w["rule"] == "DOC-LINK"])
            self.assertIn(listing.call_count, (1, 2))
        with self.assertRaisesRegex(RuntimeError, "aborted"):
            with service.ports.file_snapshot():
                prior = service.ports.inventory(self.root)
                self.assertIs(prior, service.ports.inventory(self.root))
                raise RuntimeError("aborted")
        self.assertIsNot(prior, service.ports.inventory(self.root))

    def test_custom_file_globs_keep_their_meaning(self):
        adapter = plugins.Plugin("custom", "1", self.root, ("*.m?d", "Notes", "*.[ax]"), (), (), None)
        for p in ("docs/Notes", "a.mkd", "b.x", "c.a"):
            self.assertTrue(adapter.handles(p), p)
        for p in ("docs/notes", "a.md", "b.t"):
            self.assertFalse(adapter.handles(p), p)

    def test_ambiguous_links_share_all_candidates_even_when_the_preview_is_short(self):
        for i in range(30):
            self.write(f"topic-{i}/plan.md", f"# Policy\nLimit: {i}\n")
        self.write("index.md", "[[Policy]] and `Limit`\n" * 100)
        graph, issues = self.graph()
        self.assertEqual(len(issues), 100)
        self.assertEqual(len({id(v.files) for v in issues}), 1)
        self.assertEqual(len(issues[0].files), 30)
        self.assertFalse(graph.deps)
        name = "topic-9/plan.md"  # Lexically last, outside the preview.
        checked = self.check(scope="files", files=[name], use_baseline=False)
        shown = checked["architecture"]["documents"]
        self.assertEqual(shown["selected"]["mention"], 100)
        self.assertEqual(len(shown["links"]), 12)
        self.assertEqual(shown["links"][0]["count"], 30)
        self.assertTrue(shown["links"][0]["truncated"])
        self.assertEqual(len(shown["links"][0]["candidates"]), 12)
        self.assertEqual(sum(v["rule"] == "DOC-LINK" for v in checked["warnings"]), 100)
        evidence = checked["standard"]["assessment"]["evidence_files"]["CLS-03"]
        self.assertEqual(len(evidence), 31)
        self.assertIn(name, evidence)

    def test_multiline_definition_srcset_and_reference_wrapped_image(self):
        self.write("page.md", "[![caption](small.jpg)][full]\n\n[full]:\n  <full size.jpg>\n\n"
                   '<picture><source srcset="small.jpg 1x, large.jpg 2x"></picture>\n')
        for path in ("small.jpg", "large.jpg", "full size.jpg"):
            self.write(path, b"image")
        graph, issues = self.graph()
        self.assertFalse(issues)
        targets = [f["detail"]["target"] for f in graph.facts if f["kind"] == "doc.link"]
        self.assertCountEqual(targets, ["small.jpg", "full size.jpg", "full size.jpg", "small.jpg", "large.jpg"])

    def test_nested_examples_and_html_comments_leave_visible_destinations(self):
        self.write("a.md", """# A <!-- [private](bad.md) -->
Intro <!-- [draft](bad.md) --> [video](video.mp4)
Next [poster](picture.png) <!--

Uses: [hidden](bad.md)

--> <track src="subtitles.vtt"> <embed src="sheet.pdf">
Use <code>[example](bad.md)</code> [spec](b.md)

> ```markdown
> [example](bad.md)
> ```

- ```md
  Requires: [example](bad.md)
  ```
""")
        expected = ["video.mp4", "picture.png", "subtitles.vtt", "sheet.pdf", "b.md"]
        for path in expected:
            self.write(path, "test")
        g, issues = self.graph()
        self.assertFalse(issues)
        self.assertFalse(g.deps)
        self.assertEqual([(f["line"], f["detail"]["raw"]) for f in g.facts if f["kind"] == "doc.link"],
                         list(zip([2, 3, 7, 7, 8], expected)))

    def test_parameter_tables_explicit_lists_and_non_definitions(self):
        self.write("domain/policy.md", "# 额度\n\n| 参数 | 默认值 | 说明 |\n|---|---:|---|\n"
                   "| `timeout` | 30 ms | [来源](values.md) |\n\n"
                   "术语 | 含义\n---|---\n容量 | 可用上限\n\n上限不是指使用量。\n")
        self.write("domain/values.md", "# 版本\n")
        self.write("web/overview.md", "依据：[额度](../domain/policy.md)、[[../domain/values]]\n"
                   "See also (https://example.org/Topic_(abc)).\n")
        graph, issues = self.graph()
        self.assertFalse(issues)
        terms = [f["detail"] for f in graph.facts if f["kind"] == "doc.definition"]
        self.assertEqual(terms, [{"name": "timeout", "aspect": "default", "value": "30 ms"},
                                 {"name": "容量", "aspect": "definition"}])
        self.assertEqual({e.dst for e in graph.deps}, {"domain/policy.md", "domain/values.md"})
        urls = [f["detail"]["raw"] for f in graph.facts
                if f["kind"] == "doc.link" and f["detail"]["role"] == "external"]
        self.assertEqual(urls, ["https://example.org/Topic_(abc)"])

    def test_standalone_collection_preserves_every_byte_and_never_indexes_its_report(self):
        path = self.write("docs/知识.md", b"\xef\xbb\xbf# Topic\r\n\r\n1. First\r\n2. Second\r\n")
        before = path.read_bytes()
        first = service.check(self.root)
        self.assertEqual(first["scope"], "full")
        self.assertEqual(first["files_checked"], 1)
        self.assertTrue((self.root / "docs/adr/architecture-assessment.md").exists())
        self.assertEqual(service.check(self.root)["files_checked"], 1)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(service.source_files(self.root), ["docs/知识.md"])
        self.assertNotIn("docs/**", service._load(self.root).ignore)

    def test_links_assets_and_literal_examples(self):
        self.write("docs/概念.md", "# 词典\n## 使用 额度\n## 使用 额度\n<a id='custom'></a>\n")
        self.write("docs/图 (1).png", b"\xff")
        self.write("docs/说明.md", """---
example: [sample](schema.md)
---
# 说明
[额度](概念.md#使用-额度-1)
[图片][IMG]
[img]: <图 (1).png>
![附件](图%20(1).png "alt")
<img src="图%20%281%29.png">
[自定义](概念.md#custom)
[网址](https://example.invalid/q?a=5#frag)
[[词典#使用-额度|别名]]
`[忽略](missing.md)`
<!-- [忽略](missing.md) -->
~~~markdown
# Not a heading
[also ignored](missing.md)
~~~
""")
        graph, issues = self.graph()
        self.assertFalse(issues)
        self.assertEqual(graph.deps, [])
        self.assertFalse(graph.symbols)
        links = [f["detail"] for f in graph.facts if f["kind"] == "doc.link"]
        self.assertEqual(links[0]["target_line"], 3)
        self.assertEqual(sum(d.get("target") == "docs/图 (1).png" for d in links), 4)
        self.assertEqual([d["raw"] for d in links if d["status"] == "external"],
                         ["https://example.invalid/q?a=5#frag"])
        self.assertEqual(links[-1]["target_line"], 2)
        self.assertFalse(any("missing.md" in d["raw"] for d in links))

    def test_html_ids_are_global_but_only_links_expose_legacy_names(self):
        page = self.write("p.md", "<section id='intro'></section>\n"
                          "<A id='new' name='old'></A>\n<a name='same' id='same'></a>\n"
                          "<input name='field'> <article name='ignored' title='id=bad'></article>\n"
                          "<div id='twice'></div> <aside id='twice'></aside>\n")
        self.write("index.md", "".join(f"[go](p.md#{key})\n" for key in
                                      ("intro", "new", "old", "same", "field", "ignored", "bad", "twice")))
        graph, issues = self.graph()
        self.assertEqual([f["detail"].get("target_line") for f in graph.facts if f["kind"] == "doc.link"],
                         [1, 2, 2, 3, None, None, None, None])
        self.assertEqual([v.subject.split(":")[0] for v in issues], ["missing-anchor"] * 3 + ["ambiguous-anchor"])
        page.write_bytes(page.read_bytes().replace(b"intro", b"start"))
        self.assertIn("missing-anchor:p.md#intro", [v.subject for v in self.graph()[1]])

    def test_duplicate_wiki_headings_and_authored_ids_never_pick_a_silent_winner(self):
        self.write("limits.md", "# 套餐\n## 额度\n## 额度\n## A {#id}\n## B {#id}\n"
                                "<span id='x'></span>\n<a name='x'></a>\n")
        self.write("guide.md", "![[套餐#额度]]\n依据：[甲](limits.md#id)\n依据：[乙](limits.md#x)\n"
                               "[虚构的后缀](limits.md#id-1)\n[第一节](limits.md#额度)\n[第二节](limits.md#额度-1)\n")
        graph, issues = self.graph()
        self.assertFalse(graph.deps)
        self.assertEqual([(v.line, v.subject.split(":")[0]) for v in issues],
                         [(1, "ambiguous-anchor"), (2, "ambiguous-anchor"), (3, "ambiguous-anchor"),
                          (4, "missing-anchor")])
        links = [f["detail"] for f in graph.facts if f["kind"] == "doc.link"]
        self.assertEqual([d.get("target_line") for d in links], [None] * 4 + [2, 3])
        specs = ["[[套餐#额度]]", "limits.md#id", "limits.md#x", "limits.md#额度-1"]
        verdicts = service.can_depend(self.root, "guide.md", specs)["results"]
        for row in verdicts[:3]:
            self.assertIsNone(row["allowed"])
            self.assertIn("ambiguous-anchor", row["reason"])
        self.assertEqual(verdicts[3]["resolved"], "limits.md")

    def test_navigation_is_not_dependency_and_cross_language_usage_is(self):
        self.write("domain/policy.md", "# Limit\n[details](../web/guide.md)\n")
        self.write("web/guide.md", "# Guide\n[back](../domain/policy.md)\n\n依据：[规则](../domain/policy.md#limit)\n"
                                   "依赖：[实现](../domain/model.py#L1)\n\n`Invoice`\n")
        self.write("domain/model.py", "class Invoice: pass\n")
        self.commit()
        graph, issues = self.graph()
        self.assertFalse(issues)
        self.assertEqual({(e.src, e.dst) for e in graph.deps}, {
            ("web/guide.md", "domain/policy.md"), ("web/guide.md", "domain/model.py")})
        mention = next(f for f in graph.facts if f["kind"] == "doc.mention")
        self.assertEqual(mention["detail"]["target"], "domain/model.py")
        self.assertEqual(mention["detail"]["status"], "candidate")
        self.assertNotIn("DEP-02", [v["rule"] for v in self.check(scope="full")["blocking"]])
        self.write("domain/policy.md", "# Limit\n![[../web/guide]]\n")
        result = self.check(scope="full")
        self.assertIn(["domain/policy.md", "web/guide.md"], result["architecture"]["file_cycles"])
        self.assertIn("DEP-01", [v["rule"] for v in result["warnings"]])
        proposed = service.can_depend(self.root, "domain/policy.md", ["../web/guide.md#guide"])
        self.assertEqual(proposed["results"][0]["rule"], "DEP-01")

    def test_same_layer_transclusion_cycle_is_a_normal_blocker(self):
        self.write("domain/a.md", "![[../entities/b]]")
        self.write("entities/b.md", "![[../domain/a]]")
        self.commit()
        result = self.check(scope="full", use_baseline=False)
        self.assertEqual([v["rule"] for v in result["blocking"]], ["DEP-02"])

    def test_ambiguous_titles_outside_and_broken_references(self):
        self.write("index.md", "[[Plan]]\n[dead](missing.md)\n[ref][lost]\n"
                               "[other](../other.md)\n[empty](a/Plan.md#lost)\n")
        for folder in ("a", "b"):
            self.write(folder + "/Plan.md", "Plan\n====\n")
        graph, issues = self.graph()
        self.assertEqual([v.line for v in issues], [1, 2, 3, 5])
        self.assertEqual([v.subject.split(":")[0] for v in issues],
                         ["ambiguous", "missing-file", "missing-definition", "missing-anchor"])
        self.assertEqual(issues[0].files, ("index.md", "a/Plan.md", "b/Plan.md"))
        self.assertFalse(graph.deps)
        results = service.can_depend(self.root, "index.md", ["[[Plan]]", "a/Plan.md#lost", "[[b/Plan#plan]]"])
        ambiguous, missing, resolved = results["results"]
        self.assertFalse(ambiguous["allowed"])
        self.assertIn("a/Plan.md", ambiguous["reason"])
        self.assertIsNone(missing["allowed"])
        self.assertEqual(resolved["resolved"], "b/Plan.md")

    def test_binary_document_is_never_rewritten_or_silently_skipped(self):
        src = self.write("legacy.txt", b"\xff\xfa\x00")
        result = self.check()
        self.assertFalse(result["architecture"]["coverage"]["complete"])
        self.assertTrue(any("preserve original" in n for n in result["notes"]))
        self.assertEqual(src.read_bytes(), b"\xff\xfa\x00")

    def test_deletion_rename_and_staged_view_on_unchanged_referrer(self):
        self.write("docs/a.md", "[go](b.md#topic)\n![image](plot.png)\n")
        other = self.write("docs/b.md", "# Topic\n")
        image = self.write("docs/plot.png", b"\xff")
        self.commit()
        self.assertFalse([v for v in self.check(scope="full")["warnings"] if v["rule"] == "DOC-LINK"])
        other.write_bytes(b"# Renamed\n")
        git(self.root, "add", "docs/b.md")
        other.write_bytes(b"# Topic\n")
        image.unlink()
        staged = self.check(scope="staged")
        changed = self.check()
        self.assertEqual(changed["warnings"], self.check(include=["deps"])["warnings"])
        for result, expected in ((staged, "missing-anchor:b.md#topic"), (changed, "missing-file:plot.png")):
            links = [v for v in result["warnings"] if v["rule"] == "DOC-LINK"]
            self.assertEqual([(v["file"], v["subject"]) for v in links], [("docs/a.md", expected)])
        git(self.root, "mv", "docs/b.md", "docs/c.md")
        result = self.check(scope="staged")
        self.assertIn("missing-file:b.md#topic", [v["subject"] for v in result["warnings"]])

    def test_cached_facts_are_rebound_and_content_beats_file_size(self):
        self.write("a.md", "# Guide\n[rule](b.md#x)\n")
        self.write("b.md", "# X\n")
        service.prepare(self.root)
        plugin = plugins.discover()["arch4docs"]
        updates = []
        run = plugins._run

        def capture(*args):
            result = run(*args)
            if "arch4docs_cache_updates" in result:
                updates.append(sorted(result["arch4docs_cache_updates"]))
            return result

        with patch.object(plugins, "_FRAGMENTS", plugins._FragmentCache()), patch.object(plugins, "_run", capture):
            self.graph()
            before, _ = self.graph()
            self.assertEqual(updates, [["a.md", "b.md"]])
            self.write("b.md", "# Y\n")
            after, issues = self.graph()
            self.assertEqual(updates[-1], ["b.md"])
            self.assertEqual([v.subject for v in issues], ["missing-anchor:b.md#x"])
            self.assertNotEqual(before.facts, after.facts)
            self.assertTrue(plugin.handles("guide.txt"))
            for name in ["CMakeLists.txt", "requirements-dev.txt", "foo/CMakeLists.txt"]:
                self.assertFalse(plugin.handles(name))

    def test_cache_limit_and_direct_protocol(self):
        self.write("a.md", "A")
        self.write("b.md", "B")
        plugin = plugins.discover()["arch4docs"]
        direct = plugins._run(plugin.extract, {"api": 1, "root": str(self.root), "files": ["a.md"]}, 30)
        self.assertEqual(direct["files"], ["a.md"])
        cache = plugins._FragmentCache()
        with patch.object(plugins, "_FRAGMENTS", cache), patch.object(plugins, "FRAGMENT_CACHE_MAX_FILES", 1):
            one = plugins.extract(plugin, self.root, ["a.md", "b.md"])
            self.assertEqual(len(cache._entries), 1)
            self.assertEqual(one, plugins.extract(plugin, self.root, ["a.md", "b.md"]))
            with patch.object(plugins, "FRAGMENT_CACHE_MAX_BYTES", 1):
                self.assertEqual(one, plugins.extract(plugin, self.root, ["a.md", "b.md"]))
                self.assertEqual(cache._size, 0)

    def test_large_fragments_fit_without_cache_mutation_or_extra_parses(self):
        names = [f"guide-{n}.md" for n in range(12)]
        for n, name in enumerate(names):
            self.write(name, f"# Guide {n}\n" + "".join(
                f"\n## Topic {i}\n\nUse plan {n}-{i}.\n\n[Terms](guide-0.md#topic-0)\n"
                for i in range(20)))
        budget = 64 * 1024
        cache = plugins._FragmentCache()
        run = plugins._run
        parsed = []

        def capture(cmd, request, timeout):
            data = run(cmd, request, timeout)
            parsed.extend(data.get("arch4docs_cache_updates", {}))
            return data

        service.prepare(self.root)
        with patch.object(plugins, "_FRAGMENTS", cache), patch.object(plugins, "_run", capture), \
                patch.object(plugins, "FRAGMENT_CACHE_MAX_BYTES", budget):
            cold, _ = self.graph()
            self.assertCountEqual(parsed, names)
            self.assertLessEqual(cache._size, budget)
            self.assertEqual(cache._size, sum(map(len, cache._entries.values())))
            self.assertEqual(len(cache._entries), len(names))
            parsed.clear()
            with patch.object(plugins, "parse_graph", wraps=plugins.parse_graph) as validate:
                warm, _ = self.graph()
                validate.assert_not_called()
            self.assertEqual(warm, cold)
            self.assertEqual(parsed, [])
            warm.facts[0]["detail"]["hash"] = "tampered"
            self.assertEqual(self.graph()[0], cold)
            self.write(names[0], "# Replaced\n")
            with patch.object(plugins, "parse_graph", wraps=plugins.parse_graph) as validate:
                changed, issues = self.graph()
                validate.assert_called_once()
            self.assertEqual(parsed, [names[0]])
            self.assertEqual(len(issues), 20 * (len(names) - 1))
            with patch.object(plugins, "_FRAGMENTS", plugins._FragmentCache()):
                self.assertEqual(self.graph(), (changed, issues))

    def test_invalid_facts_and_unverified_documents_cannot_enter_the_validated_cache(self):
        plugin = plugins.discover()["arch4docs"]
        self.write("a.md", b"\xff")
        cache = plugins._FragmentCache()
        with patch.object(plugins, "_FRAGMENTS", cache):
            bad = {"files": ["a.md"], "facts": [{"file": "../out.md", "kind": "doc.file"}]}
            for fragment in (bad, bad["facts"]):
                data = {"arch4docs_cache_updates": {"a.md": ["abc", 1, fragment]}}
                with patch.object(plugins, "_run", return_value=data), self.assertRaises(plugins.PluginError):
                    plugins.extract(plugin, self.root, ["a.md"])
                self.assertFalse(cache._entries)
            for _ in range(2):
                result = plugins.extract(plugin, self.root, ["a.md"])
                self.assertFalse(result.facts)
                self.assertIn("preserve original", result.notes[0]["message"])
            self.write("a.md", "# Readable\n")
            result = plugins.extract(plugin, self.root, ["a.md"])
            self.assertTrue(result.facts)
            self.assertFalse(result.notes)

    def test_source_lines_are_checked_even_when_only_code_changes(self):
        self.write("web/notes.md", "Uses: [defaults](../domain/config.py#L1-L2)\n")
        self.write("domain/config.py", "limit = 4\ntimeout = 10\n")
        self.assertFalse(self.graph()[1])
        self.write("domain/config.py", "limit = 4\n")
        data = self.check(scope="files", files=["domain/config.py"], include=["deps"])
        self.assertIn(("DOC-LINK", "web/notes.md"), [(w["rule"], w["file"]) for w in data["warnings"]])
        self.assertFalse(self.graph()[0].deps)
        valid, invalid = service.can_depend(self.root, "web/notes.md", [
            "../domain/config.py#L1", "../domain/config.py#L1-L2"])["results"]
        self.assertEqual(valid["resolved"], "domain/config.py")
        self.assertIsNone(invalid["allowed"])
        self.assertIn("missing-anchor", invalid["reason"])

    def test_source_fragments_require_lines_but_media_fragments_remain_opaque(self):
        self.write("guide.md", "依据：[实现](config.py#unknown)\n[手册](manual.pdf#page=4)\n"
                               "[图例](legend.svg#L15)\n")
        self.write("config.py", "LIMIT = 8\n")
        self.write("manual.pdf", b"%PDF\0")
        self.write("legend.svg", b'<svg><g id="L15"/></svg>')
        graph, issues = self.graph()
        self.assertEqual([v.subject for v in issues], ["unverified-anchor:config.py#unknown"])
        self.assertFalse(graph.deps)
        links = [f["detail"] for f in graph.facts if f["kind"] == "doc.link"]
        for d in links[1:]:
            self.assertEqual(d["status"], "resolved")
            self.assertFalse(d["fragment_verified"])
            self.assertNotIn("target_line", d)
        specs = [d["raw"] for d in links]
        code, pdf, svg = service.can_depend(self.root, "guide.md", specs)["results"]
        self.assertIsNone(code["allowed"])
        self.assertEqual([pdf["resolved"], svg["resolved"]], ["manual.pdf", "legend.svg"])

    def test_adding_a_destination_rechecks_unchanged_incoming_dependency(self):
        self.write("domain/rule.md", "Requires: [driver](../web/api.md)\n")
        self.write("web/about.md", "# Overview\n")
        self.commit()
        service.prepare(self.root)
        self.write("web/api.md", "# API\n")
        for include in (["deps"], ["deps", "cycles", "metrics"]):
            result = self.check(include=include)
            self.assertIn(("DEP-01", "domain/rule.md"), [(w["rule"], w["file"]) for w in result["warnings"]])
            rule = next(r for r in result["standard"]["assessment"]["rules"] if r["id"] == "DEP-01")
            self.assertEqual(rule["arch4docs"]["counts"], {"edges": 1, "cross_component": 1})

    def test_preserving_metadata_does_not_fool_a_hot_cache(self):
        file = self.write("notes.txt", "Timeout: 5s\n")
        before = file.stat()
        self.graph()
        self.write("notes.txt", "Timeout: 6s\n")
        os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
        graph, _ = self.graph()
        self.assertIn("6s", [f["detail"].get("value") for f in graph.facts])

    def test_collection_can_become_a_git_checkout_in_the_same_session(self):
        self.write("info.md", "# Intro\n")
        self.assertEqual(self.check()["scope"], "full")
        self.commit()
        self.assertEqual(self.check()["files_checked"], 0)
        self.write("info.md", "# Intro\nEdited locally.\n")
        self.assertEqual(self.check()["files_checked"], 1)

    def test_first_root_document_gets_an_owner_and_same_folder_is_not_a_directory_cycle(self):
        self.write("domain/first.md", "# Spec\n")
        self.graph()
        self.write("book.md", "![[second]]")
        self.write("second.md", "![[book]]")
        result = self.check()
        owner = service._load(self.root).component_of("book.md")
        self.assertEqual(owner.path, ".")
        self.assertEqual(owner.layer, "unclassified")
        self.assertIn(["book.md", "second.md"], result["architecture"]["file_cycles"])
        self.assertNotIn("DEP-02", [b["rule"] for b in result["blocking"]])
