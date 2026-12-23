"""Actual queue API and dispatch code, fake transports and isolated storage."""
import asyncio
import io
import json
import time
from unittest.mock import patch

from fastapi import HTTPException

import jobs
from print_history import QueueConflict
from studio_plans import Conflict
from test_new_jobs import sliced
from test_studio_devices import StudioLab


def test_slice():
    return jobs.Archive(io.BytesIO(sliced()), "Fixture.gcode.3mf", 2)


def transfer(printer, obj, **kwargs):
    name = "Fixture-Rabcdef112233-" + obj.info["sha256"][:8] + ".gcode.3mf"
    return name, "file:///sdcard/" + name


class TaskLab(StudioLab):
    async def cut(self, count=2):
        a, b, c = await self.devices()
        self.obj = test_slice()
        for n in range(count):
            a.history.edit_queue("test", n, add=dict(record=None, task="Fixture", plate=2, seconds=1609),
                                 upload=self.obj)
        preview = await c.tasks.preview(self.key)
        order = [i["taskId"] for row in preview["sources"] for i in row["items"]]
        self.order = order
        result = await c.tasks.migrate(self.key, preview["snapshot"], order, True)
        self.assertEqual([row["taskId"] for row in result["items"]], order)
        self.assertEqual(len(set(order)), count)
        self.entries = [row["id"] for row in result["items"]]
        self.revision = result["revision"]
        self.assertGreater(self.revision, count)
        self.assertTrue(all(count < entry < 2**53 for entry in self.entries))
        self.assertEqual(len(result["planId"]), 64)
        for node in (a, b, c):
            await node.content.tick()
            self.assertEqual(node.tasks.board()["devices"][0]["items"], result["items"])
        self.enterContext(patch("reprint.transfer", transfer))
        return a, b, c

    async def prepare(self, c, entry=None):
        if entry is None:
            entry = self.entries[0]
        p = c.printers[0]
        p.updated = p.state_updated = time.time()
        prepared = await c.reprints.prepare(p.info["id"], record=None, entry=entry)
        self.assertTrue(prepared["token"], prepared["reasons"])
        token = prepared["token"]
        checked = await c.reprints.check_bed(token)
        return dict(token=token, slots=[0, 2], check=checked["check"])


