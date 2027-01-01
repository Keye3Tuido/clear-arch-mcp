"""Score sentence-initial condition boundaries in pinned, unmodified Markdown files."""
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest
import zipfile

from cleararch.core import service
from tests.test_arch4docs import Documents


REVISIONS = {
    "httpx": "26d48e0634e6ee9cdc0533996db289ce4b430177",
    "mkdocs": "bb7e8b62185b11d9f59bb7f50b13c15134f62f8a",
    "es6tutorial": "d27a751258f25cb4d27de70161d3bcd7fe19251e",
}

# (trigger line, column, exclusive end line and column of the premise).
# Lines start at 1, columns at 0. Include introductory examples in the premise.
# Count quoted instructions too. Exclude code, embedded clauses and indirect questions.
GOLD = {
    "httpx/advanced/ssl": {(1, 0, 1, 32), (21, 0, 21, 37), (74, 216, 74, 240),
                           (90, 0, 90, 90), (92, 0, 92, 101)},
    "httpx/advanced/timeouts": {(49, 58, 50, 22), (52, 65, 53, 45), (55, 60, 56, 35), (58, 39, 59, 22)},
    "mkdocs/user-guide/installation": {(21, 0, 21, 44), (30, 2, 30, 41), (38, 0, 38, 42),
                                       (46, 0, 46, 45), (70, 2, 70, 49), (82, 2, 82, 26)},
    "mkdocs/user-guide/localizing-your-theme": {(10, 15, 10, 63), (38, 0, 39, 18), (57, 0, 57, 57)},
    "es6tutorial/fp": {(69, 69, 69, 81), (161, 56, 161, 65)},
    "es6tutorial/mixin": set(),
}

TRANSFER = {
    "httpx/advanced/event-hooks": {(37, 4, 37, 64), (63, 4, 63, 42)},
    "httpx/advanced/text-encodings": {(1, 0, 1, 30)},
    "mkdocs/getting-started": {(163, 0, 163, 49), (171, 0, 171, 48)},
    "es6tutorial/let": {(48, 0, 48, 9), (96, 0, 96, 17), (156, 73, 156, 86),
                        (267, 49, 267, 68), (401, 31, 401, 37), (535, 0, 535, 10)},
}


# Independent pages include a list inside the premise and two unpunctuated subjects.
CLIENTS = {
    "httpx/advanced/clients": {(2, 4, 2, 35), (7, 4, 7, 80), (11, 0, 11, 104),
                               (94, 0, 94, 82), (126, 0, 126, 93), (162, 0, 162, 151),
                               (181, 0, 181, 59), (236, 0, 236, 57), (292, 28, 292, 44),
                               (294, 0, 294, 44)},
    "httpx/advanced/proxies": {(66, 0, 66, 47)},
}


def position(line, body, offset):
    return line + body.count("\n", 0, offset), offset - body.rfind("\n", 0, offset) - 1


@unittest.skipUnless(os.getenv("ARCH4DOCS_CORPUS"), "set ARCH4DOCS_CORPUS to the parent of the three Git repositories")
class Corpus(Documents):
    def load_document(self, key):
        repo, path = key.split("/", 1)
        folder = Path(os.environ["ARCH4DOCS_CORPUS"]) / repo
        data = subprocess.check_output(["git", "-C", str(folder), "show", f"{REVISIONS[repo]}:docs/{path}.md"])
        return self.write(key + ".md", data)

    def test_mkdocs_html_target_and_literal_template(self):
        self.load_document("mkdocs/user-guide/choosing-your-theme")
        self.load_document("mkdocs/dev-guide/themes")
        self.write("index.md", "[Images](mkdocs/user-guide/choosing-your-theme.md#mkdocs-theme-images)\n"
                               "[Template](mkdocs/dev-guide/themes.md#sidebar)\n")
        graph, _ = self.graph()
        links = [f["detail"] for f in graph.facts if f["file"] == "index.md" and f["kind"] == "doc.link"]
        self.assertEqual([(d["status"], d.get("target_line")) for d in links],
                         [("resolved", 24), ("missing-anchor", None)])

    def test_replay_decisions_after_one_sided_revision(self):
        cases = [
            ("mkdocs/about/release-notes", 136, "mkdocs/user-guide/configuration", 455,
             "sync", "The release notes and manual describe the same link setting.", "all Markdown links"),
            ("es6tutorial/arraybuffer", 128, "es6tutorial/string-methods", 288,
             "independent", "The omitted parameter controls a slice end versus a padding string.", "默认使用空格"),
        ]
        for left, n, right, m, role, reason, marker in cases:
            a, b = self.load_document(left), self.load_document(right)

            def review():
                data = service.context(self.root, [left + ".md"], query=f":{n}")
                return data["architecture"]["documents"]["proposition_review"]

            def matches(view):
                return [p for p in view["items"] if p["other"]["file"] == right + ".md" and p["other"]["line"] == m]

            before = review()
            pair, = matches(before)
            endpoints = [{k: row[k] for k in ("file", "line", "hash")}
                         for row in (before["selected"][0], pair["other"])]
            relation = dict(kind=role, subject=before["subject"], source=endpoints[0], target=endpoints[1])
            original = a.read_bytes(), b.read_bytes()
            service.record_decisions(self.root, [dict(rule="CMP-06", decision=role, reason=reason,
                                                      doc_relations=[relation])])
            self.assertEqual((a.read_bytes(), b.read_bytes()), original)
            if role == "independent":
                self.assertFalse(matches(review()))
            else:
                self.assertEqual(matches(review())[0]["semantic_review"]["role"], role)
            lines = original[1].decode().splitlines(keepends=True)
            self.assertIn(marker, lines[m - 1])
            lines[m - 1] = lines[m - 1].replace(marker, "changed", 1)
            b.write_bytes("".join(lines).encode())
            self.assertEqual(matches(review())[0]["semantic_review"]["status"], "stale")

    def test_premise_boundaries(self):
        self.score(GOLD, 20)

    def test_transfer(self):
        self.score(TRANSFER, 11)

    def test_clients(self):
        self.score(CLIENTS, 9)

    def score(self, labels, minimum):
        raw, actual = {}, {key: set() for key in labels}
        for key in labels:
            data = self.load_document(key).read_bytes()
            raw[key] = data.decode("utf-8-sig").splitlines()
        for fact in self.graph()[0].facts:
            if fact["kind"] != "doc.unit":
                continue
            key, line, unit = fact["file"][:-3], fact["line"], fact["detail"]
            body = "\n".join(raw[key][line - 1:unit["end"]])
            for part in unit.get("propositions", ()):
                fields = part["fields"]
                if "trigger" in fields and "condition" in fields:
                    actual[key].add((*position(line, body, fields["trigger"][0]),
                                     *position(line, body, fields["condition"][1])))
        hits = extras = misses = 0
        for key, expected in labels.items():
            found = actual[key]
            hits += len(found & expected)
            extras += len(found - expected)
            misses += len(expected - found)
            print(key, "missed", sorted(expected - found), "unexpected", sorted(found - expected))
        print(f"TP={hits} FP={extras} FN={misses} precision={hits/max(1,hits+extras):.1%} recall={hits/(hits+misses):.1%}")
        self.assertEqual(extras, 0)
        self.assertGreaterEqual(hits, minimum)


