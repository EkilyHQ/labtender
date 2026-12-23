"""Studio-wide folder revisions and deletion fences, including old disks."""
import asyncio
from unittest.mock import patch

from fastapi import HTTPException

import file_folders as ff
from studio_plans import Conflict
from test_studio_catalog import models
from test_studio_tasks import TaskLab
import test_membership as membership


class FileTree(TaskLab):
    async def test_empty_source_import_does_not_invalidate_an_edit(self):
        a, b, c = await self.devices()
        await a.catalog.tick()
        original = b.catalog.organization({})
        result = await b.catalog.organize(dict(action="create", revision=original["revision"],
                                              parent=0, name="Parts"))
        self.assertEqual(result["revision"], original["revision"] + 1)
        self.assertEqual(c.catalog.organization({})["folders"], result["folders"])
        await c.catalog.tick()
        self.assertEqual(c.catalog.organization({})["revision"], result["revision"])

    async def test_tree_and_deletion_survive_offline_origin_and_new_session(self):
        a, b, c = await self.devices()
        expected = models(a.history.connection())
        key, note, retired = list(expected)
        state = ff.read(a.history)
        folder = ff.change(a.history, dict(action="create", revision=state["revision"], parent=0, name="Box"))
        root = folder["folders"][0]["id"]
        ff.change(a.history, dict(action="move", revision=folder["revision"], parent=root, files=[key]))
        for node in a, b, c:
            await node.catalog.tick()
            await node.content.tick()
        self.wire("a", "a")
        for k in "bc":
            self.wire(k, "bc")
        await self.poll("bc")
        org = c.catalog.organization({})
        self.assertEqual(org, b.catalog.organization({}))
        root = org["placements"][key]
        self.assertIn(retired, org["trash"])
        self.assertEqual(org["folders"][0]["name"], "Box")
        async with self.hosts["b"].browser() as client:
            route = "/manage/files/folders"
            async def edit(action, **values):
                req = dict(action=action, revision=org["revision"], **values)
                saved = await client.post(route, json=req)
                self.assertEqual(saved.status_code, 200, saved.text[:160])
                before = org["revision"]
                org.update(saved.json())
                self.assertGreater(org["revision"], before)
                return req
            original = await edit("edit", id=root, name="Workshop", parent=0)
            self.assertEqual((await client.post(route, json=original)).status_code, 409)
            await edit("restore", files=[retired], folders=[])
            await edit("rename", sha=key, name="A part")
            await edit("create", parent=root, name="Parts")
            child = org["folders"][-1]["id"]
            await edit("move", files=[key, note], parent=child)
            await edit("pin", folders=[child], files=[key])
            await edit("trash", files=[note], folders=[root, child])
            self.assertEqual(list(org["hidden"]), [str(root)])
            self.assertNotIn(note, org["trash"])
            await edit("restore", files=[], folders=[root])
            self.assertEqual(org["placements"][note], child)
            await edit("trash", files=[note], folders=[])
            started, resume = asyncio.Event(), asyncio.Event()
            lib = c.room.files
            async def delayed(*args, **kwargs):
                started.set()
                await resume.wait()
                return expected[note]
            with patch.object(lib, "_asset", side_effect=delayed):
                reading = asyncio.create_task(lib.asset(note, 1, "download"))
                await asyncio.wait_for(started.wait(), 1)
                try:
                    await edit("purge", files=[note], folders=[])
                finally:
                    resume.set()
                with self.assertRaises(HTTPException):
                    await reading
            self.assertFalse(c.vault.has(note))
            self.assertEqual(org["cleanup"]["deleted"], 1)
        for k in "abc":
            self.wire(k, "abc")
        await self.poll("abc")
        await self.converge()
        a.catalog.retry_at = 0
        await a.catalog.tick()
        for node in (a, b, c):
            self.assertNotIn(note, node.catalog.files())
            self.assertNotIn(note, node.content.entries())
            self.assertIn(key, node.catalog.files())
            self.assertEqual(node.catalog.organization({})["names"][key], "A part")
            self.assertEqual(node.catalog.organization({})["folders"][0]["name"], "Workshop")
            with self.assertRaises(HTTPException):
                await node.room.files.asset(note, 1, "download")
        self.assertEqual(a.history.original(note), expected[note])
        b.disconnect()
        b = membership.reboot(self, "b").center
        self.wire("b", "b")
        self.assertIn(note, b.state.directory.retired)
        self.assertEqual(b.catalog.organization({})["placements"][key], child)
        with self.assertRaises(HTTPException):
            await b.room.files.asset(note, 1, "cover")

    async def test_folder_purge_with_queue_reference_is_atomic(self):
        a, b, c = await self.cut()
        sha = self.obj.info["sha256"]
        other = next(iter(models(a.history.connection())))
        for n in (a, b, c):
            await n.catalog.tick()
        async def act(action, **kw):
            return await b.catalog.organize(dict(action=action, revision=b.state.directory.revision, **kw))
        root = (await act("create", parent=0, name="Printing"))["folders"][-1]["id"]
        await act("move", files=[sha, other], parent=root)
        await act("trash", files=[], folders=[root])
        result = await act("purge", files=[], folders=[root])
        self.assertEqual(result["cleanup"]["removed"], 0)
        self.assertEqual(result["cleanup"]["protected"][sha]["queue"], 2)
        self.assertIn(other, result["placements"])
        self.assertTrue(a.vault.has(sha))
        self.assertEqual(c.state.directory.hidden, b.state.directory.hidden)
        with self.assertRaises(Conflict):
            await act("move", files=[sha], parent=0)
        await act("restore", folders=[root], files=[])
        self.assertEqual([r["taskId"] for r in c.state.plans[self.key]["items"]], self.order)