class TestTasks(TaskLab):
    async def test_pre_migration_queue_handles_cannot_address_the_new_plan(self):
        a, b, c = await self.cut()
        current = a.history.queue_details("test")
        self.assertEqual(current["planId"], b.history.queue_details(b.printers[0].info["id"])["planId"])
        for revision, entry in [(1, 1), (2, 2), (2, self.entries[0]), (self.revision, 1)]:
            with self.assertRaises((Conflict, HTTPException, QueueConflict)):
                await a.reprints.edit_queue("test", revision, entry=entry)
        with self.assertRaises((Conflict, HTTPException, QueueConflict, LookupError)):
            await a.reprints.prepare("test", record=None, entry=1)
        self.assertEqual(current, a.history.queue_details("test"))
        self.assertFalse(c.state.attempts)

    async def test_cutover_and_competing_edits(self):
        a, b, c = await self.cut()
        bdev = b.printers[0].info["id"]
        self.assertEqual(a.history.queue_details("test"), b.history.queue_details(bdev))
        with self.assertRaises(QueueConflict):
            a.history.edit_queue("test", 2, entry=1)
        with self.assertRaises(QueueConflict):
            b.history.reserve_reprint(bdev)
        q = a.history.queue_details("test")
        self.assertEqual(len(q["items"]), 2)
        results = await asyncio.gather(
            a.reprints.edit_queue("test", q["revision"], entry=self.entries[0], position=1),
            b.reprints.edit_queue(bdev, q["revision"], entry=self.entries[0]), return_exceptions=True)
        self.assertEqual(len([x for x in results if isinstance(x, dict)]), 1, repr(results))
        await self.converge()
        self.assertEqual(a.history.queue_details("test"), b.history.queue_details(bdev))
        self.assertEqual(a.history.queue_details("test")["revision"], q["revision"]+1)
        self.assertEqual(a.history.studio_source("test")[1]["revision"], 2)
        self.assertEqual(b.history.queued_upload(bdev, self.entries[1]).info["sha256"], self.obj.info["sha256"])

    async def test_exact_receipt(self):
        a, b, c = await self.cut()
        p = b.printers[0]
        def answer(topic, raw, **kwargs):
            command = json.loads(raw)["print"]
            row = a.state.plans[self.key]["active"]
            self.assertEqual(row["state"], "uncertain")
            self.assertEqual(row["sequence"], command["sequence_id"])
            p.dispatch["status"] = "accepted"
            return p.client.publish.return_value
        p.client.publish.side_effect = answer
        body = await self.prepare(b)
        result = await b.reprints.start(**body)
        self.assertEqual(result["status"], "accepted", result)
        self.assertEqual(len(result["queue"]["items"]), 1)
        with self.assertRaises(HTTPException):
            await b.reprints.start(**body)
        self.assertEqual(c.state.tasks[self.order[0]]["status"], "accepted")
        p.client.publish.assert_called_once()
        a.printers[0].client.publish.assert_not_called()

    async def test_partition_hint_never_grants_execution(self):
        a, b, c = await self.cut()
        await a.barrier()
        async with self.hosts["a"].browser() as client:
            endpoint = "/manage/studio/tasks?window=40&background=0"
            live = (await client.get(endpoint)).json()
            self.assertFalse(live["readOnly"])
            self.assertEqual(live["jobCount"], 0)
            self.wire("a", "a")
            await self.poll("a")
            held = (await client.get(endpoint)).json()
            self.assertTrue(held["readOnly"])
            self.assertEqual(held["devices"], live["devices"])
            self.assertEqual(held["changed"], live["changed"])
            self.assertEqual(held["scope"], live["scope"])
            for k in "abc":
                self.wire(k)
            await self.poll()
            await self.converge()
            self.assertFalse((await client.get(endpoint)).json()["readOnly"])
        for parent in a, b:
            parent.printers[0].client.publish.assert_not_called()

    async def test_remove_sender_then_rotate_without_release_or_resend(self):
        a,b,c=await self.cut()
        origin = a.printers[0]
        origin.client.publish.side_effect = OSError("missing reply")
        result = await a.reprints.start(**await self.prepare(a))
        self.assertEqual(result["status"], "uncertain")
        claim = dict(b.state.plans[self.key]["active"])
        await b.revoke(a.me)
        self.assertFalse(b.devices.dynamic)
        self.actual["code"] = "Qa-11111"
        async with self.hosts["b"].browser() as client:
            res = await client.post("/manage/studio/rotate",json=dict(
                physical=self.key,revision=1,code=self.actual["code"]))
            self.assertEqual(res.status_code,200,res.text)
        await b.devices.tick()
        p = b.devices.dynamic[self.key]
        self.assertEqual(b.devices.verify(p), self.key)
        self.assertEqual(c.state.plans[self.key]["active"],claim)
        self.assertNotEqual(c.state.devices[self.key]["profile"], claim["profile"])
        with self.assertRaises(QueueConflict):
            await self.prepare(b)
        p.data.update(gcode_state="RUNNING", subtask_name="different")
        p.state_updated=time.time()
        await b.tasks.reconcile()
        self.assertEqual(c.state.plans[self.key]["active"], claim)
        p.data.update(subtask_name=claim["name"])
        p.state_updated=time.time()
        await b.tasks.reconcile()
        await b.tasks.reconcile()
        self.assertIsNone(c.state.plans[self.key]["active"])
        self.assertEqual([t["taskId"] for t in c.state.plans[self.key]["items"]],self.order[1:])
        self.assertEqual(c.state.tasks[self.order[0]]["status"], "started")
        p.client.publish.assert_not_called()
        origin.client.publish.assert_called_once()

    async def test_partition_and_unknown(self):
        a, b, c = await self.cut()
        first, second = await self.prepare(a), await self.prepare(b)
        self.wire("a", "a")
        self.wire("b", "bc")
        self.wire("c", "bc")
        with self.assertRaises((HTTPException, Conflict)):
            await a.reprints.start(**first)
        a.printers[0].client.publish.assert_not_called()
        p = b.printers[0]
        p.client.publish.side_effect = OSError("receipt lost")
        result = await b.reprints.start(**second)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(c.state.plans[self.key]["active"]["state"], "uncertain")
        for k in "abc":
            self.wire(k)
        await self.poll()
        await self.converge()
        self.assertEqual(a.state.plans[self.key]["active"]["state"], "uncertain")
        with self.assertRaises(QueueConflict):
            await self.prepare(a)
        p = a.printers[0]
        p.data.update(gcode_state="RUNNING", subtask_name="other-plate")
        p.state_updated = time.time()
        await a.tasks.reconcile()
        self.assertEqual(len(c.state.plans[self.key]["items"]), 2)
        p.data["subtask_name"] = a.state.plans[self.key]["active"]["name"]
        await a.tasks.reconcile()
        await a.tasks.reconcile()
        self.assertEqual(len(c.state.plans[self.key]["items"]), 1)
        self.assertEqual(c.state.tasks[self.order[0]]["status"], "started")
        b.printers[0].client.publish.assert_called_once()
        p.client.publish.assert_not_called()


class TestIntents(TaskLab):
    async def test_lost_upload_edit_reply_recovers_across_connections(self):
        a, b, c = await self.cut(0)
        raw = self.obj.buf.getvalue()
        async def upload():
            return (await a.reprints.stage_slice(self.primary, raw, "Fixture.gcode.3mf"))["upload"]
        op = "1"*32
        token = await upload()
        req = dict(device="test", revision=self.revision, op=op, upload=token, plate=2)
        path = "/manage/reprint/queue"
        async with self.hosts["a"].browser() as host:
            first = await host.post(path, json=req)
            self.assertEqual(first.status_code,200,first.text)
            self.assertNotIn(token, a.reprints.uploads.items)
            self.assertEqual((await host.post(path,json=req)).json(), first.json())
            self.assertEqual((await host.post(path,json=dict(req,plate=3))).status_code,409)
            self.assertEqual((await host.post(path,json=dict(req,op="broken"))).status_code,400)
            second = await host.post(path,json=dict(req, op="2"*32,revision=self.revision+1,upload=await upload()))
            self.assertEqual(second.status_code,200,second.text)
        async with self.hosts["b"].browser() as host:
            other = dict(req,device=b.printers[0].info["id"])
            self.assertEqual((await host.post(path,json=other)).json(), first.json())
        async with self.hosts["c"].browser() as host:
            url = "/manage/studio/operations/"+op+"?physical="
            reply = await host.get(url+self.key)
            self.assertEqual(reply.json()["queue"],first.json())
            self.assertEqual((await host.get(url+"0"*64)).status_code,404)
        for n in (a,b,c):
            self.assertEqual(len(n.state.tasks),2)
            self.assertEqual(n.state.plans[self.key]["revision"], self.revision+2)
            self.assertNotIn(token, json.dumps(list(n.vault.items("log"))))
