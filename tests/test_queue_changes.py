"""MCP service -> real management API -> isolated SQLite. No printer I/O."""
import asyncio
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI, Request

from admin import management
from agent_mcp.api import Dashboard, JobError
from agent_mcp.service import Service
from agent_mcp.schemas import CHANGES
from agent_mcp.uploads import Uploads, Upload
from print_history import History
from test_new_jobs import sliced
from test_reprint import fake_printer, archive, populate


class Commands(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.history = History(self.root / "queue.db")
        self.addCleanup(lambda: self.history.db and self.history.db.close())
        self.devices = {"test": fake_printer(), "second":fake_printer(), "dual":fake_printer("X2D")}
        for device, printer in self.devices.items():
            printer.info.update(id=device, kind="3d")
            printer.data["gcode_state"] = "RUNNING"
            printer.data["subtask_name"] = "must-stay-active"
        admin = self.admin = management({"devices": [], "lan":"192.0.2.0/24"},
                                       list(self.devices.values()), self.root, 8081, history=self.history)
        self.history.connection()
        public = FastAPI()
        @public.get("/api/v1/devices/{device}")
        async def device(device: str):
            return {**self.devices[device].info, "printQueue": self.history.queue_details(device)}
        @public.get("/api/v1/access")
        async def access():
            return {"manage": True}
        request = Request(dict(type="http", server=("127.0.0.1",8081), client=("127.0.0.1",4444),
                               headers=[(b"host", b"127.0.0.1:8081")]))
        self.api = Dashboard(public,admin,request)
        self.s = Service(self.api, "queue", Uploads())
        self.addAsyncCleanup(self.s.close)

    async def asyncTearDown(self):
        for printer in self.devices.values():
            printer.client.publish.assert_not_called()
            self.assertEqual(printer.data["subtask_name"], "must-stay-active")
        self.assertFalse(self.admin.state.reprints.busy)

    async def call(self, name, device="test", **args):
        return (await self.s.call(name, dict(device=device, **args), None))["structuredContent"]

    async def plan(self, n=1, device="test"):
        data = sliced(header="; Test " + str(n))
        sha = hashlib.sha256(data).hexdigest()
        key = "t"*32
        self.s.uploads.pending[self.s] = (key, Upload(device, "part.gcode.3mf", data, sha))
        plan = await self.call("prepare_job", device, upload_id=key, plate=2)
        self.assertTrue(plan["canQueue"])
        self.assertFalse(plan["canStart"])
        self.assertEqual(plan["sha256"], sha)
        return plan

    async def add(self, n=1, device="test"):
        plan = await self.plan(n, device)
        args = {"plan_id":plan["plan_id"]}
        result = (await self.s.call("enqueue_job", args, None))["structuredContent"]
        return result["entry"],plan["sha256"]

    def queue(self, device="test"):
        return self.history.queue_details(device)

    async def test_rights_revision_full_order_then_remove_exact_id(self):
        for mode in ("read","queue","print"):
            s = Service(self.api, mode, Uploads())
            names = {tool["name"] for tool in s.tools()}
            self.assertEqual(names.intersection(CHANGES), set() if mode == "read" else set(CHANGES))
            if mode == "read":
                with self.assertRaises(JobError):
                    await s.call("remove_queue_item",dict(device="test",revision=0,entry=2),None)
        for i in range(3):
            await self.add(i)
        for entries in ([2,2,3], [1,3], [1,2,4], [True,2,3], []):
            with self.assertRaises(JobError):
                await self.call("reorder_queue", revision=3, entries=entries)
        order = await self.call("reorder_queue", revision=3, entries=[3,1,2])
        self.assertEqual([i["id"] for i in order["queue"]["items"]],[3,1,2])
        self.assertEqual(order["queue"], self.queue())
        with self.assertRaises(JobError):
            await self.call("remove_queue_item", revision=3, entry=3)
        remove = await self.call("remove_queue_item", revision=4, entry=1)
        self.assertEqual([i["id"] for i in remove["queue"]["items"]],[3,2])
        with self.assertRaises(JobError):
            await self.call("remove_queue_item", revision=4, entry=1)
        self.assertEqual(remove["queue"],self.queue())
        self.assertEqual(self.history.connection().execute("SELECT count(*) FROM queued_uploads").fetchone()[0],2)

    async def test_replace_middle_fresh_id_and_digest_does_not_reuse_an_approval(self):
        for n in range(3):
            await self.add(n)
        plan = await self.plan(4)
        key = dict(revision=3, entry=2, plan_id=plan["plan_id"])
        for device in ["second", "dual"]:
            with self.assertRaises(JobError):
                await self.call("replace_queue_item", device, **key)
        reply = await self.call("replace_queue_item", **key)
        self.assertEqual(reply["position"],2)
        self.assertEqual(reply["sha256"],plan["sha256"])
        self.assertEqual(reply["plate"],2)
        self.assertEqual([v["id"] for v in reply["queue"]["items"]],[1,4,3])
        self.assertEqual(self.history.queued_upload("test",4).info["sha256"],plan["sha256"])
        self.assertEqual(reply["queue"], self.queue())
        for fn in ("replace_queue_item", "enqueue_job", "start_job"):
            with self.assertRaises(JobError):
                await self.s.call(fn, dict(device="test", **key) if fn=="replace_queue_item" else
                                  dict(plan_id=key["plan_id"]), None)
        self.assertEqual(self.queue()["revision"],4)

    async def test_reject_stale_media_corrupt_digest_and_review_holds(self):
        entry, _ = await self.add()
        old = self.queue()
        for field, val in (("plate",1), ("sha256","0"*64)):
            plan = await self.plan(3)
            p = self.s.jobs.plans[plan["plan_id"]]
            if field == "plate":
                p.details["plate"] = val
            else:
                p.digest = val
            with self.assertRaises(JobError):
                await self.call("replace_queue_item", entry=entry, revision=1, plan_id=plan["plan_id"])
            self.assertEqual(old,self.queue())
        self.assertTrue(self.history.reserve_reprint("test",entry,None))
        with self.assertRaises(JobError):
            await self.call("remove_queue_item", entry=entry, revision=2)
        self.assertTrue(self.queue()["items"][0]["review"])

    async def test_move_double_revision_mismatch_incompatible_destination_then_success_once(self):
        entry, digest = await self.add()
        await self.add(2, "second")
        before = self.queue()
        args = dict(entry=entry, revision=1, target_device="second", target_revision=1)
        for wrong in (dict(target_device="test"), dict(target_device="dual", target_revision=0),
                      dict(target_revision=0),dict(revision=2)):
            with self.assertRaises(JobError):
                await self.call("move_queue_item", **(args | wrong))
            self.assertEqual(before,self.queue())
        printer = self.devices["second"]
        with patch.dict(printer.data, nozzle_diameter="0.2"):
            with self.assertRaisesRegex(JobError,"喷嘴"):
                await self.call("move_queue_item", **args)
        with patch.object(printer, "updated", time.time()-100):
            with self.assertRaisesRegex(JobError,"喷嘴"):
                await self.call("move_queue_item", **args)
        results = await asyncio.gather(*(self.call("move_queue_item",**args) for _ in range(2)),return_exceptions=True)
        self.assertEqual(sum(isinstance(x,JobError) for x in results),1,results)
        reply = next(x for x in results if isinstance(x,dict))
        self.assertEqual(reply["targetQueue"],self.queue("second"))
        self.assertEqual(reply["queue"],self.queue())
        self.assertEqual(reply["newEntry"],2)
        self.assertEqual(reply["targetQueue"]["items"][1]["sha256"],digest)
        self.assertEqual(reply["queue"]["items"],[])
        with self.assertRaises(JobError):
            await self.call("move_queue_item",**args)
        self.assertEqual(len(self.queue("second")["items"]),2)

    async def test_last_write_failure_rolls_back_both_queues_and_original_bytes(self):
        entry, digest = await self.add()
        raw = self.history.queued_upload("test",entry).buf.getvalue()
        before = self.queue()
        db = self.history.connection()
        db.execute("""CREATE TEMP TRIGGER fail_final_write BEFORE INSERT ON print_queues
                      WHEN NEW.device='test' BEGIN SELECT RAISE(ABORT, 'simulated disk fault'); END""")
        with self.assertRaises(JobError):
            await self.call("move_queue_item", entry=entry, revision=1, target_device="second", target_revision=0)
        new = await self.plan(10)
        with self.assertRaises(JobError):
            await self.call("replace_queue_item", entry=entry, revision=1, plan_id=new["plan_id"])
        self.assertEqual(self.queue(),before)
        self.assertEqual(self.queue("second"),dict(revision=0,items=[]))
        self.assertEqual(self.history.queued_upload("test",entry).buf.getvalue(),raw)
        self.assertEqual(db.execute("SELECT sha FROM queued_uploads").fetchall()[0][0],digest)
        self.assertEqual(db.execute("SELECT count(*) FROM queued_file_info").fetchone()[0],1)

    async def test_move_history_to_self_contained_upload_keeps_archive(self):
        from jobs import Archive
        import io
        raw = sliced()
        populate(self.history, Archive(io.BytesIO(raw),"fixture.gcode.3mf",2))
        plan = await self.call("prepare_job", record=1)
        self.assertEqual(plan["sha256"],hashlib.sha256(raw).hexdigest())
        await self.s.call("enqueue_job", {"plan_id":plan["plan_id"]},None)
        await self.call("move_queue_item", entry=1, revision=1, target_device="second", target_revision=0)
        self.assertEqual(self.history.archived(1).buf.getvalue(),raw)
        self.assertIsNone(self.queue("second")["items"][0]["record"])
        self.assertEqual(self.history.queued_upload("second",1).buf.getvalue(),raw)

    async def test_lost_move_acknowledgement_only_requires_readback(self):
        entry,digest = await self.add()
        change = dict(entry=entry, revision=1,target_device="second", target_revision=0)
        post = self.api.post
        async def lost(*args, **kwargs):
            await post(*args, **kwargs)
            raise JobError("reply lost")
        with patch.object(self.api, "post", lost):
            with self.assertRaisesRegex(JobError,"get_job_status"):
                await self.call("move_queue_item", **change)
        a = await self.call("get_job_status")
        b = await self.call("get_job_status","second")
        self.assertEqual(a["printQueue"]["items"],[])
        self.assertEqual(b["printQueue"]["items"][0]["sha256"],digest)
        with self.assertRaises(JobError):
            await self.call("move_queue_item",**change)
        self.assertEqual(len(self.queue("second")["items"]),1)
