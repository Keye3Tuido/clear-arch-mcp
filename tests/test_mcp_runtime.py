"""Run the real installed stdio entry point against a private, offline release."""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cleararch
from cleararch.integrations import install, mcp_runtime, updates
from tests.test_install import REPO, bundle

try:
    from mcp import Client, StdioServerParameters
except ImportError:
    Client = None


# Only replace network I/O and the retry interval. The worker runs the packaged SDK.
_BOOT = """
import sys, os, functools
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
from tests.test_install import fake_github
from cleararch.integrations import updates
os.environ.pop("CLEARARCH_NO_UPDATE", None)
home = updates.default_home()
def fetch(url, allowed, limit):
    if not (home / "online").exists():
        raise OSError("fixture offline")
    return fake_github("v9.0.0", (home / "release.zip").read_bytes())(url, allowed, limit)
updates.check = functools.partial(updates.check, get=fetch)
updates.RETRY_SECONDS = 0.2
from cleararch.integrations.mcp_server import main
sys.exit(main())
"""


class RuntimeTests(unittest.TestCase):
    def test_another_sessions_update_is_seen_during_network_cooldown(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            updates.set_current(home, "9.0.0")
            server = mcp_runtime.Supervisor(home, None)
            server.next_check = float("inf")
            with patch.object(mcp_runtime, "_start") as start:
                server._tick()
                start.assert_called_once_with(home, "9.0.0", server.events)

    def test_explicit_opt_out_does_not_switch_workers(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            updates.set_current(home, "9.0.0")
            (home / "updates.json").write_text('{"auto":false}')
            server = mcp_runtime.Supervisor(home, None)
            server.next_check = float("inf")
            with patch.object(mcp_runtime, "_start") as start:
                server._tick()
                start.assert_not_called()

    def test_switch_waits_for_inflight_request(self):
        with tempfile.TemporaryDirectory() as d:
            server = mcp_runtime.Supervisor(Path(d), None)
            server.active = old = Mock()
            server.candidate = new = Mock()
            new.poll.return_value = None
            server.ready = True
            server.target = "9.0.0"
            server.pending[3] = "tools/call"
            server._switch()
            self.assertIs(server.active, old)
            self.assertIsNone(updates.current_version(server.home))
            server.pending.clear()
            server._switch()
            self.assertIs(server.active, new)
            self.assertEqual(updates.current_version(server.home), "9.0.0")

    def test_unhealthy_replacement_keeps_current_server(self):
        with tempfile.TemporaryDirectory() as d:
            server = mcp_runtime.Supervisor(Path(d), None)
            server.active = old = Mock()
            server.candidate = Mock()
            server.target = "9.0.0"
            server.initialize = b'{"id": 1, "method": "initialize"}\n'
            with patch("sys.stderr"):
                server._candidate_reply(b'{"id": 1, "error": {"code": -1}}\n')
            self.assertIs(server.active, old)
            self.assertIsNone(server.candidate)
            self.assertIsNone(updates.current_version(server.home))
            self.assertIn("failed", server.note)

    @unittest.skipIf(Client is None, "MCP SDK not installed")
    def test_offline_retry_restarts_on_same_connection(self):
        for mode in ("legacy", "auto"):
            with self.subTest(mode=mode):
                self._exercise_mode(mode)

    def _exercise_mode(self, mode):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            version = install.copy_running(home)
            updates.set_current(home, version)
            data = {"cleararch/" + p.relative_to(REPO).as_posix(): p.read_bytes()
                    for p in (REPO / "cleararch/data").glob("*") if p.is_file()}
            rules = "cleararch/cleararch/data/architecture-rules.md"
            data[rules] = data[rules].replace(b"| DEP-01 | ", b"| DEP-01 | NEW-WORKER ", 1)
            (home / "release.zip").write_bytes(bundle("9.0.0", data))
            env = dict(os.environ, CLEARARCH_HOME=str(home), PYTHONPATH=str(REPO))
            env.pop("CLEARARCH_NO_UPDATE", None)
            params = StdioServerParameters(command=sys.executable,
                args=["-c", _BOOT, str(home / "versions" / version)], env=env, cwd=tmp)

            async def exercise():
                async with Client(params, mode=mode) as client:
                    async def rule():
                        result = await client.call_tool("arch_rule", {"rule_id": "DEP-01"})
                        self.assertFalse(result.is_error, result.content)
                        self.assertEqual(result.structured_content["query"], "DEP-01")
                        return " ".join(c.text for c in result.content)

                    self.assertIn("fixture offline", await rule())
                    self.assertEqual(updates.current_version(home), cleararch.__version__)
                    (home / "online").touch()
                    for _ in range(150):
                        await asyncio.sleep(0.1)
                        if updates.current_version(home) == "9.0.0":
                            break
                    self.assertEqual(updates.current_version(home), "9.0.0")
                    switched = await rule()
                    self.assertIn("automatically restarted on 9.0.0", switched)
                    self.assertIn("NEW-WORKER", switched)
                    self.assertIn("NEW-WORKER", await rule())
                    tools = (await client.list_tools()).tools
                    self.assertEqual(len(tools), 9)
                    self.assertIn("arch_organize", {t.name for t in tools})

            asyncio.run(asyncio.wait_for(exercise(), 30))
