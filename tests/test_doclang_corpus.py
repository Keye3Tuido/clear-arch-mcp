"""Score sentence-initial condition boundaries in pinned, unmodified Markdown files."""
import os
from pathlib import Path
import subprocess
import unittest

from tests.test_doclang import Documents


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


def position(line, body, offset):
    return line + body.count("\n", 0, offset), offset - body.rfind("\n", 0, offset) - 1


@unittest.skipUnless(os.getenv("DOCLANG_CORPUS"), "set DOCLANG_CORPUS to the parent of the three Git repositories")
class Corpus(Documents):
    def test_premise_boundaries(self):
        self.score(GOLD, 15)

    def test_transfer(self):
        self.score(TRANSFER, 7)

    def score(self, labels, minimum):
        raw, actual = {}, {key: set() for key in labels}
        for key in labels:
            repo, path = key.split("/", 1)
            folder = Path(os.environ["DOCLANG_CORPUS"]) / repo
            data = subprocess.check_output(["git", "-C", str(folder), "show", f"{REVISIONS[repo]}:docs/{path}.md"])
            self.write(key + ".md", data)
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
