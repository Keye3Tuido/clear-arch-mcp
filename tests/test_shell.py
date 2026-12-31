"""Exercise the bundled Shell adapter through the same host used by the CLI and MCP."""
import tempfile
import unittest
from pathlib import Path

from cleararch.core import service
from cleararch.core.navigation import locate
from tests.test_core import ARCH_YML, git, write


class ShellTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src = "src/core/entities/start.bash"
        self.web = "src/web/run.zsh"
        self.plugin = service.ports.plugins().discover()["shell"]

    def graph(self, text):
        write(self.root, self.src, text)
        return service.ports.plugins().extract(self.plugin, self.root, [self.src])

    def test_auto_detection_and_mixed_cycle(self):
        git(self.root, "init", "-q")
        write(self.root, "app/main.sh", "source ../lib/tool.bash\n")
        write(self.root, "lib/tool.bash", "zsh ../app/helper.zsh\n")
        write(self.root, "app/helper.zsh", "bash ./main.sh\n")
        write(self.root, "app/demo.py", "import sys\n")
        result = service.check(self.root, scope="full")
        self.assertEqual(result["files_checked"], 4)
        self.assertTrue(result["architecture"]["file_cycles"])
        self.assertNotIn("Shell", str(result["architecture"]["coverage"]))

    def test_rules_preflight_and_incremental(self):
        git(self.root, "init", "-q")
        write(self.root, "arch.yml", ARCH_YML.replace("[toy]", "[shell]"))
        write(self.root, self.web, "echo hello")
        write(self.root, self.src, "#!/bin/bash\nsource ../../web/run.zsh\n. sql-lib.sh\n")
        for scope in ("full", "files", "changed"):
            with self.subTest(scope=scope):
                result = service.check(self.root, scope=scope, files=[self.src] if scope == "files" else [])
                self.assertEqual({(v["rule"], v["line"]) for v in result["blocking"]},
                                 {("DEP-01", 2), ("DEP-05", 3)})
        answers = service.can_depend(self.root, self.src, ["../../web/run.zsh", "sql-lib.sh"])["results"]
        self.assertEqual([r["rule"] for r in answers], ["DEP-01", "DEP-05"])
        self.assertEqual(answers[0]["resolved"], self.web)

    def test_commands_relative_to_script_and_root(self):
        write(self.root, self.web, "")
        write(self.root, "lib/lib file.sh", "")
        graph = self.graph(r"""
            . "$(dirname "$0")/../../web/run.zsh"
            if true; then source 'lib/lib file.sh'; fi
            exec bash -eu -- src/web/run.zsh
            ./src/web/run.zsh && sh \
              'lib/lib file.sh'
        """)
        self.assertEqual([(d.line, d.dst) for d in graph.deps], [
            (2, self.web), (3, "lib/lib file.sh"), (4, self.web), (5, self.web), (5, "lib/lib file.sh")])

    def test_script_anchor_and_dynamic_preflight(self):
        git(self.root, "init", "-q")
        write(self.root, self.web, "")
        path = '$(dirname "${BASH_SOURCE[0]}")/../../web/run.zsh'
        graph = self.graph(f'source "{path}"\n')
        self.assertEqual([d.dst for d in graph.deps], [self.web])
        answers = service.can_depend(self.root, self.src, [path, "$DIR/run.zsh"])["results"]
        self.assertEqual(answers[0]["resolved"], self.web)
        self.assertIsNone(answers[1]["allowed"])
        self.assertIn("dynamic", answers[1]["reason"])

    def test_data_is_not_executed_or_mistaken_for_commands(self):
        write(self.root, self.web, "")
        graph = self.graph(f"""
            # source {self.web}
            echo 'source {self.web}; bash {self.web}'
            cat <<-'END'
            . {self.web}
            END
            bash -c 'source {self.web}'
            source "$HOME/unknown.sh"
            . "$(touch {self.root}/ran)/unknown"
        """)
        self.assertFalse((self.root / "ran").exists())
        self.assertFalse(graph.deps)
        self.assertFalse(graph.external)
        self.assertTrue({7, 8, 9}.issubset({n["line"] for n in graph.notes}))

    def test_preflight_and_extraction_decode_escaped_spaces(self):
        git(self.root, "init", "-q")
        target = "src/core/entities/lib file.sh"
        write(self.root, target, "")
        graph = self.graph(r"source lib\ file.sh")
        self.assertEqual([d.dst for d in graph.deps], [target])
        specs = [r"lib\ file.sh", '"lib file.sh"', "lib file.sh"]
        results = service.can_depend(self.root, self.src, specs)["results"]
        self.assertEqual([r["resolved"] for r in results], [target] * 3)

    def test_literal_and_escaped_dirname_do_not_create_edges(self):
        write(self.root, "src/core/entities/util.sh", "")
        graph = self.graph(r"""
            source '$(dirname "$0")/util.sh'
            source "\$(dirname $0)/util.sh"
            n=$((1 << 2))
            source "$(dirname "$0")"/util.sh
        """)
        self.assertEqual([d.line for d in graph.deps], [5])

    def test_multiple_real_targets_are_not_guessed(self):
        git(self.root, "init", "-q")
        for f in ("util.sh", "src/core/entities/util.sh"):
            write(self.root, f, "")
        graph = self.graph("source ./util.sh")
        self.assertFalse(graph.deps)
        self.assertIn("ambiguous", graph.notes[0]["message"])
        result = service.can_depend(self.root, self.src, ["./util.sh"])["results"][0]
        self.assertFalse(result["allowed"])
        self.assertIn("ambiguous", result["reason"])

    def test_shell_only_no_git_and_navigation(self):
        write(self.root, "Makefile", "all:; bash scripts/install.bash")
        write(self.root, "scripts/install.bash", "function deploy_tools() { :; }")
        write(self.root, "scripts/check.zsh", "deploy_tools")
        result = service.check(self.root, scope="full")
        self.assertEqual(result["files_checked"], 2)
        self.assertEqual(len(locate(self.root, "deploy_tools")), 2)
