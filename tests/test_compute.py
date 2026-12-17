"""Two paired fake hosts, isolated workspaces. No real queues or printers."""

import asyncio
import os
import unittest
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import patch

import test_host_plugins as f
import test_studio_dataset as studio
from fastapi import HTTPException

import compute
import host_plugins as plugins
from deploy.migrate_photos import migrate, snapshot


class TestSlicer(f.Dummy):
    def verify(self, folder, options, expected):
        return super().verify(folder, options, expected) | {"plate": 1}


ID = "f" * 32
URL = compute.PREFIX + "/" + ID
METRICS = dict(version=1, cores=8, cpu=10, memory=4096, free=4096)


class Scheduling(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await f.Linked.asyncSetUp(self)
        self.enterContext(patch("compute.resources", return_value=METRICS))
        self.enterContext(patch("compute.POLL", 0.02))
        self.scheduler = self.left.plugins.scheduler

    async def enable(self, both=False):
        self.enterContext(patch.dict(plugins.PROVIDERS, {"bambu-studio": TestSlicer}))
        await self.remote.post("/manage/plugins", json=f.ENABLE)
        if both:
            await self.local.post("/manage/plugins", json=f.ENABLE)
        await self.left.pull(f.B.id)

    async def submit(self, data=f.SAMPLE):
        res = await self.local.post(URL + f.STL, headers=f.HEAD, content=data)
        self.assertEqual(res.status_code, 200, res.text)
        return self.scheduler.lookup(ID)

    async def asyncTearDown(self):
        for host in self.a, self.b:
            host.printer.client.publish.assert_not_called()

    async def test_capacity_score_and_malformed_advertisements(self):
        await self.enable(True)
        options = {"provider": "bambu-studio", "model": "A1", "diameter": "0.4"}
        rows = self.scheduler.candidates(options, None)
        self.assertEqual(len(rows), 2)
        self.assertGreater(compute.score(rows[0]), compute.score(rows[1]))
        self.assertIsNone(compute.score(rows[0] | dict(busy=True)))
        self.assertIsNone(compute.score(rows[0] | dict(compute=METRICS | {"memory": 100})))
        self.assertEqual(self.scheduler.candidates(options | {"diameter": "0.2"}, None), [])
        self.assertEqual(plugins.public_capabilities([{"id": "shell", "capability": "exec"}]), [])
        for value in (None, METRICS | {"version": 2}, METRICS | {"memory": True}, METRICS | {"cpu": -5}):
            self.assertIsNone(compute.public(value))
        self.assertNotIn("paths", compute.public(METRICS | {"paths": ["private"]}))
        self.assertEqual(
            (await self.local.post(self.b.base + URL + f.STL, headers=f.HEAD, content=f.SAMPLE)).status_code,
            403,
        )
        self.assertEqual(
            (
                await self.local.post(
                    self.b.base + compute.WORK + "/" + ID + f.STL, headers=f.HEAD, content=f.SAMPLE
                )
            ).status_code,
            404,
        )
        self.assertEqual(
            (
                await self.remote.post(compute.WORK + "/" + ID + f.STL, headers=f.HEAD, content=f.SAMPLE)
            ).status_code,
            404,
        )

    async def test_lost_ack_retry_never_reassigns_and_survives_restart(self):
        await self.enable()
        sent = self.left.file_request
        gate = asyncio.Event()
        requests = []
        payload = f.sliced()

        async def cli(argv, folder, item):
            await gate.wait()
            (folder / f.bambu.OUTPUT).write_bytes(payload)

        async def interrupted(pk, path, *args, **kw):
            requests.append(path)
            if len(requests) == 2:
                raise HTTPException(503)
            r = await sent(pk, path, *args, **kw)
            if len(requests) == 1:
                raise HTTPException(502)
            return r

        with (
            patch.object(self.left, "file_request", side_effect=interrupted),
            patch("host_plugins.run_cli", side_effect=cli) as invoke,
        ):
            t = await self.submit()
            self.assertIs(t, await self.submit())
            self.assertEqual(
                (await self.local.post(URL + f.STL, headers=f.HEAD, content=b"different")).status_code, 409
            )
            for _ in range(60):
                if t.phase == "slicing":
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(self.left.plugins.pending)
            self.assertEqual(t.phase, "slicing")
            (worker_id,) = self.right.plugins.items
            # Even the same peer cannot fetch a scheduled job through legacy routes.
            legacy = self.b.base + plugins.PREFIX + "/" + worker_id
            self.assertEqual((await self.local.get(legacy)).status_code, 404)
            self.assertEqual((await self.local.get(legacy + "/download")).status_code, 404)
            self.assertEqual((await self.local.post(legacy + "/cancel", json={})).status_code, 404)
            gate.set()
            await asyncio.wait_for(t.runner, 5)
            self.assertEqual(t.phase, "ready", t.message)
            self.assertEqual(t.attempts, 1)
            self.assertEqual(invoke.call_count, 1)
            self.assertEqual((await self.local.get(URL + "/download")).content, payload)
            self.assertEqual(t.progress, 100)
            self.assertEqual((await self.local.post(URL + "/cancel", json={})).status_code, 200)
            self.assertFalse(self.left.plugins.pending)
            self.assertFalse(self.right.plugins.pending)
            fresh = plugins.Plugins(self.left.path.parent, self.left, f.persist)
            with self.assertRaises(HTTPException):
                fresh.scheduler.launch(ID, t.options, f.SAMPLE)

    async def test_failure_after_acceptance_moves_only_after_terminal_reply(self):
        await self.enable(True)
        self.left.capabilities[f.B.id][0]["compute"] = METRICS | {"cores": 20, "memory": 8192}
        calls = []

        async def cli(argv, folder, item):
            calls.append(item.owner)
            if len(calls) == 1:
                raise TimeoutError
            (folder / f.bambu.OUTPUT).write_bytes(f.sliced())

        with patch("host_plugins.run_cli", side_effect=cli):
            t = await self.submit()
            await asyncio.wait_for(t.runner, 5)
        self.assertEqual(t.phase, "ready", t.message)
        self.assertEqual(t.attempts, 2)
        self.assertEqual(calls[0][0], f.A.id)
        self.assertEqual(calls[1], ("local",))

    async def test_busy_then_cancel_while_disconnected(self):
        await self.enable()
        self.left.capabilities[f.B.id][0]["busy"] = True
        with patch("host_plugins.run_cli") as invoke:
            t = await self.submit()
            await asyncio.sleep(0.05)
            self.assertEqual(t.phase, "waiting")
            self.assertFalse(invoke.called)
            self.left.capabilities[f.B.id][0]["busy"] = False
            with patch.object(self.left, "file_request", side_effect=HTTPException(502)):
                await asyncio.sleep(0.08)
                self.assertEqual(t.phase, "reconnecting")
                await self.local.post(URL + "/cancel", json={})
                await asyncio.gather(t.runner, return_exceptions=True)
                self.assertEqual(t.attempts, 1)
                self.assertFalse(self.scheduler.tasks)

    async def test_untrusted_plugin_corruption_and_unschedulable(self):
        res = await self.local.post(URL + f.STL, headers=f.HEAD, content=f.SAMPLE)
        self.assertEqual(res.status_code, 409)
        await self.enable()
        request = self.scheduler.request

        async def broken(pk, link, ident, action, *args):
            if action == "download":
                return b"corrupt"
            return await request(pk, link, ident, action, *args)

        async def cli(argv, folder, item):
            (folder / f.bambu.OUTPUT).write_bytes(f.sliced())

        with (
            patch.object(self.scheduler, "request", side_effect=broken),
            patch("host_plugins.run_cli", side_effect=cli),
        ):
            t = await self.submit()
            await asyncio.wait_for(t.runner, 4)
            self.assertEqual(t.phase, "failed")
            self.assertIsNone(t.data)
            self.assertIn("校验", t.message)

    @unittest.skipUnless(os.getenv("LABTENDER_TEST_BAMBU_CLI") == "1", "requires Bambu Studio")
    async def test_real_studio_slice_then_mesh_reslice_on_automatically_selected_host(self):
        await self.remote.post("/manage/plugins", json=f.ENABLE)
        await self.left.pull(f.B.id)
        original = self.a.db.print_queues(["test"])
        t = await self.submit(f.cube())
        await asyncio.wait_for(t.runner, 60)
        self.assertEqual(t.phase, "ready", t.message)
        self.assertEqual(t.node, self.b.local["nodeId"])
        data = t.data
        sha = sha256(data).hexdigest()
        self.assertEqual(sha, t.result["sha256"])
        await self.local.post(URL + "/cancel", json={})
        await self.left.pull(f.B.id)
        ident = "d" * 32
        url = compute.PREFIX + "/" + ident
        opts = dict(
            provider="bambu-studio",
            model="X2D",
            format="mesh",
            diameter="0.6",
            plate="1",
            material="source",
            bed="smooth",
        )
        with patch.object(self.left.files, "asset", return_value=SimpleNamespace(body=data)):
            resp = await self.local.post(url, params=opts, json={"sha256": sha})
            self.assertEqual(resp.status_code, 200, resp.text)
        work = self.scheduler.lookup(ident)
        await asyncio.wait_for(work.runner, 60)
        self.assertEqual(work.phase, "ready", work.message)
        self.assertEqual(work.digest, sha)
        self.assertNotEqual(work.result["sha256"], sha)
        for suffix in ("/preview", "/preview/paths", "/download"):
            self.assertEqual((await self.local.get(url + suffix)).status_code, 200)
        self.assertEqual(original, self.a.db.print_queues(["test"]))


class LegacyImport(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = studio.Studio.asyncSetUp
    rescan = studio.Studio.rescan
    seed = studio.Studio.seed

    async def test_old_labels_keep_history_and_references_then_replicate_once(self):
        first, second = await self.seed(2, shared=False)
        self.photos.edit_many([dict(id=first["id"], revision=0)], "occupied", "原标注")
        device = {"test": "A1"}
        with self.photos.database() as db:
            db.execute("DELETE FROM sample_info WHERE id=?", (second["id"],))
            records = snapshot(db, device)
            self.assertEqual(migrate(db, device, records)["changed"], 2)
            self.assertEqual(migrate(db, device, records)["changed"], 0)
        catalog = self.photos.catalog(shared=True)["items"]
        self.assertEqual(len(catalog), 2)
        (labeled,) = [r for r in catalog if r["label"] == "occupied"]
        self.assertEqual(labeled["history"][-1]["actor"], "原标注")
        self.assertEqual(labeled["task"]["record"], 1)
        await self.rescan()
        self.assertEqual(self.sender.snapshot.spec["images"], [sha256(self.img).hexdigest()])
        self.assertEqual(self.receiver.receipt(self.pk)["phase"], "current")