@unittest.skipUnless(os.getenv("ARCH4DOCS_HISTORY"), "requires the pinned revisions and their parents")
class HistoricalChanges(Documents):
    """Apply only upstream production edits to the parent. Never execute upstream code."""

    def queue_replay(self, rev, match, expected):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "p-queue"
        if not repo.is_dir():
            self.skipTest("requires p-queue under ARCH4DOCS_HISTORY")

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        manual = self.write("readme.md", read(rev + "^", "readme.md"))
        code = "source/index.ts"
        self.write(code, read(rev + "^", code))
        self.commit()
        self.write(code, read(rev, code))
        for docs in (service.context(self.root)["architecture"]["documents"],
                     self.check(scope="changed")["architecture"]["documents"]):
            hits = [(r["line"], r["target"], r["target_line"]) for r in docs["maintenance"]["items"]
                    if r.get("match") == match]
            self.assertEqual(sorted(hits), [(line, code, target) for line, target in expected])
        self.assertEqual(manual.read_bytes(), read(rev + "^", "readme.md"))

    def test_event_guard_covers_every_changed_event(self):
        self.queue_replay("aeedf53ccdbff336dfbacdea13cee24516f87978", "behavior",
                          [(588, 857), (592, 857), (629, 857)])

    def test_queue_return_contract_points_to_general_result(self):
        self.queue_replay("36e83aa7c58deed3be055001e4786eed5bc17281", "return_contract", [(251, 825)])

    def replay(self, project, revision, witnesses, *, query="", metadata=False, site=False):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / project

        def git(*args):
            return subprocess.check_output(["git", "-C", str(repo), *args])

        def sources(rev):
            extra = {"pyproject.toml", "setup.py"} if metadata else set()
            names = git("ls-tree", "-r", "--name-only", rev, "--", project, "docs", *sorted(extra)).decode().splitlines()
            return {p for p in names if p in extra or (p.startswith("docs/") and p.endswith(".md")) or (
                p.startswith(project + "/") and p.endswith(".py") and "/tests/" not in p)}

        def restore(rev, paths):
            data = git("-c", "core.autocrlf=false", "archive", "--format=zip", rev, "--", *sorted(paths))
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for path in paths:
                    self.assertFalse(Path(path).is_absolute() or ".." in Path(path).parts)
                    self.write(path, archive.read(path))

        parent = revision + "^"
        old, new = sources(parent), sources(revision)
        changed = set(git("diff", "--name-only", parent, revision).decode().splitlines())
        restore(parent, old)
        if site:
            self.write("mkdocs.yml", git("show", parent + ":mkdocs.yml"))
        self.commit()
        before = {p: (self.root / p).read_bytes() for p in old if p.startswith("docs/")}
        for path, line, marker in witnesses:
            self.assertIn(path, changed)
            self.assertIn(marker, before[path].decode().splitlines()[line - 1])
        code = {p for p in changed if not p.startswith("docs/")} & (old | new)
        self.assertTrue(new & code)
        restore(revision, new & code)
        for path in (old - new) & code:
            (self.root / path).unlink()
        start = time.perf_counter()
        work = service.context(self.root)["architecture"]["documents"].get("maintenance", {})
        elapsed = time.perf_counter() - start
        self.first_page = work.get("items", ())
        points = {(r["file"], r["line"]) for r in work.get("items", ())}
        missed = [(p, n) for p, n, _ in witnesses if (p, n) not in points]
        print(revision[:7], "first page missed", missed, "priority", work.get("priority_total", 0),
              "total", work.get("total", 0), "seconds", round(elapsed, 3))
        if query:
            explicit = service.context(self.root, query=query)["architecture"]["documents"]["maintenance"]
            points.update((r["file"], r["line"]) for r in explicit["items"])
        self.assertEqual(before, {p: (self.root / p).read_bytes() for p in before})
        return points

    @unittest.skipUnless(os.getenv("ARCH4DOCS_PANEL"), "set ARCH4DOCS_PANEL to report the fixed history panel")
    def test_history_panel(self):
        # Editorial changes and insertions have separate denominators. Never treat
        # an unchanged insertion neighbour or an entire file as a changed line.
        panel = {
            "httpx": [
                ("392dbe45f086d0877bd288c5d68abf860653b680", "mixed"),
                ("b40c04dfa604db0a5f9b48c12268c0a0c63c71d2", "revision"),
                ("57daabf673705954afa94686c0002801c93d31f3", "revision"),
                ("67c297069f3d6b034069882428e4c1dd303d693c", "revision"),
                ("2a08edc4714ea18f8bda893dc7c723972af58bd6", "mixed"),
                ("4f8068a7ade1f4d10403e325ed2354109df1724f", "revision"),
                ("82ba15b52189eacec74f2ec7dbd81f3c70a69261", "editorial"),
                ("35164b7a64fbda91629778f37f05afd6ac3f17ee", "release"),
            ],
            "mkdocs": [
                ("0998fec7eb32d269f02c6d87071d6163c251db30", "release"),
                ("a793da267bd8d8c9bd52415094835d6a498c8591", "mixed"),
                ("3e809b6bd675e77e545acdbbb121330bbbf9bbb4", "mixed"),
                ("04cca3bff7a39b9e18a20024878ff17316553e19", "mixed"),
                ("dc45916aa1cc4b4d4796dd45656bd1ff60d4ce44", "addition"),
                ("0d9e3414e128b1fb1397c22ef60846f762b45a01", "release"),
                ("aef55990b9c6054d25dbdfdaa9cf3a0e833add93", "mixed"),
                ("25f4ea153322357c31d15fe601c4ea743028aefa", "editorial"),
            ],
        }
        metadata = os.environ["ARCH4DOCS_PANEL"] != "source"
        # (old insertion boundary, start of the relevant old passage).
        # Split distinct examples, option lists and new sections under the same heading.
        anchors = {
            "392dbe4": {121: 105}, "2a08edc": {676: 668}, "dc45916": {431: 430},
            "a793da2": {845: 794}, "3e809b6": {297: 296, 331: 294},
            "04cca3b": {376: 367, 399: 393, 416: 404}, "aef5599": {405: 357},
        }
        totals = {}
        for project, samples in panel.items():
            repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / project
            for rev, category in samples:
                case = HistoricalChanges()
                case.setUp()
                try:
                    points = case.replay(project, rev, [], metadata=metadata)
                finally:
                    case.doCleanups()
                print(rev[:7], "behavior", [(r["file"], r["line"]) for r in case.first_page
                                             if r.get("match") == "behavior"])
                patch = subprocess.check_output([
                    "git", "-C", str(repo), "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                    "--diff-filter=M", "-U0", rev + "^", rev, "--", "docs/*.md", ":(exclude)docs/about/release-notes.md"
                ]).decode()
                suggested = {(r["file"], r["line"]) for r in case.first_page if r["action"] == "review_addition"}
                edits = additions = located = 0
                old_ranges = []
                outside = set(suggested)
                for block in patch.split("diff --git ")[1:]:
                    path = block.split(" b/", 1)[0][2:]
                    for start, size in re.findall(r"^@@ -(\d+)(?:,(\d+))? ", block, re.M):
                        if size == "0":
                            additions += 1
                            heading = anchors[rev[:7]][int(start)]
                            matches = {(file, n) for file, n in outside if file == path and heading <= n <= int(start)}
                            if matches:
                                located += 1
                                outside.remove(max(matches))
                            continue
                        edits += 1
                        old_ranges.append((path, range(int(start), int(start) + int(size or 1))))
                # A neighbouring list item can also have a whitespace-only edit.
                # Never award the same location both an insertion and an old-hunk hit.
                remaining = points - (suggested - outside)
                hits = sum(any((path, n) in remaining for n in span) for path, span in old_ranges)
                self.assertGreater(edits + additions, 0)
                print(rev[:7], category, "old hunks", hits, "/", edits, "insertions", located, "/", additions,
                      "outside insertion targets", sorted(outside))
                counts = totals.setdefault(category, [0] * 7)
                for i, value in enumerate((1, hits > 0, hits, edits, additions, located, len(outside))):
                    counts[i] += value
        print("metadata", metadata, "cases, any old hit, matched hunks, old hunks, insertions, located, outside", totals)
        self.assertEqual(sum(v[4] for v in totals.values()), 10)
        self.assertEqual(sum(v[0] for v in totals.values()), 16)

    @unittest.skipIf(sys.version_info < (3, 11), "dependency comparison uses standard TOML support")
    def test_httpx_removed_dependency_preserves_promoted_child(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "httpx"
        revision = "57daabf673705954afa94686c0002801c93d31f3"
        locations = {"README.md": 131, "docs/index.md": 112}

        def read(rev, name):
            return subprocess.check_output(["git", "-C", str(repo), "show", rev + ":" + name])

        for name in [*locations, "pyproject.toml"]:
            self.write(name, read(revision + "^", name))
        self.commit()
        self.write("pyproject.toml", read(revision, "pyproject.toml"))
        for report in (service.context(self.root), self.check(scope="changed")):
            rows = report["architecture"]["documents"]["maintenance"]["items"]
            self.assertEqual({(r["file"], r["line"], r["match"]) for r in rows},
                             {(name, line, "removed_dependency") for name, line in locations.items()})
        for name, line in locations.items():
            original = (self.root / name).read_bytes().splitlines(keepends=True)
            self.assertIn(b"rfc3986", original[line - 1])
            self.assertIn(b"idna", original[line])
            original[line - 1:line + 1] = [original[line].removeprefix(b"  ")]
            self.write(name, b"".join(original))
            self.assertEqual((self.root / name).read_bytes(), read(revision, name))
        # Only the two affected pages are restored. Missing assets elsewhere in the
        # temporary tree must not conceal a stale package hint on a later page.
        docs = service.context(self.root, ["pyproject.toml"])["architecture"]["documents"]
        self.assertNotIn("maintenance", docs)
        self.assertFalse(any(f["detail"].get("package") == "rfc3986" for f in self.graph()[0].facts
                             if f["kind"] == "doc.unit"))

    def test_httpx_withdrawn_transport_contract(self):
        revision = "4f8068a7ade1f4d10403e325ed2354109df1724f"
        path = "docs/advanced.md"
        self.replay("httpx", revision, [(path, 1054, "API")])
        self.assertEqual([(r["file"], r["line"]) for r in self.first_page
                          if r.get("match") == "withdrawn_sentence"], [(path, 1054)])
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "httpx"
        self.write(path, subprocess.check_output(["git", "-C", str(repo), "show", revision + ":" + path]))
        docs = service.context(self.root)["architecture"]["documents"]
        self.assertFalse(any(r.get("match") == "withdrawn_sentence"
                             for r in docs.get("maintenance", {}).get("items", [])))

    def test_mkdocs_config_growth_separates_nested_examples_and_new_sections(self):
        doc = "docs/user-guide/configuration.md"
        for rev, expected in [
            ("04cca3bff7a39b9e18a20024878ff17316553e19", {
                (375, "config_example", "validation.links.anchors"),
                (414, "config_list", "validation.links.anchors")}),
            ("3e809b6bd675e77e545acdbbb121330bbbf9bbb4", {(294, "config_neighbor", "draft_docs")}),
        ]:
            case = HistoricalChanges()
            case.setUp()
            try:
                case.replay("mkdocs", rev, [], metadata=True)
                rows = [r for r in case.first_page if r["action"] == "review_addition"]
                self.assertEqual({(r["line"], r["match"], r["edited_name"]) for r in rows
                                  if r["file"] == doc}, expected)
                self.assertEqual(len(rows), len(expected))
                repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "mkdocs"
                revised = subprocess.check_output(["git", "-C", str(repo), "show", rev + ":" + doc])
                case.write(doc, revised)
                report = service.context(case.root, ["mkdocs/commands/build.py", "mkdocs/structure/files.py"])
                work = report["architecture"]["documents"].get("maintenance", {})
                self.assertFalse(any(r["action"] == "review_addition" for r in work.get("items", ())))
            finally:
                case.doCleanups()

    def test_httpx_setup_expansion_reaches_list_and_unsupported_feature(self):
        rev = "8dc9b6bd59114439128d23a60609bee09daf508c"
        self.replay("httpx", rev, [("docs/advanced.md", 390, "SOCKS")], metadata=True)
        rows = [r for r in self.first_page if r.get("edited_name") == "httpx[socks]"]
        self.assertCountEqual([(r["file"], r["line"], r["match"]) for r in rows], [
            ("docs/index.md", 123, "optional_group"),
            ("docs/advanced.md", 390, "support_statement"),
        ])
        for row in rows:
            page = self.root / row["file"]
            lines = page.read_bytes().splitlines(keepends=True)
            if row["match"] == "optional_group":
                lines.insert(row["line"], b"* `socksio` - optional SOCKS5 support with `httpx[socks]`.\n")
            else:
                lines[row["line"] - 1] = b"Install `httpx[socks]` to use a SOCKS5 proxy.\n"
            page.write_bytes(b"".join(lines))
        docs = self.check(scope="changed")["architecture"]["documents"]
        self.assertFalse(any(r.get("edited_name") == "httpx[socks]"
                             for r in docs.get("maintenance", {}).get("items", ())))

    def test_mkdocs_added_flag_revisits_command_limitation_without_query(self):
        rev = "930ae26a55436f7e1706d6076befb2853c8a0285"
        name = "docs/user-guide/configuration.md"
        self.replay("mkdocs", rev, [(name, 313, "mkdocs serve")])
        row, = [r for r in self.first_page if r.get("match") == "command_limit"]
        self.assertEqual((row["file"], row["line"], row["edited_name"]), (name, 313, "mkdocs serve --clean"))
        page = self.root / name
        lines = page.read_bytes().splitlines(keepends=True)
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "mkdocs"
        expected = subprocess.check_output(["git", "-C", str(repo), "show", rev + ":" + name])
        at = row["line"] - 1
        lines[at] = expected.splitlines(keepends=True)[at]
        page.write_bytes(b"".join(lines))
        self.assertEqual(page.read_bytes(), expected)
        docs = self.check(scope="changed")["architecture"]["documents"]
        self.assertFalse(any(r.get("match") == "command_limit" for r in docs.get("maintenance", {}).get("items", ())))

    def test_mkdocs_protected_source_uses_original_task_for_configuration_examples(self):
        rev = "7ab01c24ffb64baf89f66e6a9c33679678a5484c"
        self.replay("mkdocs", rev, [])
        self.assertIn("private_source", service.context(self.root)["architecture"]["documents"]["discovery_limits"])
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "mkdocs"
        task = subprocess.check_output(["git", "-C", str(repo), "log", "-1", "--format=%s", rev]).decode()
        docs = service.context(self.root, query=task)["architecture"]["documents"]
        row, = [r for r in docs["occurrences"] if r.get("setting_examples")]
        self.assertEqual((row["file"], row["line"]), ("docs/user-guide/configuration.md", 798))
        self.assertEqual([s["start"] for s in row["setting_examples"]], [807, 815, 828])

    def test_mkdocs_new_api_has_an_existing_neighbor(self):
        rev = "dc45916aa1cc4b4d4796dd45656bd1ff60d4ce44"
        path = "docs/dev-guide/plugins.md"
        self.replay("mkdocs", rev, [(path, 430, "event_priority")])
        rows = [r for r in self.first_page if r["action"] == "review_addition"]
        self.assertEqual([(r["file"], r["line"], r["edited_name"]) for r in rows],
                         [(path, 430, "mkdocs.plugins.CombinedEvent")])
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "mkdocs"
        expected = subprocess.check_output(["git", "-C", str(repo), "show", rev + ":" + path])
        original = (self.root / path).read_bytes().splitlines(keepends=True)
        original[431:431] = expected.splitlines(keepends=True)[431:437]
        self.assertEqual(self.write(path, b"".join(original)).read_bytes(), expected)
        work = service.context(self.root, ["mkdocs/plugins.py"])["architecture"]["documents"]["maintenance"]
        self.assertFalse(any(r["action"] == "review_addition" for r in work["items"]))

    @unittest.skipIf(sys.version_info < (3, 11), "extra comparison uses standard TOML support")
    def test_httpx_new_decoder_has_list_and_prose_anchors(self):
        rev = "392dbe45f086d0877bd288c5d68abf860653b680"
        self.replay("httpx", rev, [], metadata=True)
        self.assertEqual({(r["file"], r["line"], r["match"]) for r in self.first_page
                          if r["action"] == "review_addition"}, {
            ("docs/index.md", 121, "optional_group"),
            ("docs/quickstart.md", 101, "registry_peers"),
            ("docs/quickstart.md", 365, "registry_peers"),
        })

    def test_only_editing_a_manual_finds_remaining_commands_and_runtime_requirements(self):
        cases = [
            ("mkdocs", "0bf4963090b07e6e5a7807426ac4723f7bebf7a2", "docs/about/contributing.md", 88,
             {"docs/dev-guide/themes.md": 1041, "docs/dev-guide/translations.md": 41,
              "docs/user-guide/localizing-your-theme.md": 20}, ["docs/about/release-notes.md"]),
            ("httpx", "5af6123fff096524b33b8f850ae7017ff1c3d9ac", "docs/index.md", 148,
             {"README.md": 106, "README_chinese.md": 106}, []),
        ]
        for project, revision, page, at, expected, other in cases:
            with self.subTest(project=project):
                case = HistoricalChanges()
                case.setUp()
                self.addCleanup(case.doCleanups)
                repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / project

                def read(tag, name):
                    return subprocess.check_output(["git", "-C", str(repo), "show", tag + ":" + name])

                for path in [page, *expected, *other]:
                    case.write(path, read(revision + "^", path))
                case.commit()
                case.write(page, read(revision, page))
                work = service.context(case.root)["architecture"]["documents"]["maintenance"]
                rows = [r for r in work["items"] if r.get("match") == "previous_text"]
                self.assertCountEqual([(r["file"], r["line"], r["target"], r["target_line"]) for r in rows],
                                      [(path, line, page, at) for path, line in expected.items()])
                for path in [*expected, *other]:
                    self.assertEqual((case.root / path).read_bytes(), read(revision + "^", path))

    def test_mkdocs_catalog_move_reaches_pages_and_reference_definitions(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "mkdocs"
        rev = "3363c615de2efe61f067d4ce3517da00a27ac8a6"
        source = "mkdocs/__main__.py"

        def git(*args):
            return subprocess.check_output(["git", "-C", str(repo), *args])

        pages = git("ls-tree", "-rz", "--name-only", rev + "^").decode().split("\0")
        for name in [source, *(p for p in pages if p.endswith(".md"))]:
            self.assertFalse(Path(name).is_absolute() or ".." in Path(name).parts)
            self.write(name, git("show", rev + "^:" + name))
        self.commit()
        self.write(source, git("show", rev + ":" + source))
        work = service.context(self.root)["architecture"]["documents"]["maintenance"]
        rows = [r for r in work["items"] if r.get("match") == "source_address"]
        expected = git("diff", "--name-only", rev + "^", rev, "--", "*.md").decode().splitlines()
        self.assertEqual({r["file"] for r in rows}, set(expected))
        self.assertEqual(len(rows), 11)
        for name in expected:
            page = self.root / name
            lines = page.read_bytes().splitlines(keepends=True)
            for row in rows:
                if row["file"] == name:
                    i = row["line"] - 1
                    lines[i] = lines[i].replace(b"/mkdocs/best-of-mkdocs", b"/mkdocs/catalog")
            page.write_bytes(b"".join(lines))
        docs = self.check(scope="changed")["architecture"]["documents"]
        self.assertFalse(any(r.get("match") == "source_address"
                             for r in docs.get("maintenance", {}).get("items", ())))

    def test_httpx_task_query_repairs_only_wrong_iterator_signatures(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "httpx"
        rev = "deb904dd156157a596290b9a94e91943d6cf316e"

        def git(*args):
            return subprocess.check_output(["git", "-C", str(repo), "-c", "core.autocrlf=false", *args])

        tree = git("archive", "--format=zip", rev + "^", "--", "*.md")
        with zipfile.ZipFile(io.BytesIO(tree)) as pages:
            for name in pages.namelist():
                if name.endswith(".md"):
                    self.assertFalse(Path(name).is_absolute() or ".." in Path(name).parts)
                    self.write(name, pages.read(name))
        self.commit()
        query = "Remove `chunk_size` from the API documentation for `iter_lines` variants"
        docs = service.context(self.root, query=query)["architecture"]["documents"]
        first = docs["occurrences"][:2]
        self.assertEqual([(r["file"], r["match_line"]) for r in first],
                         [("docs/api.md", 79), ("docs/api.md", 86)])
        path = self.root / first[0]["file"]
        lines = path.read_bytes().splitlines(keepends=True)
        for row in first:
            at = row["match_line"] - 1
            lines[at] = lines[at].replace(b"iter_lines([chunk_size])", b"iter_lines()")
        path.write_bytes(b"".join(lines))
        self.assertEqual(path.read_bytes(), git("show", rev + ":docs/api.md"))

    def test_httpx_python_floor(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "httpx"
        revision = "b40c04dfa604db0a5f9b48c12268c0a0c63c71d2"
        expected = {"README.md": 106, "README_chinese.md": 104, "docs/index.md": 147}

        def read(rev, name):
            return subprocess.check_output(["git", "-C", str(repo), "show", rev + ":" + name])

        sources = ["pyproject.toml", "httpx/_compat.py"]
        for name in [*expected, *sources]:
            self.write(name, read(revision + "^", name))
        self.commit()
        for name in sources:
            self.write(name, read(revision, name))
            for report in (service.context(self.root), self.check(scope="changed")):
                work = report["architecture"]["documents"]["maintenance"]
                self.assertEqual({(r["file"], r["line"]) for r in work["items"] if r.get("match") == "runtime"},
                                 set(expected.items()))
        for name, line in expected.items():
            doc = self.root / name
            original = doc.read_bytes().splitlines(keepends=True)
            original[line - 1] = original[line - 1].replace(b"3.7+", b"3.8+")
            doc.write_bytes(b"".join(original))
            self.assertEqual(doc.read_bytes(), read(revision, name))
        work = service.context(self.root)["architecture"]["documents"].get("maintenance", {})
        self.assertFalse(any(r.get("match") == "runtime" for r in work.get("items", ())))

    def test_httpx_transport(self):
        rows = [("docs/advanced/transports.md", 60, "Client(app="), ("docs/async.md", 216, "AsyncClient(app=")]
        hits = self.replay("httpx", "cabd1c095e52e2f67ab63ec17941d3a539d7c877", rows)
        self.assertTrue(all((p, n) in hits for p, n, _ in rows))

    def test_httpx_proxy(self):
        row = ("docs/advanced.md", 507, "proxies")
        self.assertIn(row[:2], self.replay("httpx", "f8981f3d124f9b8db9073fd5c8afa11acb55a738", [row]))

    def test_httpx_ssl(self):
        row = ("docs/advanced/ssl.md", 7, "verify")
        self.assertIn(row[:2], self.replay("httpx", "8e36f2bc685dfbe43cd7503bc1c422a6ed6e05a5", [row]))

    def test_mkdocs_script_option(self):
        row = ("docs/user-guide/configuration.md", 401, "extra_javascript")
        self.assertIn(row[:2], self.replay("mkdocs", "32d8c3a986e146cb0b549e024335c6910c3070dc", [row]))

    def test_mkdocs_navigation_section(self):
        row = ("docs/user-guide/configuration.md", 336, "exclude")
        points = self.replay("mkdocs", "d107e6d32c1d9cdb59f4f58a1f6371d377d6d18f", [row])
        self.assertIn("not_in_nav", (self.root / row[0]).read_text(encoding="utf8").splitlines()[331])
        self.assertIn(row[:2], points)
        doc = self.root / row[0]
        old = doc.read_bytes().splitlines(keepends=True)
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "mkdocs"
        version = "d107e6d32c1d9cdb59f4f58a1f6371d377d6d18f"
        revised = subprocess.check_output(["git", "-C", str(repo), "show", version + ":" + row[0]])
        # Replace only the reviewed note. All other bytes must already match.
        old[335:336] = revised.splitlines(keepends=True)[335:338]
        doc.write_bytes(b"".join(old))
        self.assertEqual(doc.read_bytes(), revised)
        work = service.context(self.root)["architecture"]["documents"]["maintenance"]
        self.assertFalse(any(r.get("match") == "option_behavior" and r["file"] == row[0]
                             for r in work["items"]))

    def test_mkdocs_private_config_requires_explicit_symbol(self):
        row = ("docs/user-guide/configuration.md", 145, "google_analytics")
        hits = self.replay("mkdocs", "80feaf03a42dacdd0740259b647014d5f0f9d839", [row], query=row[2])
        self.assertIn(row[:2], hits)
        docs = service.context(self.root)["architecture"]["documents"]
        self.assertIn("private_source", docs["discovery_limits"])
        self.assertNotIn("maintenance", docs)

    def test_httpx_return_contract(self):
        revision = "9415af643f23600403740baad0a466edc5cdbec1"
        rows = [("docs/api.md", 73, "raise_for_status"), ("docs/quickstart.md", 291, "None")]
        hits = self.replay("httpx", revision, rows)
        self.assertTrue(all(row[:2] in hits for row in rows))
        # Apply the two reviewed corrections without disturbing unrelated examples.
        for (path, line, _), old, new in zip(rows, (b"**None**", b"simply return `None`"),
                                             (b"**Response**", b"return the `Response` instance")):
            doc = self.root / path
            source = doc.read_bytes().splitlines(keepends=True)
            self.assertEqual(source[line - 1].count(old), 1)
            source[line - 1] = source[line - 1].replace(old, new)
            doc.write_bytes(b"".join(source))
            repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "httpx"
            upstream = subprocess.check_output(["git", "-C", str(repo), "show", revision + ":" + path])
            self.assertEqual(source[line - 1], upstream.splitlines(keepends=True)[line - 1])
        work = service.context(self.root)["architecture"]["documents"].get("maintenance", {})
        self.assertFalse(any(r.get("match") == "return_value" for r in work.get("items", ())))

    def test_public_examples(self):
        for repo, revision, row in [
            ("httpx", "1805ee0d22f96e2b29f0500dd3076e10020004bf", ("docs/advanced/ssl.md", 18, "ssl_context=")),
            ("mkdocs", "7245a636cc1a2b4018d74f1e271a4b7f61bce5e0",
             ("docs/user-guide/configuration.md", 420, "absolute_links:")),
            ("mkdocs", "9e443d212058306984e20ef6daf6939ca402d6bc",
             ("docs/user-guide/configuration.md", 395, "anchors:")),
        ]:
            with self.subTest(revision=revision):
                case = HistoricalChanges()
                case.setUp()
                try:
                    self.assertIn(row[:2], case.replay(repo, revision, [row]))
                finally:
                    case.doCleanups()

    def replay_defaults(self, rev, owner, expected):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "mkdocs"

        def git(*args):
            return subprocess.check_output(["git", "-C", str(repo), "-c", "core.autocrlf=false", *args])

        source = f"mkdocs/themes/{owner}/mkdocs_theme.yml"
        script = f"mkdocs/themes/{owner}/js/base.js"
        production = [source] + ([script] if rev.startswith("a836155") else [])
        data = git("archive", "--format=zip", rev + "^", "docs", "mkdocs.yml", *production)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for name in archive.namelist():
                if name.endswith("/"):
                    continue
                self.assertFalse(Path(name).is_absolute() or ".." in Path(name).parts)
                self.write(name, archive.read(name))
        self.commit()
        for name in production:
            self.write(name, git("show", rev + ":" + name))
        old = {p: p.read_bytes() for p in (self.root / "docs").rglob("*") if p.is_file()}
        docs = service.context(self.root)["architecture"]["documents"]
        rows = docs.get("maintenance", {}).get("items", [])
        self.assertTrue(all(p.read_bytes() == body for p, body in old.items()))
        if not expected:
            self.assertFalse(any(r["action"] == "review_option_list" for r in rows))
            return
        first = rows[0]
        title, heading, picture, example, keys = expected
        page = f"docs/user-guide/{title}.md"
        self.assertEqual((first["file"], first["line"], first["target"], first["action"]),
                         (page, heading, source, "review_option_list"))
        self.assertEqual(first["missing_keys"], keys)
        self.assertEqual(first["asset_lines"], [picture])
        self.assertIn(example, first["example_lines"])
        if owner == "mkdocs":
            self.assertEqual(first["site_theme_line"], 9)
        else:
            self.assertNotIn("site_theme_line", first)
        if rev.startswith("a836155"):
            self.assertFalse(any(r["file"].endswith("/deploying-your-docs.md") for r in rows))
        # Check retraction independently from detecting the old location. One
        # upstream change had no manual patch, so supply its option locally.
        if owner == "readthedocs":
            lines = old[self.root / page].splitlines(keepends=True)
            lines.insert(first["peer_lines"][0] - 1, b"* `hljs_style`: Select the syntax highlighting style.\n\n")
            self.write(page, b"".join(lines))
        else:
            self.write(page, git("show", rev + ":" + page))
        current = self.check(scope="changed")["architecture"]["documents"]
        self.assertFalse(any(r["action"] == "review_option_list"
                             for r in current.get("maintenance", {}).get("items", [])))
        self.assertTrue(all(p.read_bytes() == body for p, body in old.items() if p != self.root / page))

    def test_theme_option_context(self):
        guide = "choosing-your-theme"
        for rev, owner, expected in [
            ("a83615554940f681b9c292b21de78e84616017c8", "mkdocs",
             (guide, 19, 24, 39, ["color_mode", "hljs_style_dark", "user_color_mode_toggle"])),
            ("ea1c6c468d6700c88875189421640634cc408e62", "readthedocs",
             (guide, 128, 134, 145, ["hljs_style"])),
            ("15e31f7e68cd2bcdaa0dc8728f510aa924b10f02", "mkdocs",
             ("styling-your-docs", 25, 31, 46, ["nav_style"])),
            ("8353493606344f3b25922e2a877c4b8485827a69", "mkdocs", None),
        ]:
            with self.subTest(revision=rev):
                case = HistoricalChanges()
                case.setUp()
                try:
                    case.replay_defaults(rev, owner, expected)
                finally:
                    case.doCleanups()

    def test_review_resources_removed_while_rewriting_real_pages(self):
        # Remove just the link markup and retain the readable caption. This
        # leaves no dangling link for a current-tree checker to diagnose.
        cases = [
            ("mkdocs", "694a6028f649de6881ddc13496077856dcb3abc6",
             "docs/user-guide/choosing-your-theme.md", 24, "embed", "docs/img/mkdocs.png"),
            ("httpx", REVISIONS["httpx"], "docs/advanced/proxies.md", 1, "external", None),
            ("commander", "6d7d1143f1a681dae2116f216cf255212a6208f8", "Readme.md", 74,
             "file", "examples/split.js"),
        ]
        for project, revision, path, line, kind, asset in cases:
            if project == "commander" and not os.getenv("ARCH4DOCS_COMMANDER"):
                continue
            with self.subTest(project=project):
                repo = (Path(os.environ["ARCH4DOCS_COMMANDER"]) if project == "commander"
                        else Path(os.environ["ARCH4DOCS_HISTORY"]) / project)
                case = HistoricalChanges()
                case.setUp()
                self.addCleanup(case.doCleanups)
                self.check_removed_resource(case, repo, revision, path, line, kind, asset)

    def check_removed_resource(self, case, repo, revision, path, line, kind, asset):
        def raw(name):
            return subprocess.check_output(["git", "-C", str(repo), "show", revision + ":" + name])

        original = raw(path)
        doc = case.write(path, original)
        if asset:
            case.write(asset, raw(asset))
        case.commit()
        lines = original.splitlines(keepends=True)
        prior = lines[line - 1]
        replacement, count = re.subn(rb"!?\[([^]]+)\]\([^)]+\)", rb"\1", prior)
        self.assertEqual(count, 1)
        lines[line - 1] = replacement
        doc.write_bytes(b"".join(lines))
        start = time.perf_counter()
        report = service.context(case.root)["architecture"]["documents"]
        row = report["maintenance"]["items"][0]
        print(revision[:7], kind, "review seconds", round(time.perf_counter() - start, 3))
        self.assertEqual((row["action"], row["removed"], row["base_lines"]),
                         ("review_removed_references", {kind: 1}, [line]))
        self.assertEqual(doc.read_bytes(), b"".join(lines))
        lines[row["base_lines"][0] - 1] = prior
        doc.write_bytes(b"".join(lines))
        self.assertEqual(doc.read_bytes(), original)
        if asset:
            self.assertEqual((case.root / asset).read_bytes(), raw(asset))
        after = service.context(case.root)["architecture"]["documents"]
        self.assertFalse(any(r["action"] == "review_removed_references"
                             for r in after.get("maintenance", {}).get("items", [])))

    def test_repaired_document_anchors_do_not_report_removed_resources(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "httpx"
        revision = "be56b747350008b7b0456242691919f9086c0f32"
        path = "docs/index.md"

        def raw(tag, name):
            return subprocess.check_output(["git", "-C", str(repo), "show", tag + ":" + name])

        for name in (path, "docs/async.md", "docs/advanced/transports.md"):
            self.write(name, raw(revision + "^", name))
        self.commit()
        self.write(path, raw(revision, path))
        docs = service.context(self.root)["architecture"]["documents"]
        self.assertFalse(any(r["action"] == "review_removed_references"
                             for r in docs.get("maintenance", {}).get("items", [])))
        links = [f["detail"] for f in self.graph()[0].facts if f["kind"] == "doc.link"
                 and f["file"] == path and f["line"] == 71]
        self.assertEqual([r["status"] for r in links], ["resolved", "resolved"])

    def test_mkdocs_replaced_screenshot(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "mkdocs"
        revision = "fa52d3ae71251ae1c760cbe9b31caced816573d1"
        asset = "docs/img/readthedocs.png"
        data = subprocess.check_output(["git", "-C", str(repo), "archive", "--format=zip", revision + "^", "docs"])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.namelist():
                if member.startswith("docs/") and ".." not in Path(member).parts and not member.endswith("/"):
                    self.write(member, archive.read(member))
        self.commit()
        self.graph()
        self.write(asset, subprocess.check_output(["git", "-C", str(repo), "show", revision + ":" + asset]))
        expected = {("docs/getting-started.md", 137), ("docs/user-guide/choosing-your-theme.md", 117)}
        for report in (service.context(self.root), self.check(scope="changed")):
            work = report["architecture"]["documents"]["maintenance"]
            self.assertEqual(work["total"], 2)
            self.assertEqual({(r["file"], r["line"]) for r in work["items"]
                              if r["target"] == asset and r["action"] == "review_resource"}, expected)

    def restore_site(self, project, revision):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / project

        def git(*args):
            return subprocess.check_output(["git", "-C", str(repo), *args])

        data = git("-c", "core.autocrlf=false", "archive", "--format=zip", revision + "^", "docs", "mkdocs.yml")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for name in archive.namelist():
                if name == "mkdocs.yml" or name.startswith("docs/") and name.endswith(".md"):
                    self.assertFalse(Path(name).is_absolute() or ".." in Path(name).parts)
                    self.write(name, archive.read(name))
        self.commit()
        return git

    def test_ky_retry_change_keeps_upload_note_visible_until_updated(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "ky"
        if not repo.is_dir():
            self.skipTest("requires ky under ARCH4DOCS_HISTORY")
        rev = "242c32728a4be7eacfa08bca1ae0b209444f83d1"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        page = "readme.md"
        code = "source/types/options.ts"
        self.write(page, read(rev + "^", page))
        self.write(code, read(rev + "^", code))
        self.commit()
        self.write(code, read(rev, code))
        for docs in (service.context(self.root)["architecture"]["documents"],
                     self.check(scope="changed")["architecture"]["documents"]):
            first = docs["maintenance"]["items"][0]
            self.assertEqual((first.get("match"), first["line"], first["target"], first["target_line"]),
                             ("property_note", 807, code, 322))
        self.write(page, read(rev, page))
        docs = service.context(self.root)["architecture"]["documents"]
        self.assertFalse(any(r.get("match") == "property_note"
                             for r in docs.get("maintenance", {}).get("items", [])))
        self.assertTrue(any(f["kind"] == "doc.link" and f["line"] == 833 and f["detail"]["status"] == "resolved"
                            and f["detail"].get("fragment") == "hooksbeforeretry" for f in self.graph()[0].facts))

    def test_dotenv_runner_migration_reaches_test_and_documentation_commands(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "python-dotenv"
        if not repo.is_dir():
            self.skipTest("requires python-dotenv under ARCH4DOCS_HISTORY")
        rev = "02b68577f37da2c4f4b9377d7a0ca2b58fdacf20"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def hits(data):
            work = data["architecture"]["documents"].get("maintenance", {})
            return [(r["line"], r["target_line"]) for r in work.get("items", []) if r.get("match") == "build_command"]

        page = "CONTRIBUTING.md"
        for path in ("Makefile", "requirements.txt", page):
            self.write(path, read(rev + "^", path))
        self.commit()
        self.write("Makefile", read(rev, "Makefile"))
        self.assertEqual(hits(service.context(self.root)), [(10, 27), (11, 27), (23, 27), (24, 27)])
        self.write("requirements.txt", read(rev, "requirements.txt"))
        for data in (service.context(self.root), self.check(scope="changed")):
            self.assertEqual(hits(data), [(10, 27), (11, 27), (12, 28), (23, 27), (24, 27)])
            rows = data["architecture"]["documents"]["maintenance"]["items"]
            self.assertEqual([r["line"] for r in rows if r.get("exact_command")], [11, 24])
            self.assertEqual(rows[0]["command_block"], [10, 13])
            self.assertEqual(rows[4]["command_block"], [22, 26])
        old = read(rev + "^", page).splitlines(keepends=True)
        new = read(rev, page).splitlines(keepends=True)
        self.write(page, b"".join(old[:9] + new[9:15] + old[13:]))
        self.assertEqual(hits(service.context(self.root)), [(25, 27), (26, 27)])
        self.write(page, b"".join(new))
        self.assertFalse(hits(service.context(self.root)))

    def test_ora_field_labels_keep_only_same_option_differences(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "ora"
        if not repo.is_dir():
            self.skipTest("requires ora under ARCH4DOCS_HISTORY")
        rev = "bc3a28363a9873304ffb56420cb55fe83a7f41e8"
        self.write("readme.md", subprocess.check_output(["git", "-C", repo, "show", rev + "^:readme.md"]))

        def candidates():
            return [f for f in self.graph()[0].facts if f["kind"] == "doc.candidate"]

        initial = candidates()
        self.assertEqual([(f["line"], f["detail"]["target_line"]) for f in initial], [(292, 284), (310, 300)])
        self.assertTrue(all(f["detail"]["role"] == "duplicate" for f in initial))
        self.write("reference.md", "# API\n\n## text\n\nType: `number`\n\n## options\n\nType: `object`\n")
        row, = [f for f in candidates() if f["detail"]["role"] == "compare"]
        self.assertEqual((row["file"], row["line"], row["detail"]["target"], row["detail"]["target_line"]),
                         ("reference.md", 5, "readme.md", 45))

    def test_p_map_export_contract_keeps_result_and_stop_rules_visible(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "p-map"
        if not repo.is_dir():
            self.skipTest("requires p-map under ARCH4DOCS_HISTORY")
        rev = "a05fd50f318e68712769a8042fa26fda1e300a92"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return {r["target_line"]: r["compare_lines"] for r in docs.get("maintenance", {}).get("items", [])
                    if r.get("match") in ("export_contract", "property_prose")}

        for path in ("index.d.ts", "readme.md"):
            self.write(path, read(rev + "^", path))
        self.commit()
        self.write("index.d.ts", read(rev, "index.d.ts"))
        rows = hits()
        self.assertEqual(set(rows), {7, 31, 236, 271, 312, 355, 359})
        self.assertIn(255, rows[271])
        self.assertIn(288, rows[312])
        manual = read(rev, "readme.md")
        partial = manual.splitlines(keepends=True)
        for n in (91, 119):
            partial[n - 1] = b"\n"
        self.write("readme.md", b"".join(partial))
        self.assertEqual(hits(), {271: [255], 312: [288]})
        self.write("readme.md", manual)
        self.assertFalse(hits())

    def test_p_map_property_prose_tracks_lists_functions_and_multiple_edits(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "p-map"
        if not repo.is_dir():
            self.skipTest("requires p-map under ARCH4DOCS_HISTORY")

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [(r["line"], r["target_line"], r.get("compare_lines")) for r in
                    docs.get("maintenance", {}).get("items", []) if r.get("match") == "property_prose"]

        for rev, expected in (
            ("cada71d3fd121d84be7d1d387e476dd50d82ff39", [(94, 55, [55]), (96, 61, [61]), (101, 65, [65])]),
            ("d9cd930fe93c2b2d39314fe7b73cf3a89460b51c", [(191, 7, [7, 8, 9, 10, 11, 13])]),
            ("1051ec70aa1b0f5e7cafe15c85311729386370c6", [(161, 191, [191])]),
        ):
            with self.subTest(rev=rev):
                for path in ("index.d.ts", "readme.md"):
                    self.write(path, read(rev + "^", path))
                self.commit()
                self.write("index.d.ts", read(rev, "index.d.ts"))
                self.assertEqual(hits(), expected)
                self.write("readme.md", read(rev, "readme.md"))
                self.assertFalse(hits())

    def test_execa_mode_output_retains_string_case_until_duplex_is_covered(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "execa"
        if not repo.is_dir():
            self.skipTest("requires execa under ARCH4DOCS_HISTORY")
        rev = "5ea2900f0dc5cf547da41c428652312632876744"
        src, page = "lib/stdio/handle-async.js", "docs/streams.md"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs.get("maintenance", {}).get("items", []) if r.get("match") == "mode_output"]

        for path in (src, page, "docs/transform.md", "docs/api.md"):
            self.write(path, read(rev + "^", path))
        self.commit()
        self.write(src, read(rev, src))
        initial, = hits()
        self.assertEqual((initial["file"], initial["line"], initial["target_line"]), (page, 50, 82))
        self.assertEqual((initial["output_type"], initial["definition_file"], initial["definition_line"],
                          initial["related_line"]), ("string", "docs/transform.md", 49, 112))
        full = read(rev, page).splitlines(True)
        self.write(page, b"".join(full[:56] + [b"A `WritableStream` accepts bytes and objects.\n"] + full[57:]))
        self.assertEqual(hits(), [initial])
        self.write(page, b"".join(full))
        self.assertFalse(hits())

    def test_execa_property_state_survives_partial_manual_revision(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "execa"
        if not repo.is_dir():
            self.skipTest("requires execa under ARCH4DOCS_HISTORY")
        rev = "f6de9be4d08389c7dfef167b46c08a72f023ad5d"
        source = "types/arguments/options.d.ts"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs.get("maintenance", {}).get("items", []) if r["action"] == "review_property_state"]

        paths = subprocess.check_output(["git", "-C", repo, "ls-tree", "-r", "--name-only", rev + "^", "docs"])
        for path in paths.decode().splitlines():
            if path.endswith(".md"):
                self.write(path, read(rev + "^", path))
        self.write(source, read(rev + "^", source))
        self.commit()
        self.write(source, read(rev, source))
        initial, = hits()
        self.assertEqual((initial["file"], initial["line"], initial["target_line"]), ("docs/errors.md", 59, 197))
        for path in ("docs/api.md", "docs/output.md"):
            self.write(path, read(rev, path))
        self.assertEqual(hits(), [initial])
        self.write("docs/errors.md", read(rev, "docs/errors.md"))
        self.assertFalse(hits())

    def test_ky_condition_pair_points_to_the_public_option_and_both_cases(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "ky"
        if not repo.is_dir():
            self.skipTest("requires ky under ARCH4DOCS_HISTORY")
        rev = "6b6756935c2d62897c89eaeb79cc30bc8cf1f5da"
        src, suite = "source/core/Ky.ts", "test/validation.ts"
        for path in (src, suite, "readme.md"):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", f"{rev}^:{path}"]))
        self.commit()
        for path in (src, suite):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", f"{rev}:{path}"]))
        rows = service.context(self.root)["architecture"]["documents"]["maintenance"]["items"]
        [row] = [r for r in rows if r["action"] == "review_test_conditions"]
        self.assertEqual((row["file"], row["line"], row["edited_name"]), ("readme.md", 737, "throwHttpErrors"))
        self.assertEqual((row["target_line"], row["positive_line"], row["negative_line"]), (666, 110, 95))

    def _yargs_methods(self, rev, sources, page="docs/api.md"):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "yargs"
        if not repo.is_dir():
            self.skipTest("requires yargs under ARCH4DOCS_HISTORY")

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        for path in (*sources, page):
            restore(rev + "^", path)
        self.commit()
        for path in sources:
            restore(rev, path)
        docs = service.context(self.root)["architecture"]["documents"]
        return [r for r in docs.get("maintenance", {}).get("items", [])[:10]
                if r["action"].startswith("review_script_")]

    def test_yargs_list_expansion_checks_untouched_sibling_and_readme(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "yargs"
        if not repo.is_dir():
            self.skipTest("requires yargs under ARCH4DOCS_HISTORY")
        rev = "34d833aab18553aedee4b6cf5c1ad752eb8b8427"
        page = "docs/api.md"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def hits():
            rows, offset = [], 0
            while True:
                docs = service.context(self.root, doc_offset=offset)["architecture"]["documents"]
                work = docs.get("maintenance", {})
                rows.extend((r["file"], r["line"]) for r in work.get("items", [])
                            if r["action"] == "review_list_expansion")
                offset += len(work.get("items", []))
                if not work.get("items") or offset >= work["total"]:
                    return rows

        for path in (page, "README.md"):
            self.write(path, read(rev + "^", path))
        self.commit()
        lines = read(rev + "^", page).splitlines(keepends=True)
        lines[353] = b"Enable completion for commands and options in Bash, Zsh and Fish.\n"
        self.write(page, b"".join(lines))
        self.assertCountEqual(hits(), [("README.md", 40), (page, 1566)])
        self.write(page, read(rev, page))
        self.assertEqual(hits(), [("README.md", 40)])
        self.write("README.md", read(rev, "README.md").replace(b"Bash and Zsh", b"Bash, Zsh and Fish"))
        self.assertFalse(hits())

    def test_yargs_methods_entry(self):
        row, = self._yargs_methods("4ae5f5742e2ce7bd9d7b18f3de25c90a938e5cc3",
                                   ["browser.mjs", "lib/platform-shims/browser.mjs"], "docs/browser.md")
        self.assertEqual((row["line"], row["entry_file"], row["entry_line"]), (3, "browser.mjs", 2))

    def test_yargs_methods_template(self):
        row, = self._yargs_methods("0dd8fe42ce98401fa54fd2458bf248bb38cb064d", ["lib/completion-templates.ts"])
        self.assertEqual((row["line"], row["target_line"]), (351, 53))

    def test_yargs_methods_companion(self):
        row, = self._yargs_methods("34d833aab18553aedee4b6cf5c1ad752eb8b8427",
                                   ["lib/completion-templates.ts", "lib/completion.ts"])
        self.assertEqual((row["line"], row["related_lines"]), (351, [1563]))

    def test_yargs_methods_repeated(self):
        row, = self._yargs_methods("8021675da05763e13d9744aef953be65c0fd878f",
                                   ["lib/yargs-factory.ts", "test/yargs.mjs"])
        self.assertEqual((row["line"], row["test_line"]), (132, 653))

    def test_yargs_methods_nested(self):
        row, = self._yargs_methods("3b865131b31e4bb9959c5bd34dc0a0a0dcf51630", ["lib/utils/apply-extends.ts"])
        self.assertEqual((row["line"], row["related_lines"]), (506, [462]))

    def test_yargs_methods_control(self):
        self.assertFalse(self._yargs_methods("1341519c0a3755072325e1b70f8fbaedd54c4d5b",
                                            ["lib/validation.ts", "test/validation.mjs"]))

    def test_sqlmodel_runtime_examples_compare_retained_notes(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "sqlmodel"
        if not repo.is_dir():
            self.skipTest("requires sqlmodel under ARCH4DOCS_HISTORY")
        rev = "ede8dd062d96310d50fc8c1216dbc85e6029cafb"
        folder = "docs_src/tutorial/fastapi/app_testing/tutorial001_py39/"
        path = folder + "annotations/en/test_main_004.md"
        peer = path.replace("_py39", "_py310")
        page = "docs/tutorial/insert.md"

        def restore(version, name):
            self.write(name, subprocess.check_output(["git", "-C", repo, "show", version + ":" + name]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs.get("maintenance", {}).get("items", []) if r["action"] == "review_runtime_example"]

        for name in ["pyproject.toml", page, path, peer, folder + "main.py"]:
            restore(rev + "^", name)
        self.commit()
        restore(rev, "pyproject.toml")
        (self.root / folder / "main.py").unlink()
        tab, pair = hits()
        self.assertEqual((tab["line"], tab["related_lines"]), (42, [346]))
        self.assertEqual((pair["file"], pair["counterpart"], pair["same_content"]), (path, peer, True))
        restore(rev, page)
        self.assertEqual(hits(), [pair])
        (self.root / path).unlink()
        self.assertFalse(hits())

    def test_sqlmodel_runtime_examples_survive_partial_update(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "sqlmodel"
        if not repo.is_dir():
            self.skipTest("requires sqlmodel under ARCH4DOCS_HISTORY")
        rev = "92af0749e4a83e1efe47bbb30d4c0b815db501fb"
        pages = ["docs/advanced/datetime.md", "docs/tutorial/fastapi/tests.md",
                 "docs_src/tutorial/create_db_and_table/annotations/en/tutorial003.md"]

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [(r["file"], r["line"], r.get("related_lines")) for r in docs.get("maintenance", {}).get("items", [])
                    if r["action"] == "review_runtime_example"]

        for path in [*pages, "pyproject.toml"]:
            restore(rev + "^", path)
        self.commit()
        restore(rev, "pyproject.toml")
        self.assertEqual(hits(), [(pages[0], 30, None), (pages[1], 359, None), (pages[2], 9, [27])])
        for path in pages[::2]:
            restore(rev, path)
        self.assertEqual(hits(), [(pages[1], 359, None)])
        restore(rev, pages[1])
        self.assertFalse(hits())

    def test_sqlmodel_include_distinguishes_overlaps_from_shifted_examples(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "sqlmodel"
        if not repo.is_dir():
            self.skipTest("requires sqlmodel under ARCH4DOCS_HISTORY")
        rev = "8da92357f55f1295c4e39072263106f5122ee34d"
        page = "docs/tutorial/relationship-attributes/cascade-delete-relationships.md"
        folder = "docs_src/tutorial/relationship_attributes/cascade_delete_relationships/"
        sources = [folder + f"tutorial00{i}_py310.py" for i in (3, 4, 5)]

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        for path in [page, *sources]:
            self.write(path, read(rev + "^", path))
        self.commit()
        for path in sources:
            self.write(path, read(rev, path))
        work = service.context(self.root)["architecture"]["documents"]["maintenance"]
        rows = [r for r in work["items"] if r.get("selection_change")]
        self.assertEqual([(r["line"], r["selection_change"]) for r in rows],
                         [(441, "overlap"), (519, "overlap"), (596, "shifted"), (455, "outside"), (533, "outside")])
        current = read(rev, page)
        self.write(page, current)
        actual, = [f["detail"] for f in self.graph()[0].facts if f["kind"] == "doc.link"
                   and f["detail"].get("target") == sources[-1]]
        self.assertEqual(rows[2]["mapped_selection"], {k: actual[k] for k in ("selected_lines", "highlight")})
        self.assertNotIn("mapped_selection", str(service.context(self.root)["architecture"]["documents"]))

    def test_sqlmodel_include_renamed_source_keeps_selections(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "sqlmodel"
        if not repo.is_dir():
            self.skipTest("requires sqlmodel under ARCH4DOCS_HISTORY")
        rev = "92af0749e4a83e1efe47bbb30d4c0b815db501fb"
        page = "docs/advanced/datetime.md"
        src = "docs_src/advanced/datetime/tutorial001.py"
        prior = src.replace(".py", "_py311.py")

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def includes(path):
            return [(f["line"], d["status"], d["selected_lines"], d["highlight"])
                    for f in self.graph()[0].facts if f["kind"] == "doc.link"
                    and (d := f["detail"]).get("target") == path]

        self.write(page, read(rev + "^", page))
        self.write(prior, read(rev + "^", prior))
        self.commit()
        (self.root / prior).unlink()
        self.write(src, read(rev, src))
        missing = includes(prior)
        self.assertEqual([(n, status) for n, status, *_ in missing],
                         [(n, "missing-file") for n in (24, 42, 50)])
        self.write(page, read(rev, page))
        self.assertEqual([(s, h) for _, status, s, h in includes(src) if status == "resolved"],
                         [(s, h) for _, _, s, h in missing])

    def _setup_replay(self, name, rev, pages, modified, added, deleted, expected):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / name
        if not repo.is_dir():
            self.skipTest(f"requires {name} under ARCH4DOCS_HISTORY")

        def restore(version, paths):
            for path in paths:
                self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def locations(report):
            docs = report["architecture"]["documents"]
            return sorted((r["file"], r["line"]) for r in docs.get("maintenance", {}).get("items", [])
                          if r["action"] == "review_test_setup")

        restore(rev + "^", pages + modified + deleted)
        self.commit()
        restore(rev, modified + added)
        for path in deleted:
            (self.root / path).unlink()
        for report in (service.context(self.root), self.check(scope="changed")):
            self.assertEqual(locations(report), expected)
        restore(rev, pages)
        self.assertFalse(locations(service.context(self.root)))

    def test_sqlmodel_test_setup(self):
        self._setup_replay("sqlmodel", "8da92357f55f1295c4e39072263106f5122ee34d",
                           ["docs/contributing.md"], ["tests/conftest.py"], ["compose.yml"], [],
                           [("docs/contributing.md", 5)])

    def test_drf_test_setup(self):
        pages = ["docs/community/contributing.md", "docs/community/project-management.md"]
        self._setup_replay("django-rest-framework", "edba7ad774bf25c39a4e238053f459c718ec2ee3",
                           pages, ["pyproject.toml", "tox.ini"], [],
                           ["requirements.txt", "requirements/requirements-testing.txt"],
                           [(pages[0], 79), (pages[1], 86)])

    def test_chalk_input_precedence_points_to_explicit_flags(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "chalk"
        if not repo.is_dir():
            self.skipTest("requires chalk under ARCH4DOCS_HISTORY")
        rev = "e91293130c7d642c7b91152c3c942743a3b910a7"
        page, suite = "readme.md", "test/force-color.js"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        self.write(page, read(rev + "^", page))
        self.commit()
        self.write(suite, read(rev, suite))
        for report in (service.context(self.root), self.check(scope="changed")):
            work = report["architecture"]["documents"]["maintenance"]
            row, = [r for r in work["items"] if r["action"] == "review_input_precedence"]
            self.assertEqual((row["file"], row["line"], row["related_lines"]), (page, 147, [149]))
            self.assertEqual((row["target"], row["target_line"], row["assertion_lines"]), (suite, 37, [38, 39]))
            self.assertEqual((row["edited_name"], row["flags"]), ("FORCE_COLOR", ["--color"]))

    def test_conf_operation_pair_in_large_test_change(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "conf"
        if not repo.is_dir():
            self.skipTest("requires conf under ARCH4DOCS_HISTORY")
        rev = "473ff89e170d22e2b0e17f62925aa7094c9d1716"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        self.write("readme.md", read(rev + "^", "readme.md"))
        self.write("source/types.ts", read(rev + "^", "source/types.ts"))
        self.commit()
        self.write("source/types.ts", read(rev, "source/types.ts"))
        self.write("test/cache.ts", read(rev, "test/cache.ts"))
        for i in range(5):
            self.write(f"test/other{i}.ts", "// unrelated\n")
        docs = service.context(self.root)["architecture"]["documents"]
        self.assertIn("condition_budget", docs["discovery_limits"])
        row, = [r for r in docs["maintenance"]["items"] if r["action"] == "review_test_operations"]
        self.assertEqual((row["line"], row["target_line"], row["related_line"], row["operations"]),
                         (462, 152, 166, ["reset", "clear"]))

    def test_fastify_removed_terms_wrapped_symbol(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "fastify"
        if not repo.is_dir():
            self.skipTest("requires fastify under ARCH4DOCS_HISTORY")
        rev = "81778e138fe564e8e847162614e443a65f5bffa2"
        page = "docs/Reference/Request.md"

        def read(version):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + page])

        def rows():
            work = service.context(self.root)["architecture"]["documents"].get("maintenance", {})
            return [r for r in work.get("items", []) if r["action"] == "review_removed_terms"]

        self.write(page, read(rev + "^"))
        self.commit()
        lines = read(rev).splitlines(keepends=True)
        lines[173] = b"A routing marker may be added\n"
        self.write(page, b"".join(lines))
        row, = rows()
        self.assertEqual((row["line"], row["base_lines"], row["removed_count"]), (174, [174], 1))
        self.write(page, read(rev))
        self.assertFalse(rows())

    def test_respx_method_signature_distinguishes_old_omissions(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "respx"
        if not repo.is_dir():
            self.skipTest("requires respx under ARCH4DOCS_HISTORY")
        rev = "e97b67756095843691951ce31fde540ce53ffaa6"
        src, page = "respx/models.py", "docs/api.md"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def rows():
            work = service.context(self.root)["architecture"]["documents"].get("maintenance", {})
            return [r for r in work.get("items", []) if r["action"] == "review_method_signature"]

        for path in (src, page):
            self.write(path, read(rev + "^", path))
        self.commit()
        self.write(src, read(rev, src))
        row, = rows()
        self.assertEqual((row["line"], row["target_line"], row["peer_lines"]), (136, 271, [275]))
        self.assertEqual((row["missing_keys"], row["prior_omissions"]), (["cookies"], ["content_type", "http_version"]))
        current = read(rev, page)
        self.write(page, current)
        row, = rows()
        self.assertEqual((row["missing_keys"], row["prior_omissions"]), ([], ["http_version"]))
        self.write(page, current.replace(b"content_type=None*", b"content_type=None, http_version=None*"))
        self.assertFalse(rows())

    def test_framework_method_signature_checks_edited_heading(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "django-rest-framework"
        if not repo.is_dir():
            self.skipTest("requires django-rest-framework under ARCH4DOCS_HISTORY")
        rev = "bb7dcef19bceae1dd43c19d5a9d9dddc75868c83"
        src, page = "rest_framework/schemas/openapi.py", "docs/api-guide/schemas.md"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def rows():
            work = service.context(self.root)["architecture"]["documents"].get("maintenance", {})
            return [r for r in work.get("items", []) if r["action"] == "review_method_signature"]

        for path in (src, page):
            self.write(path, read(rev + "^", path))
        self.commit()
        current = read(rev, page)
        self.write(page, current.replace(b"request=None, public=False)", b"request=None)"))
        row, = rows()
        self.assertEqual((row["line"], row["target_line"], row["absent_parameters"]), (168, 67, ["public"]))
        self.write(page, current)
        self.assertFalse(rows())

    def test_drf_project_requirement_excludes_only_retired_series(self):
        if sys.version_info < (3, 11):
            self.skipTest("requires tomllib")
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "django-rest-framework"
        if not repo.is_dir():
            self.skipTest("requires django-rest-framework under ARCH4DOCS_HISTORY")
        rev = "977d764dcfb29179d8153a9c49f372097c892400"
        pages = ("README.md", "docs/index.md")

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def rows(report):
            docs = report["architecture"]["documents"]
            return [(r["file"], r["line"], r["target_line"], r["excluded_versions"])
                    for r in docs.get("maintenance", {}).get("items", []) if r["action"] == "review_setup_requirement"]

        for path in ("pyproject.toml", *pages):
            restore(rev + "^", path)
        self.commit()
        restore(rev, "pyproject.toml")
        expected = [(p, n, 31, ["4.2", "5.0", "5.1"]) for p, n in zip(pages, (34, 68))]
        for report in (service.context(self.root), self.check(scope="changed")):
            self.assertEqual(rows(report), expected)
        for index, page in enumerate(pages):
            restore(rev, page)
            self.assertEqual(rows(service.context(self.root)), expected[index + 1:])

    def test_respx_setup_requirement_keeps_missing_upper_bound(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "respx"
        if not repo.is_dir():
            self.skipTest("requires respx under ARCH4DOCS_HISTORY")
        rev = "179deb9b6e83061b6741ef74e1586664440fbaa6"
        pages = ("README.md", "docs/index.md")

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def rows():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs.get("maintenance", {}).get("items", [])[:10]
                    if r["action"] == "review_setup_requirement"]

        for path in ("setup.py", *pages):
            self.write(path, read(rev + "^", path))
        self.commit()
        self.write("setup.py", read(rev, "setup.py"))
        self.assertEqual(len(rows()), 4)
        for page in pages:
            self.write(page, read(rev, page))
        self.assertEqual({(r["file"], r["line"], r["required_range"]) for r in rows()},
                         {(pages[0], 81, ">=0.25.0,<0.28.0"), (pages[1], 71, ">=0.25.0,<0.28.0")})
        for page in pages:
            self.write(page, read(rev, page).replace(b"0.25+", b">=0.25.0,<0.28.0"))
        self.assertFalse(rows())

    def test_got_hook_exception_requires_the_hook_page(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "got"
        if not repo.is_dir():
            self.skipTest("requires got under ARCH4DOCS_HISTORY")
        rev = "d6fb3bda78137b03a57d4ab85be144b9f54f9944"
        paths = ("source/core/errors.ts", "test/promise.ts", "documentation/8-errors.md", "documentation/9-hooks.md")

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs["maintenance"]["items"][:10] if r["action"] == "review_hook_exception"]

        for path in paths:
            restore(rev + "^", path)
        self.commit()
        for path in paths[:2]:
            restore(rev, path)
        row, = hits()
        self.assertEqual((row["file"], row["line"], row["target_line"], row["negative_line"]),
                         (paths[3], 401, 269, 1025))
        restore(rev, paths[2])
        self.assertEqual(hits(), [row])
        restore(rev, paths[3])
        self.assertFalse(hits())

    def test_got_call_form_generic_and_validator_on_three_pages(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "got"
        if not repo.is_dir():
            self.skipTest("requires got under ARCH4DOCS_HISTORY")
        rev = "d6fb3bda78137b03a57d4ab85be144b9f54f9944"
        source = "source/as-promise/index.ts"
        pages = {"documentation/1-promise.md": 29, "documentation/typescript.md": 60, "readme.md": 85}

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return {r["file"]: r["line"] for r in docs.get("maintenance", {}).get("items", [])[:10]
                    if r["action"] == "review_call_form" and r["parameter"] == "schema" and r["target_line"] == 320}

        for name in (source, *pages):
            restore(rev + "^", name)
        self.commit()
        restore(rev, source)
        self.assertEqual(hits(), pages)
        restore(rev, "readme.md")
        self.assertEqual(hits(), {k: v for k, v in pages.items() if k != "readme.md"})
        for name in pages:
            restore(rev, name)
        self.assertFalse(hits())

    def _source_copy(self, project, revision, source, manual, expected):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / project
        if not repo.is_dir():
            self.skipTest(f"requires {project} under ARCH4DOCS_HISTORY")

        def restore(rev, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", rev + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [(r["line"], r["base_source_line"], r["copy_kind"])
                    for r in docs.get("maintenance", {}).get("items", []) if r["action"] == "review_source_copy"]

        for path in (source, manual):
            restore(revision + "^", path)
        self.commit()
        restore(revision, source)
        self.assertEqual(hits(), expected)
        restore(revision, manual)
        self.assertFalse(hits())

    def test_got_source_copy_in_hook_example(self):
        self._source_copy("got", "33b3ab44577d9a80be957ae1bb8b1c5b98ae8f31", "source/core/options.ts",
                          "documentation/9-hooks.md", [(192, 330, "example")])

    def test_ky_source_copy_in_option_prose(self):
        self._source_copy("ky", "13c8da559c940c4abd9c741a56ea4603c25a0383", "source/types/options.ts",
                          "readme.md", [(787, 302, "paragraph"), (817, 327, "paragraph")])

    def test_execa_source_copy_in_api_prose(self):
        self._source_copy("execa", "e8bab97df3e054eff65ecf28d161d3952c6b25e3", "types/ipc.d.ts",
                          "docs/api.md", [(145, 57, "paragraph"), (314, 91, "paragraph")])

    def _field_comments(self, project, rev, source, page, expected):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / project
        if not repo.is_dir():
            self.skipTest(f"requires {project} under ARCH4DOCS_HISTORY")

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def found():
            docs = service.context(self.root)["architecture"]["documents"]
            return [(r["line"], r["edited_name"], r["compare_lines"])
                    for r in docs.get("maintenance", {}).get("items", [])[:10]
                    if r.get("match") == "property_prose" and r["file"] == page and r["target"] == source]

        for path in (source, page):
            restore(rev + "^", path)
        self.commit()
        restore(rev, source)
        self.assertEqual(found(), expected)
        restore(rev, page)
        self.assertEqual(found(), [])

    def test_field_comments_conf_internal_store(self):
        self._field_comments("conf", "3e04d617c569b5aa860a25bcdde85f203d7a5811",
                             "source/types.ts", "readme.md", [(188, "migrations", [158])])

    def test_field_comments_conf_initialization(self):
        self._field_comments("conf", "d22f423dbd685ba4fdd360827e75bda8a51039cb",
                             "source/types.ts", "readme.md", [(190, "migrations", [160])])

    def test_field_comments_conf_typed_example(self):
        self._field_comments("conf", "83e267178fb6d19e6447eb3ac3ed0ce5ea1258a0",
                             "source/types.ts", "readme.md", [(108, "schema", [54])])

    def _member_list(self, name, rev, source, page, at, expected, implementation=None):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / name
        if not repo.is_dir():
            self.skipTest(f"requires {name} under ARCH4DOCS_HISTORY")

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def rows():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs.get("maintenance", {}).get("items", [])[:10]
                    if r["action"] in ("review_option_list", "review_member_condition") and r["file"] == page]

        if implementation:
            restore(rev + "^", implementation)
        for path in (source, page):
            restore(rev + "^", path)
        self.commit()
        restore(rev, source)
        if implementation:
            restore(rev, implementation)
        row, = rows()
        self.assertEqual((row["line"], row["missing_keys"]), (at, expected))
        self.assertGreaterEqual(len(row["peer_lines"]), 2)
        if implementation:
            self.assertEqual((row["condition_file"], row["condition_line"], row["member_line"]),
                             (implementation, 328, 330))
            self.assertEqual((row["condition_keys"], row["operator"]), (["asObject", "formatters"], "||"))
            original = (self.root / page).read_text(encoding="utf-8")
            self.write(page, original + "\n### `reportCaller`\n\nCheck `asObject` mode.\n")
            pending, = rows()
            self.assertEqual(pending["unmentioned_keys"], ["formatters"])
        restore(rev, page)
        self.assertEqual(rows(), [])

    def test_member_list_pino_time_functions(self):
        self._member_list("pino", "feef9ac768756c9fa5f512e23a78143affa8fa8c",
                          "pino.d.ts", "docs/api.md", 1414, ["isoTimeNano"])

    def test_member_list_pino_browser(self):
        self._member_list("pino", "ebe4ac2fef804c02f1d6e69bc0494fcdecd7cebf",
                          "pino.d.ts", "docs/browser.md", 10, ["reportCaller"], "browser.js")

    def test_member_list_retry_ignores_removed_example(self):
        self._member_list("p-retry", "6a898279685699ed3934a402c84d7d5e44ccff4e", "index.d.ts", "readme.md",
                          47, ["retries", "factor", "minTimeout", "maxTimeout", "randomize", "maxRetryTime", "unref"])

    def test_field_context_pino_assumption_survives_api_only_edit(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "pino"
        if not repo.is_dir():
            self.skipTest("requires pino under ARCH4DOCS_HISTORY")
        rev = "cefb92aa955911399f95c20f6d6b6b4960141a92"
        source, api, policy = "pino.d.ts", "docs/api.md", "SECURITY.md"

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def matches():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs.get("maintenance", {}).get("items", [])[:10]
                    if r["action"] == "review_field_context"]

        for path in (source, api, policy):
            restore(rev + "^", path)
        self.commit()
        restore(rev, source)
        row, = matches()
        self.assertEqual((row["file"], row["line"], row["definition"]), (policy, 19, api))
        self.assertEqual((row["target_line"], row["related_line"]), (690, 696))
        restore(rev, api)
        self.assertEqual(matches(), [row])
        restore(rev, policy)
        self.assertEqual(matches(), [])

    def test_field_comments_pino_numeric_options(self):
        self._field_comments("pino", "cefb92aa955911399f95c20f6d6b6b4960141a92",
                             "pino.d.ts", "docs/api.md", [(140, "depthLimit", [690, 691]),
                                                       (146, "edgeLimit", [696, 697])])

    def test_framework_link_scope_distinguishes_overview_from_fragment_migration(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "django-rest-framework"
        if not repo.is_dir():
            self.skipTest("requires django-rest-framework under ARCH4DOCS_HISTORY")
        rev, page = "a17a4472e193845bfcab5114b8f8e81a503e4eaa", "docs/topics/browsable-api.md"

        def read(version):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + page])

        def reviews():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs["maintenance"]["items"] if r["action"] == "review_link_scope"]

        self.write(page, read(rev + "^").replace(b"\n", b"\r\n"))
        self.commit()
        corrected = read(rev)
        self.write(page, corrected.replace(b"/components/\n", b"/components/alerts/\n"))
        row, = reviews()
        self.assertEqual((row["line"], row["definition_line"]), (147, 223))
        self.write(page, corrected)
        self.assertEqual(reviews(), [])

    def test_framework_asset_notices_separate_icons_from_bundles(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "django-rest-framework"
        if not repo.is_dir():
            self.skipTest("requires django-rest-framework under ARCH4DOCS_HISTORY")
        rev = "a17a4472e193845bfcab5114b8f8e81a503e4eaa"
        notice, icons = "licenses/bootstrap.md", "licenses/bootstrap-icons.md"
        css = "rest_framework/static/rest_framework/css/bootstrap.min.css"

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def reviews():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs["maintenance"]["items"] if r["action"].startswith("review_asset_")]

        for path in (notice, css):
            restore(rev + "^", path)
        self.commit()
        restore(rev, css)
        for name in ("check-lg", "chevron-right", "pencil", "plus-lg", "search", "wrench", "x-lg"):
            restore(rev, f"rest_framework/templates/rest_framework/icons/{name}.svg")
        bundle, family = reviews()
        self.assertEqual((bundle["file"], bundle["notice_edited"]), (notice, False))
        self.assertEqual((family["asset_count"], family["status"]), (7, "candidate"))
        self.assertNotIn("notice_candidate", family)
        for path in (notice, icons):
            restore(rev, path)
        bundle, family = reviews()
        self.assertTrue(bundle["notice_edited"])
        self.assertEqual(family["notice_candidate"], icons)

    def test_framework_template_table_variant(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "django-rest-framework"
        if not repo.is_dir():
            self.skipTest("requires django-rest-framework under ARCH4DOCS_HISTORY")
        rev = "657e4afe1083eff831f62c9f6454cfaeccc9255d"
        page, source = "docs/topics/html-and-forms.md", "rest_framework/renderers.py"

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        for path in (page, source):
            restore(rev + "^", path)
        self.commit()
        restore(rev, source)
        docs = service.context(self.root)["architecture"]["documents"]
        row = docs["maintenance"]["items"][0]
        self.assertEqual((row["action"], row["header_line"], row["reference_line"], row["target_line"]),
                         ("review_table_variant", 210, 218, 335))
        restore(rev, page)
        docs = service.context(self.root)["architecture"]["documents"]
        self.assertFalse(any(r["action"] == "review_table_variant"
                             for r in docs.get("maintenance", {}).get("items", [])))

    def test_framework_runtime_lists_precede_incidental_symbol_matches(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "django-rest-framework"
        if not repo.is_dir():
            self.skipTest("requires django-rest-framework under ARCH4DOCS_HISTORY")
        rev = "b9687ce8f09b4ff599d49480d6ad5c120a6ffd50"
        pages = ["README.md", "docs/index.md"]
        code = ["pyproject.toml", "rest_framework/fields.py", "rest_framework/renderers.py"]

        def restore(version, paths):
            for path in paths:
                self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        restore(rev + "^", pages + code + ["docs/api-guide/fields.md"])
        self.commit()
        restore(rev, code)
        docs = service.context(self.root)["architecture"]["documents"]
        rows = docs["maintenance"]["items"][:2]
        self.assertCountEqual([(r["file"], r["line"], r.get("edited_name")) for r in rows],
                              [(pages[0], 33, "Python 3.10+"), (pages[1], 69, "Python 3.10")])
        restore(rev, pages)
        self.assertCountEqual([f["detail"]["runtime"][0] for f in self.graph()[0].facts
                               if f["file"] in pages and "runtime" in f["detail"]], ["3.11", "3.11"])
        docs = service.context(self.root)["architecture"]["documents"]
        self.assertFalse(any(r.get("match") == "runtime" for r in docs.get("maintenance", {}).get("items", [])))

    def test_pdm_input_condition_tracks_usage_and_override(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "pdm"
        if not repo.is_dir():
            self.skipTest("requires pdm under ARCH4DOCS_HISTORY")
        rev = "da5977b94c3145816d60b9fa674af3bf38ec7140"
        pages = ["docs/usage/project.md", "docs/usage/venv.md", "docs/usage/workspace.md"]
        sources = ["src/pdm/project/core.py", "tests/test_project.py"]

        def restore(version, paths):
            for path in paths:
                self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs.get("maintenance", {}).get("items", []) if r["action"] == "review_input_condition"]

        restore(rev + "^", pages + sources)
        self.commit()
        restore(rev, sources)
        first, second = sorted(hits(), key=lambda r: r["file"])
        self.assertEqual((first["file"], first["line"], first["evidence_line"]), (pages[0], 24, 303))
        self.assertEqual((second["file"], second["line"], second["related_lines"]), (pages[1], 58, [10]))
        self.assertEqual((second["test_file"], second["test_line"]), (sources[1], 425))
        restore(rev, pages)
        self.assertFalse(hits())

    def test_fastify_guard_range_tracks_status_exceptions(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "fastify"
        if not repo.is_dir():
            self.skipTest("requires fastify under ARCH4DOCS_HISTORY")
        rev = "378a3a8af98e4e21cc8e7e33de3c7bffcef17e3e"
        page, source = "docs/Reference/Validation-and-Serialization.md", "lib/schemas.js"

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs.get("maintenance", {}).get("items", []) if r["action"] == "review_guard_range"]

        for path in (source, page):
            restore(rev + "^", path)
        self.commit()
        restore(rev, source)
        row, = hits()
        self.assertEqual((row["file"], row["line"], row["target_line"]), (page, 844, 280))
        self.assertEqual((row["interval"], row["excluded"], row["prerequisite"]), ("2xx", [204, 205], "failClosed"))
        self.assertNotIn("500", str(row))
        restore(rev, page)
        self.assertFalse(hits())

    def _error_catalog(self, project, rev, page, sources, expected):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / project
        if not repo.is_dir():
            self.skipTest(f"requires {project} under ARCH4DOCS_HISTORY")

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [(r["file"], r["catalog_match"], r["line"], r.get("catalog_index_line"), r["target_line"])
                    for r in docs.get("maintenance", {}).get("items", [])[:10]
                    if r["action"] == "review_error_catalog"]

        for path in (*sources, page):
            restore(rev + "^", path)
        self.commit()
        for path in sources:
            restore(rev, path)
        self.assertEqual(hits(), [(page, *expected)] if expected else [])
        restore(rev, page)
        self.assertFalse(hits())

    def test_fastify_error_catalog_new_row_and_index(self):
        self._error_catalog("fastify", "823281459d16e34e69bea3c72d013348b0a3c979", "docs/Reference/Errors.md",
                            ("lib/errors.js", "lib/schemas.js"), ("table", 440, 72, 20))

    def test_fastify_error_catalog_existing_row_and_index(self):
        self._error_catalog("fastify", "378a3a8af98e4e21cc8e7e33de3c7bffcef17e3e", "docs/Reference/Errors.md",
                            ("lib/schemas.js",), ("existing", 436, 67, 281))

    def test_got_error_catalog_new_class(self):
        self._error_catalog("got", "d6fb3bda78137b03a57d4ab85be144b9f54f9944", "documentation/8-errors.md",
                            ("source/core/errors.ts", "source/as-promise/index.ts"), ("section", 3, None, 52))

    def test_ky_error_catalog_ignores_relocated_throws(self):
        self._error_catalog("ky", "e75f7fc0e82e5c0687ae32f537bbe54fcb8c3a44", "readme.md", ("source/core/Ky.ts",), None)

    def test_poetry_default_change_marks_fallback_evidence_only(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "poetry"
        if not repo.is_dir():
            self.skipTest("requires poetry under ARCH4DOCS_HISTORY")
        rev = "45a58f0f01d697f271d2271a37783e5862ca6460"
        src, page = "src/poetry/installation/installer.py", "docs/configuration.md"

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs.get("maintenance", {}).get("items", [])[:10]
                    if r["action"] == "review_default"]

        for path in (src, page):
            restore(rev + "^", path)
        self.commit()
        restore(rev, src)
        row, = hits()
        self.assertEqual((row["file"], row["line"], row["target"], row["target_line"]), (page, 356, src, 219))
        self.assertFalse(any(f["kind"] == "doc.candidate" and f["detail"]["subject"] == "Default (definition)"
                             for f in self.graph()[0].facts))
        self.assertEqual((row["default_source"], row["edited_name"]), ("fallback", "installer.re-resolve"))
        restore(rev, page)
        self.assertFalse(hits())

    def test_fastify_default_change_uses_test_title_without_reading_private_sources(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "fastify"
        if not repo.is_dir():
            self.skipTest("requires fastify under ARCH4DOCS_HISTORY")
        rev = "b7b06cf4ff8d1c0d150078640053c7329edfb521"
        suite, page = "test/router-compile.test.js", "docs/Reference/Server.md"

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs.get("maintenance", {}).get("items", [])[:10]
                    if r["action"] == "review_default"]

        for path in (suite, page, "docs/Reference/TypeScript.md"):
            restore(rev + "^", path)
        self.commit()
        restore(rev, suite)
        self.assertFalse(any(f["kind"] == "doc.candidate" and f["detail"]["subject"] == "Default (definition)"
                             for f in self.graph()[0].facts))
        row, = hits()
        self.assertEqual((row["file"], row["line"], row["target"], row["target_line"]), (page, 927, suite, 57))
        self.assertEqual((row["previous_default"], row["new_default"]), ("false", "true"))
        restore(rev, page)
        self.assertFalse(hits())

    def test_got_grouped_condition_reaches_retry_default(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "got"
        if not repo.is_dir():
            self.skipTest("requires got under ARCH4DOCS_HISTORY")
        rev = "4167819633e1f340d1279e35a9996676dcbbc35f"
        src, page = "source/core/options.ts", "documentation/7-retry.md"

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs.get("maintenance", {}).get("items", [])[:10]
                    if r["action"] == "review_grouped_condition"]

        for path in (src, page):
            restore(rev + "^", path)
        self.commit()
        restore(rev, src)
        row, = hits()
        self.assertEqual((row["file"], row["line"], row["target"], row["target_line"]), (page, 59, src, 652))
        self.assertEqual((row["required_key"], row["alternative_keys"], row["field_lines"]),
                         ("methods", ["statusCodes", "errorCodes"], [22, 31, 43]))
        restore(rev, page)
        self.assertFalse(hits())

    def test_typer_tutorial_page_from_nav_and_changed_example(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "typer"
        if not repo.is_dir():
            self.skipTest("requires typer under ARCH4DOCS_HISTORY")
        rev = "3b240b5ab8e493e2b2b1af222ac37a4b09d10fb0"
        page = "docs/tutorial/parameter-types/{}.md"
        example = "docs_src/parameter_types/{}/tutorial001.py"

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hints():
            docs = service.context(self.root)["architecture"]["documents"]
            self.assertIn("site_navigation_unverified", docs["discovery_limits"])
            return [(r["file"], r["line"], r["candidate_page"], r["target"])
                    for r in docs.get("maintenance", {}).get("items", [])[:10]
                    if r["action"] == "review_tutorial_page"]

        restore(rev + "^", "mkdocs.yml")
        for name in ("number", "bool"):
            for template in (page, example):
                restore(rev + "^", template.format(name))
        self.commit()
        restore(rev, "mkdocs.yml")
        restore(rev, example.format("string"))
        self.assertEqual(hints(), [("mkdocs.yml", 119, page.format("string"), example.format("string"))])
        restore(rev, page.format("string"))
        self.assertFalse(hints())

    def test_typer_call_form_reaches_unembedded_option_example(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "typer"
        if not repo.is_dir():
            self.skipTest("requires typer under ARCH4DOCS_HISTORY")
        rev = "9038e26370daf38cb29ac4ec4ccc6acc469390af"
        src, page = "typer/params.py", "docs/tutorial/options/name.md"

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [(r["file"], r["line"], r["target_line"]) for r in docs.get("maintenance", {}).get("items", [])[:10]
                    if r["action"] == "review_call_form" and r["previous_parameter"] == "help"]

        for path in (src, page):
            restore(rev + "^", path)
        self.commit()
        restore(rev, src)
        self.assertEqual(hits(), [(page, 180, 109)])
        restore(rev, page)
        self.assertFalse(hits())

    def test_got_condition_pairs_bind_changed_test_locations_to_options(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "got"
        if not repo.is_dir():
            self.skipTest("requires got under ARCH4DOCS_HISTORY")
        for rev, src, suite, name, expected in (
                ("99a3e12647ea49bdfea5d066143258096c12166b", "core/options", "unix-socket",
                 "allowAbsoluteUrls", (216, 1128, 386, 356)),
                ("d6fb3bda78137b03a57d4ab85be144b9f54f9944", "as-promise/index", "promise",
                 "parseJson", (459, 297, 805, 824))):
            source, tests = f"source/{src}.ts", f"test/{suite}.ts"
            for path in ("documentation/2-options.md", source, tests):
                self.write(path, subprocess.check_output(["git", "-C", repo, "show", f"{rev}^:{path}"]))
            self.commit()
            for path in (source, tests):
                self.write(path, subprocess.check_output(["git", "-C", repo, "show", f"{rev}:{path}"]))
            rows = service.context(self.root)["architecture"]["documents"]["maintenance"]["items"]
            [row] = [r for r in rows if r["action"] == "review_test_conditions"]
            self.assertEqual((row["target"], row["test_file"], row["edited_name"]), (source, tests, name))
            self.assertEqual((row["line"], row["target_line"], row["positive_line"], row["negative_line"]), expected)

    def test_got_deprecated_member_locates_migration_pages_and_readme(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "got"
        if not repo.is_dir():
            self.skipTest("requires got under ARCH4DOCS_HISTORY")
        rev = "99a3e12647ea49bdfea5d066143258096c12166b"
        src, manual = "source/core/options.ts", "documentation/2-options.md"
        guides = {"documentation/migration-guides/axios.md": 27, "documentation/migration-guides/request.md": 49,
                  "documentation/tips.md": 211, "readme.md": 132}

        def restore(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def incoming():
            rows = service.context(self.root)["architecture"]["documents"]["maintenance"]["items"]
            return {r["file"]: r["line"] for r in rows[:10] if r.get("signal") == "incoming"
                    and r["definition"] == manual and r["definition_line"] == 1092 and r["target"] == src}

        pagination = "documentation/4-pagination.md"

        def conditions():
            rows = service.context(self.root)["architecture"]["documents"]["maintenance"]["items"]
            return [r["line"] for r in rows[:10] if r["file"] == pagination and r.get("match") == "property_prose"]

        for path in (src, manual, pagination, *guides):
            restore(rev + "^", path)
        self.commit()
        restore(rev, src)
        self.assertEqual(incoming(), guides)
        self.assertEqual(conditions(), [162])
        restore(rev, manual)
        restore(rev, "documentation/tips.md")
        del guides["documentation/tips.md"]
        self.assertEqual(incoming(), guides)
        for path in guides:
            restore(rev, path)
        restore(rev, pagination)
        self.assertFalse(incoming())
        self.assertFalse(conditions())

    def test_typer_release_notes_keep_the_pending_heading(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "typer"
        if not repo.is_dir():
            self.skipTest("requires typer under ARCH4DOCS_HISTORY")
        src, page = "typer/__init__.py", "docs/release-notes.md"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def notes():
            return service.context(self.root)["architecture"]["documents"].get("release_notes", [])

        for rev in ("6619856e659eca3b44d241e2e14ac86c6c0dc1db", "df43d462110b7ae60c85fa1f9012e3ff14b498a2"):
            body = read(rev + "^", page)
            self.write(page, body)
            self.write(src, read(rev + "^", src))
            self.commit()
            self.write(src, read(rev, src))
            updated = read(rev, page)
            heading = updated.splitlines()[4]
            [note] = notes()
            self.assertEqual((note["line"], note["end"]), (3, 8))
            self.assertEqual(note["rollover"]["version"], heading.split()[1].decode())
            self.assertFalse(note["rollover"]["restore"])
            self.write(page, body.replace(body.splitlines()[2], heading, 1))
            self.assertTrue(notes()[0]["rollover"]["restore"])
            self.write(page, updated)
            self.assertEqual(notes(), [])

    def test_typer_include_highlights_and_numbered_siblings(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "typer"
        if not repo.is_dir():
            self.skipTest("requires typer under ARCH4DOCS_HISTORY")

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def hits():
            rows = service.context(self.root)["architecture"]["documents"]["maintenance"]["items"]
            return [r for r in rows if r.get("target") == src]

        for rev, topic, index in (("897c470114d1e2d599994d732d66267489b3db30", "parameter-types/number", 6),
                                  ("9038e26370daf38cb29ac4ec4ccc6acc469390af", "arguments/help", 1)):
            page = "docs/tutorial/" + topic + ".md"
            folder = "docs_src/" + topic.replace("-", "_")
            src = f"{folder}/tutorial{index:03}.py"
            body = read(rev + "^", page)
            self.write(page, body)
            for path in subprocess.check_output(
                    ["git", "-C", repo, "ls-tree", "-r", "--name-only", rev + "^", folder]).decode().splitlines():
                if path.endswith(".py"):
                    self.write(path, read(rev + "^", path))
            self.commit()
            self.write(src, read(rev, src))
            if index == 6:
                self.assertEqual(hits()[0]["action"], "review_example_series")
                self.write(page, body + b"\n{* " + src.encode() + b" hl[8] *}\n")
            self.assertEqual(hits()[0]["parameter_lines"], [9 if index == 6 else 10])
            self.write(page, read(rev, page))
            self.assertNotIn("parameter_lines", hits()[0])
            self.assertEqual(hits()[0]["highlight"], "9" if index == 6 else "10")

    def test_poetry_git_revision_follows_both_dependency_forms(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "poetry"
        if not repo.is_dir():
            self.skipTest("requires poetry under ARCH4DOCS_HISTORY")
        rev = "0b48e9ba0fab28ef34a91f555b81d3b7d6674de0"
        src = "src/poetry/vcs/git/backend.py"
        page = "docs/dependency-specification.md"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [(r["line"], r["target_line"]) for r in docs.get("maintenance", {}).get("items", ())
                    if r["action"] == "review_git_revision"]

        before = read(rev + "^", page).splitlines(True)
        after = read(rev, page).splitlines(True)
        self.write(page, b"".join(before))
        self.write(src, read(rev + "^", src))
        self.commit()
        self.write(src, read(rev, src))
        self.assertEqual(hits(), [(296, 147), (310, 147)])
        self.write(page, b"".join(before[:310] + after[310:]))
        self.assertEqual(hits(), [(296, 147), (310, 147)])
        self.write(page, b"".join(after[:296] + before[296:310] + after[310:]))
        self.assertEqual(hits(), [(310, 147)])
        self.write(page, b"".join(after))
        self.assertFalse(hits())

    def test_poetry_command_option_follows_filtered_sync_options(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "poetry"
        if not repo.is_dir():
            self.skipTest("requires poetry under ARCH4DOCS_HISTORY")
        rev = "142d70d104cbec65db28619e5468496158f3584b"
        base = "src/poetry/console/commands/install.py"
        child = "src/poetry/console/commands/sync.py"
        page = "docs/cli.md"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [r for r in docs.get("maintenance", {}).get("items", []) if r["action"] == "review_command_option"]

        for path in (base, child, page):
            self.write(path, read(rev + "^", path))
        self.commit()
        self.write(base, read(rev, base))
        install, sync = hits()
        self.assertEqual((install["line"], sync["line"], sync["inheritance_line"]), (483, 1243, 17))
        self.assertEqual(sync["check_conflicts"], ["--no-plugins", "--dry-run"])
        self.assertEqual((sync["guard_lines"], sync["return_line"]), ([127, 134], 142))
        full = read(rev, page)
        full = full.replace(b"\r\n", b"\n")
        marker = b"## sync\n"
        self.assertIn(marker, full)
        previous = read(rev + "^", page).replace(b"\r\n", b"\n")
        self.write(page, full.split(marker)[0] + marker + previous.split(marker)[1])
        remaining, = hits()
        self.assertEqual(remaining["command"], "sync")
        self.write(page, full)
        self.assertFalse(hits())

    def test_pipx_release_fragments_locate_both_commands_and_contributor_guide(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "pipx"
        if not repo.is_dir() or sys.version_info < (3, 11):
            self.skipTest("requires pipx and standard TOML support")
        rev = "8107f7531cb01a41ed78090df7d0ef7d4320084d"
        tests = {"tests/test_install.py": 1332, "tests/test_upgrade.py": 50}
        fragment = "changelog.d/2153.bugfix.md"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        self.write("README.md", "# API\n")
        for path in ("pyproject.toml", "docs/contributing.rst", "src/pipx/venv.py", *tests):
            self.write(path, read(rev + "^", path))
        self.commit()
        for path in ("src/pipx/venv.py", *tests):
            self.write(path, read(rev, path))
        info = service.context(self.root)["architecture"]["documents"]["release_fragments"]
        self.assertEqual(info["directory"], "changelog.d")
        self.assertEqual(info["guide"], {"file": "docs/contributing.rst", "line": 23})
        self.assertIn("bugfix", info["types"])
        self.assertEqual({t["file"]: t["line"] for t in info["tests"]}, tests)
        self.assertNotIn("changed_paths", info)
        self.write(fragment, read(rev, fragment))
        updated = service.context(self.root)["architecture"]["documents"]["release_fragments"]
        self.assertEqual(updated, {**info, "changed_paths": [fragment]})

    def test_hatch_release_notes_follow_imported_test_command(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "hatch"
        if not repo.is_dir():
            self.skipTest("requires hatch under ARCH4DOCS_HISTORY")
        rev = "6744e6038c9f026cde718666f12501545c13556d"
        module = "src/hatch/cli/test/__init__.py"
        page = "docs/history/hatch.md"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        for path in (module, "src/hatch/cli/__init__.py", page, "docs/history/hatchling.md"):
            self.write(path, read(rev + "^", path))
        self.commit()
        self.write(module, read(rev, module))
        docs = service.context(self.root)["architecture"]["documents"]
        self.assertEqual(docs["release_notes"], [{"file": page, "line": 9, "end": 14}])
        self.write(page, read(rev, page))
        note, = service.context(self.root)["architecture"]["documents"]["release_notes"]
        self.assertEqual((note["file"], note["line"], note["end"]), (page, 9, 16))
        self.assertEqual(note["revision_line"], 15)

    def test_settings_policy_scope_joins_unknown_inputs_with_prefix_exceptions(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "pydantic-settings"
        if not repo.is_dir():
            self.skipTest("requires pydantic-settings under ARCH4DOCS_HISTORY")
        rev = "b72048ec1e4c10e74ab55d551febd3696d95ebe8"
        source = "pydantic_settings/sources/providers/dotenv.py"
        manual = "docs/index.md"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            self.assertIn("private_source", docs["discovery_limits"])
            return [(r["line"], r["option_line"], r["warning_line"], r["scope_parameter"])
                    for r in docs.get("maintenance", {}).get("items", []) if r["action"] == "review_policy_scope"]

        for path in (source, manual):
            self.write(path, read(rev + "^", path))
        self.commit()
        self.write(source, read(rev, source))
        self.assertEqual(hits(), [(1019, 1023, 1037, "env_prefix")])
        lines = read(rev + "^", manual).splitlines(keepends=True)
        lines.insert(1022, b"Empty values also follow `extra=forbid`.\n\n")
        self.write(manual, b"".join(lines))
        self.assertEqual(hits(), [(1019, 1025, 1039, "env_prefix")])
        self.write(manual, read(rev, manual))
        self.assertFalse(hits())

    def test_retry_property_prose_finds_changed_and_inserted_conditions(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "p-retry"
        if not repo.is_dir():
            self.skipTest("requires p-retry under ARCH4DOCS_HISTORY")
        rev = "ece57b2920f5185d60e755fa516133411af1c938"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def hits():
            work = service.context(self.root)["architecture"]["documents"]["maintenance"]
            return [(row["line"], row["target_line"]) for row in work["items"]
                    if row.get("match") == "property_prose" and row["target"] == "index.d.ts"]

        for path in ("index.d.ts", "readme.md"):
            self.write(path, read(rev + "^", path))
        self.commit()
        self.write("index.d.ts", read(rev, "index.d.ts"))
        self.assertEqual(hits(), [(115, 89), (165, 141), (181, 157), (193, 169), (202, 180), (228, 209)])
        self.write("readme.md", read(rev, "readme.md"))
        self.assertFalse(hits())

    def test_pydantic_count_scope_follows_a_public_manual_reference(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "pydantic-settings"
        if not repo.is_dir():
            self.skipTest("requires pydantic-settings under ARCH4DOCS_HISTORY")
        rev = "fead37e6dadb22b3e48d6f8c7de6f1b079e41211"
        source = "pydantic_settings/sources/providers/nested_secrets.py"
        manual = "docs/index.md"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            self.assertIn("private_source", docs["discovery_limits"])
            return [(v["line"], v["limit_line"], v["target_line"]) for v in docs["maintenance"]["items"]
                    if v.get("match") == "count_scope" and v["file"] == manual and v["target"] == source]

        self.write(source, read(rev + "^", source))
        original = read(rev + "^", manual)
        self.write(manual, original)
        self.commit()
        self.write(source, read(rev, source))
        self.assertEqual(hits(), [(2690, 2691, 20)])
        self.write(manual, b"Additional notes.\n\n" + original)
        self.assertEqual(hits(), [(2692, 2693, 20)])
        self.write(manual, read(rev, manual))
        self.assertFalse(hits())

    def test_httpcore_pool_option_reaches_async_examples_and_api_index(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "httpcore"
        if not repo.is_dir():
            self.skipTest("requires httpcore under ARCH4DOCS_HISTORY")
        rev = "13e281d1ae91bb9a1e41158702100e0daae545fe"
        pages = ["docs/async.md", "docs/table-of-contents.md", "docs/proxies.md"]
        code = ["httpcore/__init__.py", "httpcore/_models.py"]
        for mode in ("_sync", "_async"):
            code.extend(f"httpcore/{mode}/{mod}.py" for mod in
                        ("__init__", "connection_pool", "http_proxy", "socks_proxy"))

        def copy(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [(v["file"], v["line"]) for v in docs.get("maintenance", {}).get("items", [])
                    if v.get("match") == "public_option" and v["option_type"] == "httpcore.Proxy"]

        for path in code + pages:
            copy(rev + "^", path)
        self.commit()
        for path in code:
            copy(rev, path)
        remaining = [(pages[0], n) for n in (41, 225)] + [(pages[1], n) for n in (13, 20)]
        self.assertCountEqual(hits(), remaining + [(pages[2], n) for n in (10, 34, 48, 61, 73, 94, 103, 114)])
        copy(rev, pages[2])
        self.assertCountEqual(hits(), remaining)
        copy(rev, pages[0])
        copy(rev, pages[1])
        self.assertFalse(hits())

    def test_httpcore_forwarding_reaches_incompatible_constructor_example(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "httpcore"
        if not repo.is_dir():
            self.skipTest("requires httpcore under ARCH4DOCS_HISTORY")
        rev = "80d21eefe5bcd7f5e8ee333e7ec043dec5e168bd"
        source = "httpcore/_models.py"
        manual = "docs/extensions.md"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [(v["file"], v["line"], v["target_line"], v["signature_line"], v["positional_limit"],
                     v["positional_count"]) for v in docs.get("maintenance", {}).get("items", [])
                    if v.get("match") == "constructor_arity" and v["target"] == source]

        for path in (source, "httpcore/__init__.py", manual, "docs/requests-responses-urls.md"):
            self.write(path, read(rev + "^", path))
        self.commit()
        self.write(source, read(rev, source))
        self.assertEqual(hits(), [(manual, 218, 361, 255, 1, 4)])
        self.write(manual, b"# Introduction\n\n" + read(rev + "^", manual))
        self.assertEqual(hits(), [(manual, 220, 361, 255, 1, 4)])
        self.write(manual, read(rev, manual))
        self.assertFalse(hits())

    def test_book_install_pin_reaches_other_chapters(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "book"
        if not repo.is_dir():
            self.skipTest("requires book under ARCH4DOCS_HISTORY")
        rev = "a46eff49855fab6b8af6284925dbf1710fa0d7cb"
        source = "src/ch01-01-installation.md"
        tutorial = "src/ch02-00-guessing-game-tutorial.md"
        usage = "src/ch07-04-bringing-paths-into-scope-with-the-use-keyword.md"
        output = "src/ch14-03-cargo-workspaces.md"

        def copy(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [(r["file"], r["line"], r["match"]) for r in docs["maintenance"]["items"]
                    if r.get("match", "").startswith("package_") and r["target"] == source and r["target_line"] == 164]

        for p in (source, tutorial, usage, output):
            copy(rev + "^", p)
        self.commit()
        copy(rev, source)
        api = [(tutorial, 532, "package_api"), (usage, 197, "package_api")]
        build = (output, 242, "package_version")
        self.assertCountEqual(hits(), [(tutorial, 389, "package_version"), (tutorial, 494, "package_version"),
                                       build, *[(tutorial, n, "package_context") for n in (362, 470, 480)], *api])
        copy(rev, tutorial)
        self.assertCountEqual(hits(), [build, *api])
        copy(rev, usage)
        copy(rev, output)
        self.assertCountEqual(hits(), api)

    def test_book_heading_term_reaches_index_and_both_chapters(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "book"
        if not repo.is_dir():
            self.skipTest("requires book under ARCH4DOCS_HISTORY")
        rev = "f78ab89d7545ac17780e6a367055cc089f4cd2ec"
        source = "src/ch06-03-if-let.md"
        peers = {"src/SUMMARY.md": 34, "src/ch17-02-concurrency-with-async.md": 258,
                 "src/ch19-02-refutability.md": 53}

        def copy(version, path):
            self.write(path, subprocess.check_output(["git", "-C", repo, "show", version + ":" + path]))

        def hits():
            docs = service.context(self.root)["architecture"]["documents"]
            return [(r["file"], r["line"]) for r in docs.get("maintenance", {}).get("items", [])
                    if r.get("match") == "previous_text" and r["target"] == source]

        for path in [source, *peers]:
            copy(rev + "^", path)
        self.commit()
        copy(rev, source)
        self.assertCountEqual(hits(), peers.items())
        for path in peers:
            copy(rev, path)
        self.assertEqual(hits(), [])

    def test_ora_behavior_limits_without_matching_manual_text(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "ora"
        if not repo.is_dir():
            self.skipTest("requires ora under ARCH4DOCS_HISTORY")
        rev = "9dc32dcc82d7cbb60380f3428f07d67eb62e2129"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        for path in ("readme.md", "index.js"):
            self.write(path, read(rev + "^", path))
        self.commit()
        self.write("index.js", read(rev, "index.js"))
        for docs in (service.context(self.root)["architecture"]["documents"],
                     self.check(scope="changed")["architecture"]["documents"]):
            rows = [(r["file"], r["line"], r["evidence_line"]) for r in docs["maintenance"]["items"]
                    if r["action"] == "review_behavior_limit"]
            self.assertEqual(rows, [("index.js", 354, 357), ("index.js", 631, 633),
                                    ("index.js", 663, 665)])
        self.commit()
        self.assertNotIn("review_behavior_limit", str(service.context(self.root)["architecture"]["documents"]))

    def test_ora_callback_qualification_follows_changed_interface(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "ora"
        if not repo.is_dir():
            self.skipTest("requires ora under ARCH4DOCS_HISTORY")
        rev = "bc3a28363a9873304ffb56420cb55fe83a7f41e8"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        for path in ("readme.md", "index.d.ts"):
            self.write(path, read(rev + "^", path))
        self.commit()
        self.write("index.d.ts", read(rev, "index.d.ts"))
        for docs in (service.context(self.root)["architecture"]["documents"],
                     self.check(scope="changed")["architecture"]["documents"]):
            row, = [r for r in docs["maintenance"]["items"] if r["action"] == "review_callback_type"]
            self.assertEqual((row["file"], row["line"], row["target_line"], row["interface_line"]),
                             ("readme.md", 270, 376, 202))
        self.write("readme.md", read(rev, "readme.md"))
        self.assertNotIn("review_callback_type", str(service.context(self.root)["architecture"]["documents"]))

    def test_ora_type_and_values_must_agree_after_partial_edit(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "ora"
        if not repo.is_dir():
            self.skipTest("requires ora under ARCH4DOCS_HISTORY")
        rev = "bc3a28363a9873304ffb56420cb55fe83a7f41e8"

        def read(version, path):
            return subprocess.check_output(["git", "-C", repo, "show", version + ":" + path])

        page = "readme.md"
        old = read(rev + "^", page).splitlines(keepends=True)
        new = read(rev, page).splitlines(keepends=True)
        self.write(page, b"".join(old))
        self.write("index.d.ts", read(rev + "^", "index.d.ts"))
        self.commit()
        self.write("index.d.ts", read(rev, "index.d.ts"))
        old[78] = new[78]
        self.write(page, b"".join(old))
        for docs in (service.context(self.root)["architecture"]["documents"],
                     self.check(scope="changed")["architecture"]["documents"]):
            first = docs["maintenance"]["items"][0]
            self.assertEqual((first["action"], first["line"], first["target_line"]),
                             ("review_option_range", 79, 81))
        old[80] = new[80]
        self.write(page, b"".join(old))
        self.assertNotIn("review_option_range", str(service.context(self.root)["architecture"]["documents"]))

    def test_globby_changed_function_options_cover_separate_calls(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "globby"
        if not repo.is_dir():
            self.skipTest("requires globby under ARCH4DOCS_HISTORY")
        rev = "b8078522e0d5895b9cb7be74253161d9d5bc1cb3"

        def read(version, name):
            return subprocess.check_output(["git", "-C", str(repo), "show", version + ":" + name])

        def hits(docs):
            return [(r["line"], r["target_line"], r["missing_keys"]) for r in
                    docs.get("maintenance", {}).get("items", []) if r["action"] == "review_function_options"]

        manual = read(rev + "^", "readme.md")
        self.write("readme.md", manual)
        self.write("index.d.ts", read(rev + "^", "index.d.ts"))
        self.commit()
        self.write("index.d.ts", read(rev, "index.d.ts"))
        expected = [(195, 411, ["gitignore", "globalGitignore", "ignoreFiles"]),
                    (215, 458, ["gitignore"]), (315, 513, ["gitignore"])]
        for docs in (service.context(self.root)["architecture"]["documents"],
                     self.check(scope="changed")["architecture"]["documents"]):
            self.assertEqual(hits(docs), expected)
        lines = manual.splitlines(keepends=True)
        lines[198] = b"Tasks exclude `gitignore`, `globalGitignore` and `ignoreFiles`. " + lines[198]
        self.write("readme.md", b"".join(lines))
        self.assertEqual(hits(service.context(self.root)["architecture"]["documents"]), expected[1:])
        self.write("readme.md", read(rev, "readme.md"))
        self.assertFalse(hits(service.context(self.root)["architecture"]["documents"]))

    def test_globby_new_option_checks_existing_adapter_requirement(self):
        repo = Path(os.environ["ARCH4DOCS_HISTORY"]) / "globby"
        if not repo.is_dir():
            self.skipTest("requires globby under ARCH4DOCS_HISTORY")
        rev = "51555b26d780002f2fe7b2aaddc45f36d8ad339d"

        def read(version, name):
            return subprocess.check_output(["git", "-C", str(repo), "show", version + ":" + name])

        for name in ("index.d.ts", "readme.md"):
            self.write(name, read(rev + "^", name))
        self.commit()
        self.write("index.d.ts", read(rev, "index.d.ts"))
        for docs in (service.context(self.root)["architecture"]["documents"],
                     self.check(scope="changed")["architecture"]["documents"]):
            rows = [r for r in docs["maintenance"]["items"] if r.get("match") == "option_requirement"]
            self.assertEqual([(r["line"], r["edited_name"], r["target_line"]) for r in rows],
                             [(137, "globalGitignore", 106)])
        lines = read(rev + "^", "readme.md").splitlines(keepends=True)
        lines[136] = lines[136].rstrip() + b" With `globalGitignore` also provide `fs.stat`.\n"
        self.write("readme.md", b"".join(lines))
        self.assertIn("option_requirement", str(service.context(self.root)["architecture"]["documents"]["maintenance"]))
        self.write("readme.md", read(rev, "readme.md"))
        self.assertNotIn("option_requirement", str(service.context(self.root)["architecture"]["documents"]["maintenance"]))

    def test_markdown_task_keeps_strong_test_match_beside_current_manuals(self):
        if not (Path(os.environ["ARCH4DOCS_HISTORY"]) / "markdown").is_dir():
            self.skipTest("requires Python-Markdown under ARCH4DOCS_HISTORY/markdown")
        rev = "527b81ee8add2782e97db5c27e35ba46c1779b71"
        git = self.restore_site("markdown", rev)
        for path in ("tests/basic/markdown-syntax.txt", "tests/extensions/extra/markdown-syntax.txt",
                     "tests/extensions/toc.txt", "markdown/inlinepatterns.py"):
            self.write(path, git("show", rev + "^:" + path))
        self.commit()
        self.write("markdown/inlinepatterns.py", git("show", rev + ":markdown/inlinepatterns.py"))
        query = git("log", "-1", "--format=%s", rev).decode().strip()
        docs = service.context(self.root, query=query)["architecture"]["documents"]
        self.assertEqual(docs["manual_entry"], "docs/index.md")
        self.assertEqual(docs["test_hits"], [{"file": "tests/basic/markdown-syntax.txt", "line": 833}])
        self.assertEqual(len(docs["occurrences"]), 12)
        self.assertTrue(all(r["file"].startswith("docs/") for r in docs["occurrences"]))
        self.assertFalse(any(r["file"] == "docs/index.md" for r in docs["occurrences"]))
        selected = service.context(self.root, ["tests/basic/markdown-syntax.txt"], query=query)
        first = selected["architecture"]["documents"]["occurrences"][0]
        self.assertEqual((first["file"], first["match_line"]), ("tests/basic/markdown-syntax.txt", 833))

        self.write("docs/index.md", git("show", rev + ":docs/index.md"))
        updated = service.context(self.root, query=query)["architecture"]["documents"]
        top = updated["occurrences"][0]
        self.assertEqual((top["file"], top["match_line"]), ("docs/index.md", 123))
        self.assertNotIn("manual_entry", updated)

    def test_markdown_typo_edits_keep_changed_api_labels_ahead_of_prior_gaps(self):
        if not (Path(os.environ["ARCH4DOCS_HISTORY"]) / "markdown").is_dir():
            self.skipTest("requires Python-Markdown under ARCH4DOCS_HISTORY/markdown")
        rev = "4177c1b8f38541b40111f0258919e000d1a76a50"
        git = self.restore_site("markdown", rev)
        for path in ("docs/cli.md", "docs/extensions/api.md", "docs/extensions/md_in_html.md", "docs/library.md"):
            self.write(path, git("show", rev + ":" + path))
        for data in (service.context(self.root), self.check(scope="changed")):
            work = data["architecture"]["documents"]["maintenance"]
            self.assertEqual(work["priority_total"], 2)
            self.assertEqual([(r["file"], r["line"]) for r in work["items"][:2]],
                             [("docs/extensions/api.md", 325), ("docs/library.md", 351)])
            self.assertEqual((work["base_missing_anchor_total"], work["base_missing_definition_total"]), (42, 109))
        tail = service.context(self.root, doc_offset=work["total"] - 1)["architecture"]["documents"]["maintenance"]
        self.assertEqual(len(tail["items"]), 1)
        self.assertTrue(any(k.startswith("base_missing_") for k in tail["items"][0]))

    def test_markdown_release_pages_follow_current_api_evidence(self):
        if not (Path(os.environ["ARCH4DOCS_HISTORY"]) / "markdown").is_dir():
            self.skipTest("requires Python-Markdown under ARCH4DOCS_HISTORY/markdown")
        rev = "6f825aa753d672ec2d8ec5bc7b70d14b919d2fe1"
        git = self.restore_site("markdown", rev)
        files = ("markdown/core.py", "markdown/extensions/legacy_em.py", "markdown/inlinepatterns.py")
        for path in files:
            self.write(path, git("show", rev + "^:" + path))
        self.commit()
        for path in files:
            self.write(path, git("show", rev + ":" + path))
        docs = service.context(self.root)["architecture"]["documents"]
        work = docs["maintenance"]
        rows = list(work["items"])
        self.assertIn("docs/extensions/api.md", {r["file"] for r in rows[:work["priority_total"]]})
        while len(rows) < work["total"]:
            page = service.context(self.root, doc_offset=len(rows))["architecture"]["documents"]
            items = page["maintenance"]["items"]
            self.assertTrue(items)
            rows.extend(items)
        self.assertEqual(len(rows), work["total"])
        self.assertEqual(rows, sorted(rows, key=lambda r: bool(r.get("archive"))))
        history = {(r["file"], r["line"]) for r in rows if r.get("archive")}
        self.assertIn(("docs/change_log/index.md", 128), history)
        self.assertIn(("docs/change_log/release-2.2.md", 35), history)
        page = "docs/extensions/api.md"
        for result in (work, self.check(scope="changed")["architecture"]["documents"]["maintenance"]):
            first = result["items"][0]
            self.assertEqual((first["file"], first["line"], first["match"]), (page, 352, "former_declaration"))
            self.assertEqual((first["target"], first["base_declaration_line"]), ("markdown/inlinepatterns.py", 599))
        self.write(page, git("show", rev + ":" + page))
        self.assertNotIn("former_declaration", str(service.context(self.root)["architecture"]["documents"]))
        self.assertTrue(any(f["file"] == page and f["line"] == 352 and f["kind"] == "doc.link"
                            and f["detail"]["status"] == "missing-definition" for f in self.graph()[0].facts))

    def test_uvicorn_option_scope_points_to_both_protocols_and_manuals(self):
        if not (Path(os.environ["ARCH4DOCS_HISTORY"]) / "uvicorn").is_dir():
            self.skipTest("requires uvicorn under ARCH4DOCS_HISTORY")
        rev = "f2f65902f0b8780bb9e404fb1998a47bc47c64c8"
        git = self.restore_site("uvicorn", rev)
        for name in ("uvicorn/main.py", "tests/protocols/test_http.py", "tests/protocols/test_http2.py"):
            self.write(name, git("show", rev + "^:" + name))
        self.commit()
        for name in ("uvicorn/main.py", "tests/protocols/test_http.py", "tests/protocols/test_http2.py"):
            self.write(name, git("show", rev + ":" + name))
        pages = {"docs/settings.md", "docs/server-behavior.md"}
        for listed in (False, True):
            if listed:
                for page in pages:
                    self.write(page, git("show", rev + ":" + page))
            docs = service.context(self.root)["architecture"]["documents"]
            hits = [r for r in docs["maintenance"]["items"] if r["action"] == "review_option_scope"]
            self.assertEqual({r["file"] for r in hits}, pages)
            for row in hits:
                self.assertEqual(row["already_listed"], listed)
                self.assertEqual((row["edited_name"], row["target_line"]), ("--limit-connection-max-age", 302))
                self.assertEqual(row["test_cases"], [{"file": "tests/protocols/test_http.py", "line": 906},
                                                     {"file": "tests/protocols/test_http2.py", "line": 850}])

    def test_uvicorn_parallel_implementations_survive_http_update(self):
        if not (Path(os.environ["ARCH4DOCS_HISTORY"]) / "uvicorn").is_dir():
            self.skipTest("requires uvicorn under ARCH4DOCS_HISTORY")
        revision = "e1315645035c36af2a8d682ac9f8494aff57cfac"
        git = self.restore_site("uvicorn", revision)
        page = "docs/deployment/index.md"
        original = (self.root / page).read_bytes()
        pair = b"`uvloop` and `httptools`"
        self.assertEqual(original.count(pair), 1)
        choices = b"`zttp`, `httptools` or `h11`"
        self.write(page, original.replace(pair, choices))
        docs = service.context(self.root)["architecture"]["documents"]
        hit, = [row for row in docs["maintenance"]["items"] if row["action"] == "review_removed_terms"]
        self.assertEqual((hit["file"], hit["line"], hit["base_lines"]), (page, 102, [102]))
        self.assertEqual(original, git("show", revision + "^:" + page))
        self.write(page, original.replace(pair, b"`uvloop` and HTTP (" + choices + b")"))
        docs = self.check(scope="changed")["architecture"]["documents"]
        self.assertFalse(any(row["action"] == "review_removed_terms"
                             for row in docs.get("maintenance", {}).get("items", [])))

    def test_starlette_external_navigation_preserves_archived_links(self):
        if not (Path(os.environ["ARCH4DOCS_HISTORY"]) / "starlette").is_dir():
            self.skipTest("requires starlette under ARCH4DOCS_HISTORY")
        revision = "c150aac30f5933b51147745f7810363676076db8"
        git = self.restore_site("starlette", revision)
        self.write("mkdocs.yml", git("show", revision + ":mkdocs.yml"))
        docs = service.context(self.root)["architecture"]["documents"]
        row, = [r for r in docs["maintenance"]["items"] if r["action"] == "review_external_navigation"]
        self.assertEqual((row["file"], row["target_line"]), ("docs/release-notes.md", 56))

        def links(page):
            return sorted((d["status"], d.get("target") or d["raw"], d.get("fragment", ""))
                          for f in self.graph()[0].facts if f["file"] == page and f["kind"] == "doc.link"
                          for d in [f["detail"]])

        before = links(row["file"])
        self.assertEqual(sum(status == "resolved" for status, _, _ in before), 2)
        source = self.root / row["file"]
        raw = source.read_bytes()
        moved = self.write("CHANGELOG.md", raw.replace(b"](lifespan.md", b"](docs/lifespan.md"))
        self.assertEqual(moved.read_bytes().replace(b"](docs/lifespan.md", b"](lifespan.md"), raw)
        source.unlink()
        self.assertEqual(links("CHANGELOG.md"), before)
        work = self.check(scope="changed")["architecture"]["documents"].get("maintenance", {})
        self.assertFalse(any(r["action"] == "review_external_navigation" for r in work.get("items", [])))

    def review_new_page(self, project, revision, path, group):
        git = self.restore_site(project, revision)
        self.assertFalse((self.root / path).exists())
        body = git("show", revision + ":" + path)
        self.write(path, body)
        view = service.context(self.root)["architecture"]["documents"]
        first = view["maintenance"]["items"][0]
        self.assertEqual((first["action"], first["file"], first["site_group"]),
                         ("review_site_navigation", path, group))
        # For a single group, append beside its last direct peer. For a mixed
        # directory the agent selected the anchor separately after reading nav.
        lines = (self.root / "mkdocs.yml").read_bytes().splitlines(keepends=True)
        if group == view["site_navigation"]["line"]:
            after = next(i for i, raw in enumerate(lines, 1) if b"http2.md" in raw)
        else:
            indent = len(lines[group - 1]) - len(lines[group - 1].lstrip())
            after = group
            while after < len(lines) and len(lines[after]) - len(lines[after].lstrip()) > indent:
                after += 1
        peer = lines[after - 1]
        prefix = peer.split(b"- ", 1)[0]
        quote = "'" if peer.rstrip().endswith(b"'") else ""
        heading = body.decode().splitlines()[0].removeprefix("# ")
        title = " ".join(word if word.isupper() else word.capitalize() for word in heading.split())
        link = path.removeprefix("docs/")
        lines.insert(after, prefix + f"- {title}: {quote}{link}{quote}\n".encode())
        nav = b"".join(lines)
        expected = git("show", revision + ":mkdocs.yml")
        start, end = view["site_navigation"]["line"] - 1, view["site_navigation"]["end"] + 1
        self.assertEqual(lines[start:end], expected.splitlines(keepends=True)[start:end])
        self.assertEqual(b"".join(lines[:after] + lines[after + 1:]), git("show", revision + "^:mkdocs.yml"))
        self.write("mkdocs.yml", nav)
        current = self.check(scope="changed")["architecture"]["documents"]
        self.assertFalse(any(row["action"] == "review_site_navigation"
                             for row in current.get("maintenance", {}).get("items", [])))
        self.assertEqual((self.root / path).read_bytes(), body)

    def test_logging_has_multiple_possible_groups(self):
        self.review_new_page("httpx", "f1157dbc4102ac8e227a0a0bb12a877f592eff58", "docs/logging.md", 26)

    def test_extensions_share_advanced_group(self):
        self.review_new_page("httpx", "c51af4ba52d4103517a91f770e617cc579803b2d", "docs/advanced/extensions.md", 27)

    def test_cli_reference_follows_the_user_guide_index(self):
        revision = "b2083d07f5d07ddfd82c1534bfef7203b77b4307"
        git = self.restore_site("mkdocs", revision)
        terms = [["command line", "CLI"]]
        docs = service.context(self.root, doc_terms=terms)["architecture"]["documents"]
        positions = docs["site_navigation"]["pages"]
        config = positions["docs/user-guide/configuration.md"]
        deploy = positions["docs/user-guide/deploying-your-docs.md"]
        index = config["index_file"]
        self.assertEqual(index, deploy["index_file"])
        self.assertEqual(config["index_line"] + 1, deploy["index_line"])
        page = Path(index).with_name("cli.md").as_posix()
        self.write(page, "# Command Line Interface\n")
        work = service.context(self.root)["architecture"]["documents"]["maintenance"]
        first = work["items"][0]
        self.assertEqual((first["action"], first["index_file"]), ("review_site_navigation", index))
        original = (self.root / index).read_bytes()
        lines = original.splitlines(keepends=True)
        pos = config["index_line"]
        title = (self.root / page).read_text().splitlines()[0].removeprefix("# ")
        lines.insert(pos, f"- [{title}]({Path(page).name})\n".encode())
        self.write(index, b"".join(lines))
        self.assertEqual((self.root / index).read_bytes(), git("show", revision + ":" + index))
        current = self.check(scope="changed")["architecture"]["documents"]
        self.assertFalse(any(r["action"] == "review_site_navigation"
                             for r in current.get("maintenance", {}).get("items", [])))
        updated = service.context(self.root, doc_terms=[["Command Line Interface"]])["architecture"]["documents"]
        self.assertEqual(updated["site_navigation"]["pages"][page]["index_line"], pos + 1)
        self.assertEqual((self.root / "mkdocs.yml").read_bytes(), git("show", revision + "^:mkdocs.yml"))

    def test_api_shares_developer_group(self):
        self.review_new_page("mkdocs", "9c0a8e50b11b70f803500cd73e7256b63f64b5e3", "docs/dev-guide/api.md", 30)

    def check_environment_read(self, revision, line, key):
        path = "docs/environment_variables.md"
        self.replay("httpx", revision, [(path, line, key)], site=True)
        first = self.first_page[0]
        self.assertEqual((first["file"], first["line"], first["match"], first["edited_name"]),
                         (path, line, "environment_read", key))
        if key == "HTTPX_LOG_LEVEL":
            self.assertEqual((first["site_group"], first["site_line"]), (36, 39))

    def test_explicit_auth_replaces_environment_read(self):
        self.check_environment_read("59914c7690573d5f9b17bce4172405294cb08278", 135, "NETRC")

    def test_standard_logging_replaces_environment_read(self):
        self.check_environment_read("f1157dbc4102ac8e227a0a0bb12a877f592eff58", 11, "HTTPX_LOG_LEVEL")

    def test_httpx_status_reference_round_trip(self):
        revision = "18d7721c385bd06516d91b3e6e8c55c8af9ca7b6"
        row = ("docs/quickstart.md", 288, "https://httpstatuses.com/404")
        self.assertIn(row[:2], self.replay("httpx", revision, [row]))
        # Model an agent-approved edit. Selection alone does not repair the example.
        path = self.root / row[0]
        lines = path.read_bytes().splitlines(keepends=True)
        lines[row[1] - 1] = lines[row[1] - 1].replace(
            row[2].encode(), b"https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/404")
        path.write_bytes(b"".join(lines))
        expected = subprocess.check_output(["git", "-C", str(Path(os.environ["ARCH4DOCS_HISTORY"]) / "httpx"),
                                            "show", revision + ":" + row[0]])
        self.assertEqual(path.read_bytes(), expected)
        work = service.context(self.root)["architecture"]["documents"].get("maintenance", {})
        self.assertFalse(any(r.get("match") == "origin" for r in work.get("items", ())))


@unittest.skipUnless(os.getenv("ARCH4DOCS_COMMANDER"), "requires local Commander.js history")
class CommanderHistory(Documents):
    # First six joint lib/*.js and Readme.md changes with at most 32 manual
    # lines added plus removed, starting from 6d7d114. Keep misses in the panel.
    revisions = (
        "f4bd4700021c7f0258834c803f354f06241518be",
        "63eed4aa05435575d515311bb5efaf6d88b6be84",
        "c324ea3d70e00d8cff6d14edde4366af1ed3b7c3",
        "f6302de32c773e9f0d3bb71e257d308885af3603",
        "8263b7f098983fac7545fe7f0c61be2d90b2b53a",
        "49423a288b6561190461bf91231a18085e60dad4",
    )

    transfer = (
        "5629947a2ff3e8f04ce593b50b26de4de16b8504",
        "b9ca39062455d25b564269e832372c87a6569f8a",
        "09244af7ab71d4241bb9566380db7fd56eceb969",
        "ff08a02866d5431a9702edb43915b448c3002f82",
        "0ae5b2fbaad3c1afe774ae2904a1d71ebd94a51a",
        "2c7f687eaea6e7b29b917db8d71a06fe6fbfb53e",
    )

    @staticmethod
    def git(*args):
        return subprocess.check_output(["git", "-C", os.environ["ARCH4DOCS_COMMANDER"],
                                        "-c", "core.autocrlf=false", *args])

    def test_source_deprecations_reach_guides_without_query(self):
        cases = [
            ("7d234372fb7d23b948a756c572d3350fef19191c", "_args", "alias", "registeredArguments"),
            ("580286c9f21f72d4b6ff7f3f01fbfb057e94dbe3", "combineFlagAndOptionalValue", "tag", None),
            ("2e76741f46de787518b2ce321d0ab4d02d1501e3", "InvalidOptionArgumentError",
             "marker_removed", "InvalidArgumentError"),
        ]
        for rev, member, signal, alias in cases:
            with self.subTest(rev=rev):
                case = CommanderHistory()
                case.setUp()
                self.addCleanup(case.doCleanups)
                case.restore(rev + "^", manual=True)
                types = "typings/index.d.ts"
                case.write(types, self.git("show", rev + "^:" + types))
                case.commit()
                for path in (types, "lib/command.js", "index.js"):
                    case.write(path, self.git("show", rev + ":" + path))
                docs = service.context(case.root)["architecture"]["documents"]
                items = docs["maintenance"]["items"]
                rows = [r for r in items if r["action"] == "review_deprecation"]
                self.assertCountEqual([(r["file"], r["line"]) for r in rows], [
                    ("docs/deprecated.md", 143 if signal == "marker_removed" else 1),
                    ("docs/zh-CN/不再推荐使用的功能.md", 157 if signal == "marker_removed" else 1)])
                for row in rows:
                    self.assertEqual((row["edited_name"], row["signal"], row.get("alias_of")),
                                     (member, signal, alias))
                    self.assertEqual(row.get("since"), "v15" if signal == "tag" else None)
                if signal == "tag":
                    self.assertIn(("docs/options-in-depth.md", 202), [(x["file"], x["line"]) for x in items])

    def test_task_lookup_surfaces_both_manuals_and_deprecation_guide(self):
        cases = [
            ("832e62a40e1ee466cb1e2fd083d78e6a1a43cda7", "storeOptionsAsProperties", 1029, 963),
            ("a546970f42082d6ecc617a757bce46bcfe78b25f", "command:*", 782, 735),
        ]
        for rev, term, en, zh in cases:
            with self.subTest(revision=rev):
                case = CommanderHistory()
                case.setUp()
                self.addCleanup(case.doCleanups)
                case.restore(rev + "^", manual=True)
                case.commit()
                docs = service.context(case.root, query="deprecate " + term)["architecture"]["documents"]
                self.assertIn("docs/deprecated.md", {r["file"] for r in docs["occurrences"]})
                self.assertCountEqual([(r["file"], r["line"]) for r in docs["example_hits"]],
                                      [("Readme.md", en), ("Readme_zh-CN.md", zh)])
                self.assertFalse(any(r["type"] == "literal" for r in docs["occurrences"]))
                peer, = docs["related_manuals"]
                self.assertEqual((peer["source"], peer["file"]),
                                 ("docs/deprecated.md", "docs/zh-CN/不再推荐使用的功能.md"))
                self.assertGreaterEqual(peer["shared"], 5)

    def test_lost_translated_heading_points_back_to_encoded_contents_entry(self):
        rev = "74a23dd262cd16e180386dd389ea621bfd113cc1"
        name = "Readme_zh-CN.md"
        self.restore(rev + "^", manual=True)
        self.commit()
        page = self.root / name
        lines = page.read_bytes().splitlines(keepends=True)
        sections = service.context(self.root, doc_terms=[["Tidelift"]])["architecture"]["documents"]["sections"]
        section, = [s for s in sections if s["file"] == name]
        self.assertEqual((section["heading_line"], section["toc_line"]), (1051, 54))
        del lines[section["heading_line"] - 2:]
        page.write_bytes(b"".join(lines))
        work = service.context(self.root)["architecture"]["documents"]["maintenance"]
        row = work["items"][0]
        self.assertEqual((row["file"], row["line"], row["base_target_line"]), (name, 54, 1051))
        del lines[row["line"] - 1]
        page.write_bytes(b"".join(lines))
        self.assertEqual(page.read_bytes(), self.git("show", rev + ":" + name))
        after = service.context(self.root)["architecture"]["documents"]["maintenance"]
        self.assertFalse(any(r.get("base_target_line") for r in after["items"]))

    def test_node_floor_in_both_manuals_preserves_compatibility_notes(self):
        revision = "a0ca1bd4722b8459c7d6bab426c283c63c39bb68"
        expected = {"Readme.md": 1139, "Readme_zh-CN.md": 1062}
        for name in (*expected, "package.json"):
            self.write(name, self.git("show", revision + "^:" + name))
        self.commit()
        self.write("package.json", self.git("show", revision + ":package.json"))
        for report in (service.context(self.root), self.check(scope="changed")):
            rows = report["architecture"]["documents"]["maintenance"]["items"]
            self.assertCountEqual([(r["file"], r["line"]) for r in rows if r.get("match") == "runtime"],
                                  list(expected.items()))
        for name, line in expected.items():
            page = self.root / name
            lines = page.read_bytes().splitlines(keepends=True)
            lines[line - 1] = lines[line - 1].replace(b"v16", b"v18")
            page.write_bytes(b"".join(lines))
            self.assertEqual(page.read_bytes(), self.git("show", revision + ":" + name))
        work = service.context(self.root)["architecture"]["documents"].get("maintenance", {})
        self.assertFalse(any(r.get("match") == "runtime" for r in work.get("items", ())))

    def test_changed_example_in_a_caption_with_several_sources(self):
        rev = "d6609677a5ff6f256298fe6e06c888fbe997edb2"
        script = "examples/options-extra.js"
        for name in (script, "Readme.md", "Readme_zh-CN.md", "examples/options-env.js",
                     "examples/options-conflicts.js"):
            self.write(name, self.git("show", rev + "^:" + name))
        self.commit()
        self.write(script, self.git("show", rev + ":" + script))
        work = service.context(self.root)["architecture"]["documents"]["maintenance"]
        self.assertCountEqual([(r["file"], r["line"], r["example_context"].get("caption_links", 1))
                               for r in work["items"] if r.get("match") == "linked_example"],
                              [("Readme.md", 407, 3), ("Readme_zh-CN.md", 297, 1)])

    def test_script_link_follows_all_manuals_and_transcripts(self):
        for rev, count in (("86a2bae59114d723fc36bb2bbf44b922a5f586be", 2),
                           ("2c51b5ad31652375c9732450c79eff3a2c1a8aea", 2),
                           ("30e6b8c529996a68fbea09216bcea2cfb5304af2", 4)):
            with self.subTest(revision=rev):
                case = CommanderHistory()
                case.setUp()
                self.addCleanup(case.doCleanups)
                case.check_linked_examples(rev, count)

    def check_linked_examples(self, rev, count):
        paths = self.git("diff", "--name-only", rev + "^", rev).decode().splitlines()
        for path in paths:
            self.write(path, self.git("show", rev + "^:" + path))
        self.commit()
        for path in paths:
            if path.endswith(".js"):
                self.write(path, self.git("show", rev + ":" + path))
        result = service.context(self.root)["architecture"]["documents"]["maintenance"]
        rows = [r for r in result["items"] if r.get("match") == "linked_example"]
        self.assertEqual(len(rows), count)
        for path in (p for p in paths if p.endswith(".md")):
            patch = self.git("diff", "-U0", rev + "^", rev, "--", path)
            changed = {int(n) + i for n, size in re.findall(rb"^@@ -(\d+)(?:,(\d+))? ", patch, re.M)
                       for i in range(int(size or 1))}
            self.assertTrue(changed)
            for row in rows:
                if row["file"] == path:
                    span = row["example_context"]
                    covered = set(range(span["line"], span["end"] + 1))
                    self.assertTrue(changed & covered)
                    changed -= covered
            self.assertFalse(changed)

    def restore(self, revision, manual=False):
        paths = ["lib", "index.js", "package.json"]
        if manual:
            paths.extend(n for n in self.git("ls-tree", "-rz", "--name-only", revision).decode().split("\0")
                         if n.endswith(".md"))
        data = self.git("archive", "--format=zip", revision, "--", *paths)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for path in archive.namelist():
                self.assertFalse(Path(path).is_absolute() or ".." in Path(path).parts)
                if not path.endswith("/"):
                    self.write(path, archive.read(path))

    # Eight subsequent changes. Terms were chosen by the agent from subjects
    # and old interfaces, before reading the new manual. Never infer them from the diff.
    tasks = (
        ("cc2db5b9a20e48cf4d107db50036f8fd1ad4b3ca",
         [["command","commands","subcommand","subcommands"],["description","description()","summary"]],
         [["`.description()`","`.command()`"]]),
        ("1d270784f5282c737ada9036671c591254c9ee71",
         [["conflict","conflicts","conflicting"]],
         [["`.conflicts()`","`.option()`"],["`Option`"]]),
        ("fc4fd417ee3ddde6a8b01b6767bd711f4dfc4347",
         [["option","options"],["conflicting","conflicts","incompatible"]],
         [["`.option()`"],["`Option`"]]),
        ("7a59df49d62c660137f75fb5200d199feb755f68",
         [["error","errors"],["display","displaying","output","custom"]],
         [["`.exitOverride()`","errors"],["exit","display","`process.exit()`"]]),
        ("772eb532d24b39d9fd9c6e017fe7c61fa156afcb",
         [["options"],["global","parent"]],
         [["`.opts()`"],["options"]]),
        ("9a56cc7c11c1b56207ec103173770ae4ca1e0f02",
         [["option","options"],["default","defaults"]],
         [["`.option()`"],["`Option`"]]),
        ("6e00f444c4de8d8179cc68e6c28c85dfe8f9824e",
         [["option","options"],["value","values"],["source","set","get"]],
         [["`.getOptionValue()`","`.setOptionValue()`"]]),
        ("91ccfd5d6329292cc1fa80cc3bd8171c4ea8d733",
         [["unknown"],["command","option","commands","options"]],
         [["error","errors"],["unknown","help"]]),
    )

    # Next four eligible changes, reserved for checking adjacent examples.
    example_transfer = (
        ("8571a7590b3a802523a719da82a49a88da687812",
         [["option","options"],["environment","variable"]],
         [["`Option`","`.addOption()`"]]),
        ("4663597b76555a4fa6036c23f899fcda2422c9a3",
         [["argument","arguments"],["action","handler"]],
         [["`.action()`","`.argument()`","`.parse()`"]]),
        ("082717f3f1a4117262a44044b108f79d395282f0",
         [["help"],["error","errors"]],
         [["`.help()`","`.outputHelp()`","`.exitOverride()`"]]),
        ("708527ed128f80d2c3b1a7c5b761a6df566b8e90",
         [["choice","choices"],["argument","arguments"]],
         [["`Argument`","`.argument()`","`.addArgument()`","`.choices()`"]]),
    )

    def test_task_words_and_existing_interfaces(self):
        primary = self.measure_tasks(self.tasks)
        self.assertEqual(primary[2:4], [11, 9])
        self.assertGreaterEqual(primary[0], 2)
        self.assertGreaterEqual(primary[1], 4)
        self.assertGreaterEqual(primary[4], 9)
        transfer = self.measure_tasks(self.example_transfer)
        self.assertEqual(transfer[2:4], [10, 5])
        self.assertGreaterEqual(transfer[4], 3)

    def measure_tasks(self, samples):
        totals = [0] * 9
        navigation = [0] * 5
        for rev, task, api in samples:
            with self.subTest(revision=rev):
                case = CommanderHistory()
                case.setUp()
                self.addCleanup(case.doCleanups)
                case.restore(rev + "^", manual=True)
                case.commit()
                manual = case.root / "Readme.md"
                before = manual.read_bytes()
                pages, sections = [], {}
                for terms in (task, api):
                    data = service.context(case.root, ["lib/command.js"], doc_terms=terms)
                    docs = data["architecture"]["documents"]
                    self.assertEqual(docs["search"]["scope"], "project_documents")
                    pages.append([row for row in docs["occurrences"] if row["file"] == "Readme.md"])
                    for section in docs.get("sections", []):
                        if section["file"] == "Readme.md":
                            sections[section["heading_line"]] = section
                self.assertEqual(manual.read_bytes(), before)
                diff = self.git("diff", "-U0", rev + "^", rev, "--", "Readme.md").decode()
                spans = [(int(n), int(k or 1)) for n, k in re.findall(r"^@@ -(\d+)(?:,(\d+))? ", diff, re.M)]

                def hits(rows):
                    return sum(any(row["line"] < n + size and row["end"] >= n for row in rows)
                               for n, size in spans if size)

                matched = pages[0] + pages[1]
                contexts = [row["example_context"] for row in matched if "example_context" in row]
                adjacent = [{"line": e.get("caption_line", e["line"]), "end": e["end"]} for e in contexts]
                examples = [{"line": row["line"], "end": e.get("example_end", e["end"])}
                            for row, e in zip(adjacent, contexts)]

                def covered(rows):
                    return {i for row in rows for i in range(row["line"], row["end"] + 1)}

                extra = covered(adjacent) - covered(matched)
                edited = {i for n, size in spans for i in range(n, n + size)}
                counts = [hits(pages[0]), hits(matched), sum(k > 0 for _, k in spans),
                          sum(k == 0 for _, k in spans), hits(matched + adjacent), len(extra), len(extra & edited)]
                counts.extend([hits(matched + examples), len(covered(examples) - covered(matched))])
                print(rev[:7], "task, combined, old hunks, insertions, with context, extra lines, changed, "
                      "without transcript, extra lines without transcript", counts)
                totals = [a + b for a, b in zip(totals, counts)]
                additions = case.review_placement(rev, sections, contexts, spans)
                navigation = [a + b for a, b in zip(navigation, additions)]
                if rev.startswith("6e00f44"):
                    row, = pages[1]
                    case.review_value_source(rev, row, before)
                if rev.startswith("1d27078"):
                    row, = pages[1]
                    case.review_example_links(rev, row["example_context"], before)
        print("placement: section pairs, prose, transcripts, sections reviewed, paired coordinates", navigation)
        self.assertEqual(navigation[:3], [2, 2, 3] if samples == self.tasks else [1, 0, 2])
        print("panel totals", totals)
        return totals

    def review_placement(self, rev, sections, contexts, spans):
        # Count reading boundaries, never claim that these coordinates choose an edit.
        # A new section must match BOTH adjacent coordinates on the same result.
        insertions = [n for n, size in spans if not size]
        paired = [(n, row["toc_line"]) for n, row in sections.items() if "toc_line" in row]
        counts = [0, 0, 0, len(sections), len(paired)]
        if rev[:7] in {"cc2db5b", "7a59df4", "082717f"}:
            entry, heading = insertions
            counts[0] = int((heading + 1, entry + 1) in paired)
            self.check_contents_gap(rev, entry)
        elif rev[:7] in {"772eb53", "91ccfd5", "4663597"}:
            counts[1] = sum(any(s.get("next_heading_line") == n + 1 for s in sections.values())
                            for n in insertions)
        elif rev[:7] in {"fc4fd41", "9a56cc7", "8571a75"}:
            counts[2] = sum(any(c.get("transcript_line", n + 1) <= n < c["end"] for c in contexts)
                            for n in insertions)
        else:
            self.assertFalse(insertions)
        return counts

    def check_contents_gap(self, rev, entry):
        # Start with the new body but withhold the new contents line. Rebuild it
        # from the heading and list indentation, then verify the actual anchor.
        expected = self.git("show", rev + ":Readme.md")
        lines = expected.splitlines(keepends=True)
        del lines[entry]
        self.write("Readme.md", b"".join(lines))
        data = service.context(self.root)["architecture"]["documents"]
        gap, = [r for r in data["maintenance"]["items"] if r["action"] == "review_navigation"]
        self.assertEqual((gap["file"], gap["toc_before"], gap["toc_after"]), ("Readme.md", entry, entry + 1))
        heading = next(f["detail"] for f in self.graph()[0].facts if f["file"] == gap["file"]
                       and f["kind"] == "doc.unit" and f["line"] == gap["line"])
        pos = gap["toc_after"] - 1
        prefix = lines[pos].split(b"[", 1)[0]
        lines.insert(pos, prefix + f"[{heading['title']}](#{heading['section']})\n".encode())
        path = self.write(gap["file"], b"".join(lines))
        self.assertEqual(path.read_bytes(), expected)
        reviewed = self.check(scope="changed")["architecture"]["documents"]
        self.assertFalse(any(row["action"] == "review_navigation"
                             for row in reviewed.get("maintenance", {}).get("items", [])))
        link, = [f["detail"] for f in self.graph()[0].facts if f["file"] == gap["file"]
                 and f["kind"] == "doc.link" and f["line"] == pos + 1]
        self.assertEqual((link["status"], link["target_line"]), ("resolved", gap["line"] + 1))

    def review_example_links(self, revision, context, before):
        # The agent selects source paths explicitly after reading the caption.
        # Never execute examples or modify project ignore rules.
        path = "examples/options-extra.js"
        new_path = "examples/options-conflicts.js"

        def read(rev, name):
            return self.git("show", rev + ":" + name)

        self.restore(revision)
        source = self.write(path, read(revision, path))
        example = self.write(new_path, read(revision, new_path))
        lines = before.splitlines(keepends=True)
        caption = context["caption_line"] - 1
        self.assertIn(path.encode(), lines[caption])
        lines[caption] = lines[caption].rstrip(b"\n") + f", [{example.name}](./{new_path})\n".encode()
        old = read(revision + "^", path).splitlines(keepends=True)
        new = source.read_bytes().splitlines(keepends=True)
        # Match by the old example, never by the upstream manual's new contents.
        index, = [i for i in range(context["line"], context["example_end"] - 1)
                  if b".conflicts(" in lines[i] and lines[i] in old]
        replacement, = [line for line in new if b".conflicts(" in line and b".addOption(" in line]
        lines[index] = replacement
        manual = self.write("Readme.md", b"".join(lines))
        self.assertEqual(manual.read_bytes(), read(revision, "Readme.md"))
        links = {f["detail"]["target"] for f in self.graph()[0].facts if f["file"] == "Readme.md"
                 and f["line"] == caption + 1 and f["kind"] == "doc.link" and f["detail"]["status"] == "resolved"}
        self.assertTrue({path, new_path} <= links)

    def review_value_source(self, revision, row, before):
        self.restore(revision)
        names = ["getOptionValueSource", "setOptionValueWithSource"]
        implementation = (self.root / "lib/command.js").read_bytes()
        for name in names:
            self.assertIn(b"\n  " + name.encode() + b"(", implementation)
        # An agent-approved insertion. Preserve the entire original manual, including
        # links and the distinction between reading and setting an individual value.
        line = row["end"]
        lines = before.splitlines(keepends=True)
        lines.insert(line, b"Read the origin with `.getOptionValueSource()` or supply it alongside the value "
                     b"with `.setOptionValueWithSource()`.\n")
        path = self.write(row["file"], b"".join(lines))
        terms = [["`." + name + "()`"] for name in names]
        docs = service.context(self.root, ["lib/command.js"], doc_terms=terms)["architecture"]["documents"]
        hit, = [r for r in docs["occurrences"] if r["file"] == row["file"]]
        self.assertEqual(hit["match_line"], line + 1)
        updated = path.read_bytes().splitlines(keepends=True)
        actual = updated.pop(line)
        self.assertEqual(b"".join(updated), before)
        target = self.git("show", revision + ":Readme.md")
        # Compare new method references, not upstream wording.
        methods = rb"`\.(\w+)\(\)`"
        self.assertEqual(set(re.findall(methods, actual)),
                         set(re.findall(methods, target)) - set(re.findall(methods, before)))

    def test_manual_panel(self):
        for rev in self.revisions + self.transfer:
            with self.subTest(revision=rev):
                case = CommanderHistory()
                case.setUp()
                self.addCleanup(case.doCleanups)
                case.restore(rev + "^", manual=True)
                case.commit()
                case.restore(rev)
                path = case.root / "Readme.md"
                before = path.read_bytes()
                work = service.context(case.root)["architecture"]["documents"].get("maintenance", {})
                rows = work.get("items", [])
                self.assertEqual(path.read_bytes(), before)
                lines = {r["line"] for r in rows if r["file"] == "Readme.md"}
                diff = self.git("diff", "-U0", rev + "^", rev, "--", "Readme.md").decode()
                spans = [(int(n), int(size or 1)) for n, size in re.findall(r"^@@ -(\d+)(?:,(\d+))? ", diff, re.M)]
                hits = sum(bool(lines.intersection(range(n, n + size))) for n, size in spans)
                print(rev[:7], "first page", len(rows), "old hunks", hits, "/", sum(s > 0 for _, s in spans),
                      "insertions", sum(s == 0 for _, s in spans))
                candidates = [(r["file"], r["line"]) for r in rows if r.get("match") == "behavior"]
                print(rev[:7], "behavior", candidates)
                if rev in self.revisions:
                    expected = {"63eed4a": 282, "8263b7f": 178, "49423a2": 962}.get(rev[:7])
                    self.assertEqual(candidates, [("Readme.md", expected)] if expected else [])
                if rev == self.revisions[0]:
                    self.assertEqual(lines, {79, 106, 154, 161, 1060})
                    self.assertEqual(hits, 4)
                    case.review_imports(before, rev)
                if rev == self.revisions[-1]:
                    case.review_repeated_parse(before, rev)

    def review_repeated_parse(self, before, rev):
        # Verify the independent task-word search as a fallback, without double-counting.
        terms = [["parse"], ["multiple", "again"]]

        def occurrences():
            return service.context(self.root, doc_terms=terms)["architecture"]["documents"]["occurrences"]

        row, = occurrences()
        self.assertEqual((row["file"], row["line"]), ("Readme.md", 962))
        lines = before.splitlines(keepends=True)
        start = row["line"] - 1
        self.assertFalse(lines[start + 1].strip())
        del lines[start:start + 2]
        path = self.write(row["file"], b"".join(lines))
        self.assertEqual(path.read_bytes(), self.git("show", rev + ":Readme.md"))
        self.assertFalse(occurrences())

    def review_imports(self, before, rev):
        # Simulate four reviewed edits. Keep the deliberate CommonJS example.
        lines = before.splitlines(keepends=True)
        for n in (79, 106, 154, 1060):
            lines[n - 1] = re.sub(rb"const (\{ \w+ \}) = require\(([^)]+)\);", rb"import \1 from \2;", lines[n - 1])
        del lines[152]
        updated = self.write("Readme.md", b"".join(lines)).read_bytes()
        expected = self.git("show", rev + ":Readme.md").splitlines(keepends=True)
        # Two unrelated copy edits are outside this import-only exercise.
        expected[149], expected[556] = before.splitlines(True)[149], before.splitlines(True)[557]
        self.assertEqual(updated, b"".join(expected))
        work = service.context(self.root, ["package.json"])["architecture"]["documents"]["maintenance"]
        self.assertEqual([r["line"] for r in work["items"] if r.get("match") == "module_format"
                          and r["file"] == "Readme.md"], [160])
