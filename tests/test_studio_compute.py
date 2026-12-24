"""Boot without the origin and verify isolated, attempt-bound worker output."""
import asyncio
import hashlib
import io
import re
import os
import unittest
import zipfile
from unittest.mock import patch

import host_plugins
import test_compute as fx
import test_host_plugins as slicer
import test_membership as membership
from studio_plans import Conflict
from test_studio_center import Lab


def output():
    """One real, internally consistent A1 plate matching slicer.STL."""
    with zipfile.ZipFile(io.BytesIO(slicer.sliced())) as z:
        parts = {path: z.read(path) for path in z.namelist()}
    xml = parts["Metadata/slice_info.config"]
    xml = xml.replace(b'<plate><metadata key="index" value="1"/></plate>', b"")
    xml = xml.replace(b'key="index" value="2"', b'key="index" value="1"')
    xml = re.sub(rb'<filament id="3".*?/>', b'', xml)
    parts["Metadata/slice_info.config"] = xml.replace(b"FFFFFF", b"0078FF")
    parts["Metadata/project_settings.config"] = parts["Metadata/project_settings.config"].replace(b"FFFFFF", b"0078FF")
    path = "Metadata/plate_1.gcode"
    parts[path] = parts.pop("Metadata/plate_2.gcode").replace(b"FFFFFF", b"0078FF")
    del parts["Metadata/plate_2.gcode.md5"]
    parts[path+".md5"] = hashlib.md5(parts[path], usedforsecurity=False).hexdigest().encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for key, raw in parts.items():
            z.writestr(key, raw)
    return buf.getvalue()


