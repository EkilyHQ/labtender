"""First-run tests use a disposable home and the official SDK as the client."""

import json
import os
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from labtender_mcp import __version__
from labtender_mcp.client import Dashboard, JobError
from labtender_mcp.connection import current, save_connection, selection
from labtender_mcp.server import Service
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from test_stdio import MockBoard

PLUGIN = Path(__file__).resolve().parents[2] / "plugins" / "labtender"
BOOT = {"configure_labtender", "list_devices"}


class Board(MockBoard):
    def do_GET(self):
        self.server.reads.append(self.path)
        if self.path == "/api/v1/access":
            return self.send({"manage": self.server.manage})
        if self.path == "/api/v1/overview" and self.server.broken:
            return self.send({"timestamp": 0, "devices": "not a list"})
        super().do_GET()


class PluginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.home / ".local/share/labtender-mcp/connection.json"
        self.root = self.home / "Labtender"
        self.board = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Board))
        self.board.posts = []
        self.board.reads = []
        self.board.manage = True
        self.board.broken = False
        thread = Thread(target=self.board.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.board.shutdown)
        self.url = f"http://127.0.0.1:{self.board.server_port}"
        self.choice = {"url": self.url + "/#settings", "permission": "只读"}
        self.forms = []

    async def answer(self, context, params):
        self.forms.append(params.requestedSchema)
        if self.choice is None:
            return types.ElicitResult(action="cancel")
        return types.ElicitResult(action="accept", content=self.choice)

    @asynccontextmanager
    async def connect(self, forms=True):
        # No virtualenv, CLI registration or user-installed MCP library in this home.
        python = self.home / ".cache/codex-runtimes/codex-primary-runtime/dependencies/python"
        if not python.exists():
            python.parent.mkdir(parents=True)
            python.symlink_to(sys.prefix, target_is_directory=True)
        params = StdioServerParameters(
            command="/bin/sh",
            args=["./launch.sh"],
            cwd=PLUGIN,
            env={"HOME": str(self.home), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(self.home)},
        )
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write, elicitation_callback=self.answer if forms else None) as client,
        ):
            hello = await client.initialize()
            self.assertEqual(hello.serverInfo.version, __version__)
            self.assertTrue(hello.capabilities.tools.listChanged)
            self.client = client
            yield

    async def names(self):
        return {t.name for t in (await self.client.list_tools()).tools}

    async def configure(self, *, failed=False, args=None):
        result = await self.client.call_tool("configure_labtender", args or {})
        self.assertEqual(result.isError, failed, str(result.content)[:220])
        return result.structuredContent

    async def test_first_use_read_reconnection_and_mode_changes(self):
        async with self.connect():
            self.assertEqual(await self.names(), BOOT)
            self.assertEqual(
                (await self.client.call_tool("list_devices", {})).structuredContent["status"],
                "not_configured",
            )
            self.assertFalse(self.board.reads)
            self.assertFalse(self.config.exists())
            result = await self.configure()
            self.assertEqual(self.forms[0]["required"], ["url", "permission"])
            fields = self.forms[0]["properties"]
            self.assertEqual(fields["permission"]["enum"], ["只读", "可排队", "可开印"])
            self.assertEqual(fields["permission"]["default"], "只读")
            self.assertNotIn("default", fields["url"])
            self.assertEqual(result["url"], self.url)
            self.assertEqual(result["status"], "connected")
            self.assertEqual(len(result["devices"]), 2)
            self.assertNotIn("private-", str(result))
            self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
            self.assertCountEqual(self.board.reads, ["/api/v1/overview", "/api/v1/access"])
            self.assertEqual(len(await self.names()), 7)
            self.assertTrue(
                (await self.client.call_tool("prepare_job", {"device": "p", "record": 7})).isError
            )
            self.assertFalse(self.root.exists())
        async with self.connect():
            self.assertEqual(len(await self.names()), 7)
            self.choice["permission"] = "可排队"
            self.assertEqual((await self.configure())["mode"], "queue")
            self.assertEqual(self.forms[-1]["properties"]["url"]["default"], self.url)
            self.assertEqual(json.loads(self.config.read_text())["roots"], [str(self.root)])
            self.assertEqual(len(await self.names()), 10)
            self.assertNotIn("start_job", await self.names())
            self.assertTrue((await self.client.call_tool("start_job", {"plan_id": "a" * 24})).isError)
            self.choice["permission"] = "可开印"
            self.assertEqual((await self.configure())["mode"], "print")
            self.assertIn("start_job", await self.names())
            self.assertEqual(len(await self.names()), 11)
            self.assertEqual(self.forms[-1]["properties"]["permission"]["default"], "可排队")
            self.choice["permission"] = "只读"
            self.assertEqual((await self.configure())["mode"], "read")
            self.assertEqual(json.loads(self.config.read_text())["roots"], [])
            self.assertNotIn("prepare_job", await self.names())
            self.assertFalse(self.board.posts)

    async def test_no_silent_grants_and_no_prior_writes(self):
        async with self.connect(forms=False):
            await self.configure(failed=True)
        async with self.connect():
            await self.configure(failed=True, args=self.choice)
            await self.configure(failed=True, args={"mode": "print"})
            await self.configure(failed=True, args={"roots": ["/"]})
            self.assertFalse(self.forms)
            self.choice = None
            self.assertEqual((await self.configure())["status"], "cancelled")
            self.choice = {"url": "http://example.com", "permission": "可开印"}
            await self.configure(failed=True)
            self.choice = {"url": self.url, "permission": "print"}
            await self.configure(failed=True)
            self.assertFalse(self.board.reads)
            self.assertFalse(self.config.exists())
            self.assertFalse(self.root.exists())
            self.assertFalse(self.board.posts)

    async def test_failed_change_preserves_connection(self):
        async with self.connect():
            self.board.manage = False
            await self.configure()
            original = self.config.read_bytes()
            self.choice["permission"] = "可开印"
            await self.configure(failed=True)
            self.board.manage = True
            self.board.broken = True
            await self.configure(failed=True)
            self.board.broken = False
            self.root.symlink_to(self.home, target_is_directory=True)
            await self.configure(failed=True)
            self.assertEqual(original, self.config.read_bytes())
            self.assertEqual(len(await self.names()), 7)
            self.assertFalse(self.board.posts)

    async def test_change_in_another_session_revokes_pending_print(self):
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}))
        api = Dashboard(self.url)
        save_connection(api, "print", [])
        service = Service(plugin=True)
        prepared = await service.call("prepare_job", {"device": "p", "record": 7}, self.answer)

        async def approve(message, schema):
            save_connection(api, "read", [])
            self.assertNotIn("start_job", {t["name"] for t in service.tools()})
            return {"cleared": True, "materials": True}

        data = {"plan_id": prepared["structuredContent"]["plan_id"], "slots": [0]}
        with self.assertRaises(JobError):
            await service.call("start_job", data, approve)
        with self.assertRaises(JobError):
            await service.call("start_job", data, approve)
        self.assertEqual([p for p, _ in self.board.posts], ["/manage/reprint/prepare"])

    async def test_discard_pending_plans_on_reconfiguration(self):
        async with self.connect():
            self.choice["permission"] = "可开印"
            await self.configure()
            result = await self.client.call_tool("prepare_job", {"device": "p", "record": 7})
            self.assertFalse(result.isError, str(result.content)[:160])
            plan = result.structuredContent
            self.choice["permission"] = "可排队"
            await self.configure()
            result = await self.client.call_tool("enqueue_job", {"plan_id": plan["plan_id"]})
            self.assertTrue(result.isError)
            self.assertEqual([p for p, _ in self.board.posts], ["/manage/reprint/prepare"])

    def test_private_config_and_symlink_replacement(self):
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}))
        self.root.mkdir()
        save_connection(Dashboard(self.url), "queue", [self.root])
        self.assertEqual(current()[1], "queue")
        self.config.chmod(0o644)
        self.assertIsNone(current())
        self.config.chmod(0o600)
        self.root.rename(self.home / "other")
        self.root.symlink_to(self.home / "other", target_is_directory=True)
        self.assertIsNone(current())

    def test_address_shortcuts(self):
        for name, url in [
            ("lab.local", "http://lab.local:8080"),
            ("lab.local:9876", "http://lab.local:9876"),
            ("192.168.1.5", "http://192.168.1.5:8080"),
            (self.url + "/#settings", self.url),
        ]:
            self.assertEqual(selection({"url": name, "permission": "只读"})[0].url, url)