class TestWork(Lab):
    def clock(self):
        # Keep the event loop, membership and authenticated transports on
        # their own clocks. Only the local compute observer is skewed.
        clock = self.enterContext(patch("studio_compute.time"))
        clock.monotonic.return_value = 100
        clock.time.return_value = 2**40
        return clock

    async def waiting(self):
        self.enterContext(patch("compute.resources", return_value=fx.METRICS))
        self.enterContext(patch.dict(host_plugins.PROVIDERS, {"bambu-studio": fx.TestSlicer}))
        a, b, c = await self.start()
        for center in (a, b, c):
            self.addAsyncCleanup(center.room.plugins.close)
        async with self.hosts["c"].browser() as host:
            self.assertEqual((await host.post("/manage/plugins", json=slicer.ENABLE)).status_code, 200)
        await self.poll("abc")
        async with self.hosts["a"].browser() as host:
            result = await host.post(fx.URL + slicer.STL, headers=slicer.HEAD, content=slicer.SAMPLE)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["phase"], "waiting")
        return a, b, c

    async def test_pre_stream_decision_replays_without_new_fields_or_different_receipts(self):
        membership.create(self.a)
        a = self.a.center
        a.enable()
        await a.submit("admit", a.consent)
        self.assertFalse(a.state.streams)
        ref = await a.content.save(slicer.SAMPLE)
        await a.submit("compute", dict(action="create", id=fx.ID, kind="slice", input=ref,
                       parameters=dict(provider="bambu-studio"), name="", version="test",
                       target=None, attachments=[]))
        with patch.object(a.work, "candidates", return_value=[a.me]):
            await a.work.tick()
        self.assertEqual(a.work.get(fx.ID)["worker"], a.me)
        data = dict(action="progress", id=fx.ID, previous=a.work.get(fx.ID)["attempt"],
                    progress=35, checkpoint="checking")
        receipt = await a.submit("compute", data)
        self.assertEqual(receipt, dict(id=fx.ID, status="running"))
        record = a.vault.get("log", f"{a.state.slot:020d}")["value"]
        self.assertEqual(set(record), {"group", "by", "membership", "epoch", "kind", "op", "data", "at", "signature"})
        self.assertEqual(record["data"], data)
        before = a.journal.events.digest()
        public = a.work.public(fx.ID)
        self.assertNotIn("_event", public)
        a.disconnect()
        a = membership.reboot(self, "a").center
        self.assertEqual(a.work.public(fx.ID), public)
        self.assertEqual(a.state.operations[record["op"]][1], receipt)
        self.assertEqual(a.journal.events.digest(), before)

    async def test_same_progress_is_alive_but_replay_pin_and_other_jobs_are_not(self):
        clock = self.clock()
        a, b, c = await self.waiting()
        await a.work.assign(fx.ID, b.me)
        attempt = a.work.get(fx.ID)["attempt"]
        pulse = dict(action="progress", id=fx.ID, previous=attempt, progress=35, checkpoint="checking")
        with patch("studio_events.time") as worker:
            worker.time.return_value = 1700000000
            await b.submit("compute", pulse)
            first = a.work.public(fx.ID)
            clock.monotonic.return_value += 40
            await b.submit("compute", pulse)
        self.assertEqual(a.work.public(fx.ID), first)
        pages = a.journal.events.sorted
        self.assertEqual(len([d for d in pages if d["data"] == pulse]), 2)
        self.assertTrue(all("_event" not in d and "_event" not in d["data"] for d in pages))
        clock.monotonic.return_value += 40
        await a.work.tick()
        self.assertEqual(a.work.get(fx.ID)["attempt"], attempt)
        a.journal.events.ingest(pages, witness=b.me)
        await a.checkpoint()
        a.journal.events.ingest(pages, witness=b.me)
        await b.work.create("d"*32, b.work.get(fx.ID)["parameters"], slicer.SAMPLE, draft=True)
        async with self.hosts["a"].browser() as host:
            tasks = (await host.get("/manage/studio/tasks")).json()["compute"]
            self.assertEqual({job["id"] for job in tasks}, {fx.ID, "d"*32})
            self.assertTrue(all("_event" not in job for job in tasks))
        clock.time.return_value = 1
        clock.monotonic.return_value += 5
        await a.work.tick()
        self.assertEqual(a.work.get(fx.ID)["attempt"], attempt)
        clock.monotonic.return_value += 1
        await a.work.tick()
        self.assertEqual(a.work.get(fx.ID)["worker"], c.me)
        self.assertEqual(a.work.public(fx.ID)["attempts"], 2)
        with self.assertRaises(Conflict):
            await b.submit("compute", pulse)
        a.journal.events.ingest(pages, witness=b.me)
        self.assertEqual(a.work.get(fx.ID)["worker"], c.me)

    async def test_waiting_allows_other_proposers_only_after_local_grace(self):
        clock = self.clock()
        a, b, c = await self.waiting()
        b.progress[a.me] = b.state.slot
        clock.monotonic.return_value += 44
        await b.work.tick()
        self.assertEqual(a.work.get(fx.ID)["status"], "waiting")
        clock.time.return_value = 1
        clock.monotonic.return_value += 2
        await b.work.tick()
        self.assertEqual(a.work.get(fx.ID)["worker"], c.me)

    async def test_worker_reassignment(self):
        self.enterContext(patch("compute.POLL", 0.01))
        a, b, c = await self.waiting()
        raw = output()
        async def cli(argv, folder, item):
            (folder / slicer.bambu.OUTPUT).write_bytes(raw)
        run = self.enterContext(patch("host_plugins.run_cli", side_effect=cli))
        await a.work.assign(fx.ID, b.me)
        previous = b.work.get(fx.ID)["attempt"]
        await b.submit("compute", dict(id=fx.ID, previous=previous, action="progress",
                                        progress=35, checkpoint="checking"))
        a.disconnect()
        clock = self.clock()
        a = membership.reboot(self, "a").center
        self.addAsyncCleanup(a.room.plugins.close)
        self.assertEqual(a.work.public(fx.ID)["progress"], 35)
        self.assertEqual(a.work.get(fx.ID)["checkpoint"], "checking")
        self.wire("b", "b")
        self.wire("a", "ac")
        self.wire("c", "ac")
        await self.poll("ac")
        await self.converge("ac", 1)
        await c.content.tick()
        await a.content.tick()
        clock.monotonic.return_value += 44
        await a.work.tick()
        self.assertEqual(a.work.get(fx.ID)["attempt"], previous)
        clock.time.return_value = 1
        clock.monotonic.return_value += 2
        await a.work.tick()
        self.assertEqual(a.work.get(fx.ID)["worker"], c.me)
        current = c.work.get(fx.ID)["attempt"]
        self.assertNotEqual(previous, current)
        with self.assertRaises(Conflict):
            await c.work.finish(fx.ID, previous, b"late", {})
        with self.assertRaises(Conflict):
            await c.work.finish(fx.ID, current, raw, dict(size=len(raw), sha256="f"*64))
        await c.work.tick()
        await asyncio.wait_for(c.work.active[fx.ID].runner, 4)
        await c.work.tick()
        self.assertEqual(a.work.get(fx.ID)["status"], "done")
        self.assertEqual(a.work.public(fx.ID)["result"]["sha256"], hashlib.sha256(raw).hexdigest())
        async with self.hosts["a"].browser() as client:
            self.assertEqual((await client.get(fx.URL + "/download")).content, raw)
        self.assertEqual(run.call_count, 1)
        self.hosts["c"].printer.client.publish.assert_not_called()


    async def test_draft_restored_without_running_and_explicit_resume(self):
        a, b, c = await self.start()
        for node in (a, b, c):
            self.addAsyncCleanup(node.room.plugins.close)
        self.enterContext(patch.dict(host_plugins.PROVIDERS, {"bambu-studio": fx.TestSlicer}))
        key = "d"*32
        path = "/manage/studio/drafts/" + key
        async with self.hosts["a"].browser() as host:
            saved = await host.post(path + slicer.STL, headers=slicer.HEAD |
                                    {"X-Labtender-Filename": "prototype.stl"}, content=slicer.SAMPLE)
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()["phase"], "saved")
            duplicate = await host.post(path + slicer.STL, headers=slicer.HEAD, content=b"different")
            self.assertEqual(duplicate.status_code, 409)
            self.assertFalse(a.work.active)
        await b.content.tick()
        b.disconnect()
        b = membership.reboot(self, "b").center
        self.addAsyncCleanup(b.room.plugins.close)
        for k in "bc":
            self.wire(k, "bc")
        await self.poll("bc")
        await self.converge("bc", 1)
        await b.work.tick()
        self.assertFalse(b.work.active)
        async with self.hosts["b"].browser() as host:
            task = (await host.get("/manage/studio/tasks")).json()["compute"][0]
            self.assertEqual(task["name"], "prototype.stl")
            self.assertEqual(task["parameters"]["diameter"], "0.4")
            self.assertEqual((await host.get("/manage/studio/inputs/" + key + "/0")).content, slicer.SAMPLE)
            params = {"input": task["input"], "version": task["version"]}
            failed = await host.post(path + "/start", json=dict(params, version="wrong"))
            self.assertEqual(failed.status_code, 409)
            result = await host.post(path + "/start", json=params)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["phase"], "waiting")
            self.assertEqual((await host.post(path + "/start", json=params)).status_code, 409)
            self.assertEqual(c.state.compute[key]["kind"], "slice")
            self.assertEqual(len(c.state.compute), 1)
            self.assertFalse(c.state.attempts)

    async def test_target_binding_and_forged_result(self):
        clock = self.clock()
        self.enterContext(patch.dict(host_plugins.PROVIDERS, {"bambu-studio": fx.TestSlicer}))
        a,b,c = await self.start()
        for node in (a,b,c):
            self.addAsyncCleanup(node.room.plugins.close)
        async with self.hosts["a"].browser() as host:
            headers = slicer.HEAD | {"X-Labtender-Worker": a.log.active[b.me]["node"]}
            ok = await host.post(fx.URL + slicer.STL, headers=headers, content=slicer.SAMPLE)
            self.assertEqual(ok.status_code, 200)
            retry = await host.post(fx.URL + slicer.STL, headers=headers, content=slicer.SAMPLE)
            self.assertEqual(retry.json(), ok.json())
            change = await host.post(fx.URL + slicer.STL, headers=slicer.HEAD, content=slicer.SAMPLE)
            self.assertEqual(change.status_code, 409)
        with self.assertRaises(Conflict):
            await a.work.assign(fx.ID, c.me)
        await a.work.assign(fx.ID, b.me)
        row = b.work.get(fx.ID)
        clock.monotonic.return_value += 46
        cap = dict(node=a.log.active[c.me]["node"], pluginVersion=row["version"],
                   capability=fx.TestSlicer.capability)
        with patch.object(a.work.scheduler, "candidates", return_value=[cap]) as choices, \
                patch("studio_compute.compute_policy.rank") as rank:
            await a.work.tick()
            choices.assert_called_once()
            rank.assert_not_called()
        self.assertEqual(a.work.get(fx.ID)["attempt"], row["attempt"])
        data = b"looks intact"
        with self.assertRaises(Conflict):
            await b.work.finish(fx.ID,row["attempt"],data,
                                dict(plate=1,size=len(data),sha256=hashlib.sha256(data).hexdigest()))
        self.assertFalse(b.work.get(fx.ID).get("result"))

    @unittest.skipUnless(os.getenv("LABTENDER_TEST_BAMBU_CLI") == "1", "requires Bambu Studio")
    async def test_real_split_slice_and_cold_preview(self):
        self.enterContext(patch("compute.resources", return_value=fx.METRICS))
        self.enterContext(patch("compute.POLL", 0.02))
        a,b,c = await self.start()
        for node in (a,b,c):
            self.addAsyncCleanup(node.room.plugins.close)
        async with self.hosts["b"].browser() as worker:
            enabled = await worker.post("/manage/plugins", json=slicer.ENABLE)
            self.assertEqual(enabled.status_code,200)
        await self.poll("abc")
        async def perform(ident):
            await a.work.tick()
            self.assertEqual(a.work.get(ident)["worker"], b.me)
            await b.work.tick()
            t = b.work.active[ident]
            await asyncio.wait_for(t.runner, 75)
            self.assertEqual(t.phase, "ready", t.message)
            await b.work.tick()
            self.assertEqual(c.work.get(ident)["status"], "done")
            await c.content.tick()
            return c.work.get(ident)["result"]["sha"]
        async with self.hosts["a"].browser() as user:
            first = await user.post(fx.URL + slicer.STL, headers=slicer.HEAD,content=slicer.cube())
            self.assertEqual(first.status_code,200,first.text)
            sha = await perform(fx.ID)
            uid = "d"*32
            url = fx.URL.replace(fx.ID, uid)
            options = dict(provider="bambu-studio",model="X2D",format="mesh",diameter="0.6",
                           plate="1",material="source",bed="smooth")
            headers = {"X-Labtender-Worker": a.log.active[b.me]["node"]}
            await self.poll("abc")
            job = await user.post(url,params=options,headers=headers,json=dict(sha256=sha))
            self.assertEqual(job.status_code,200,job.text)
            self.assertNotEqual(await perform(uid),sha)
        c.disconnect()
        c = membership.reboot(self,"c").center
        self.addAsyncCleanup(c.room.plugins.close)
        self.wire("c","c")
        self.assertFalse(c.work.scheduler.tasks)
        async with self.hosts["c"].browser() as viewer:
            for suffix in ("/preview", "/preview/paths", "/download"):
                result = await viewer.get(url+suffix)
                self.assertEqual(result.status_code,200,suffix)
                self.assertTrue(result.content)
                if suffix == "/download":
                    self.assertEqual(hashlib.sha256(result.content).hexdigest(), c.work.get(uid)["result"]["sha"])
        for node in (a,b,c):
            self.assertFalse(node.state.tasks)
            self.assertFalse(node.state.attempts)
