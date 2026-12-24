"""Crash boundaries use isolated MQTT mocks and real signed decisions."""
import json
import time
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from printers import Printer
from studio_plans import Conflict
from test_studio_tasks import TaskLab
from test_studio_safety import Crash


class TestDispatchFaults(TaskLab):
    async def test_rollback_cannot_extend_local_execution_or_publish_anything(self):
        a, b, _ = await self.cut()
        token = (await self.prepare(a))["token"]
        ticket = a.reprints.tickets[token]
        sender = a.tasks.dispatch(ticket)
        await sender.reserve(self.obj, ticket.plan, [0, 2])
        sender.ensure_peers()
        item = b.state.plans[self.key]["active"]
        with patch("time.time", return_value=sender.created-1), self.assertRaises(HTTPException):
            sender.ensure_peers()
        sender.started -= item["expires"] - sender.created + 1
        with self.assertRaises(HTTPException):
            await sender.consume(dict(sequence_id="117", subtask_name="expired"))
        self.assertEqual(item["state"], "claimed")
        self.assertFalse(sender.consumed)
        a.printers[0].client.publish.assert_not_called()
        await sender.close()

    async def test_slow_recording_refreshes_only_telemetry_before_final_barrier(self):
        a, b, c = await self.cut()
        original, p = a.history.note_send, a.printers[0]
        def slow(*args, **kwargs):
            result = original(*args, **kwargs)
            p.state_updated = time.time() - 7
            return result
        def report():
            p.state_updated = p.updated = time.time()
            p.state_tick = p.updated_tick = time.monotonic()
        with patch.object(a.history, "note_send", side_effect=slow), \
                patch.object(p, "refresh", create=True, side_effect=report) as read, \
                patch.object(a.reprints, "observe", return_value="uncertain"):
            result = await a.reprints.start(**await self.prepare(a))
        read.assert_called_once()
        p.client.publish.assert_called_once()
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(len(b.state.plans[self.key]["items"]), 2)
        self.assertEqual(c.state.plans[self.key]["active"]["state"], "uncertain")

    async def test_expired_unspent_permit_can_be_withdrawn_but_a_spent_one_cannot(self):
        a, b, c = await self.cut()
        token = (await self.prepare(a))["token"]
        ticket = a.reprints.tickets[token]
        sender = a.tasks.dispatch(ticket)
        await sender.reserve(self.obj, ticket.plan, [0, 2])
        item = b.state.plans[self.key]["active"]
        args = dict(physical=self.key, attempt=item["attempt"], revision=item["revision"])
        with self.assertRaises(Conflict):
            await b.submit("withdraw", args)
        with patch("time.time", return_value=item["expires"] + 1):
            await b.submit("withdraw", args)
        with self.assertRaises(HTTPException):
            await sender.consume(dict(sequence_id="117", subtask_name="retired"))
        p = b.printers[0]
        p.client.publish.side_effect = OSError()
        result = await b.reprints.start(**await self.prepare(b))
        self.assertEqual(result["status"], "uncertain")
        plan = c.state.plans[self.key]
        with patch("time.time", return_value=time.time()+7200):
            with self.assertRaises(Conflict):
                await c.submit("withdraw", dict(physical=self.key, attempt=plan["active"]["attempt"],
                                                revision=plan["revision"]))
        self.assertEqual(len(plan["items"]), 2)
        self.assertEqual(p.client.publish.call_count, 1)

    async def test_before_publish_after_local_write_and_quorum_lost_no_effect(self):
        a, b, c = await self.cut()
        original = a.history.note_send

        def partition(*args, **options):
            result = original(*args, **options)
            self.wire("a", "a")
            return result

        with patch.object(a.history, "note_send", side_effect=partition):
            with self.assertRaises((Conflict, HTTPException)):
                await a.reprints.start(**await self.prepare(a))
        a.printers[0].client.publish.assert_not_called()
        for other in (b, c):
            self.assertEqual(other.state.plans[self.key]["active"]["state"], "uncertain")
            self.assertEqual(len(other.state.plans[self.key]["items"]), 2)
            await other.tasks.reconcile()
        b.printers[0].client.publish.assert_not_called()

    async def test_wrong_file_expired_check_and_missing_personal_confirmation(self):
        a, b, c = await self.cut()
        args = await self.prepare(a)
        async with self.hosts["a"].browser() as browser:
            for case in ({"cleared": False}, {"confirmed": False}):
                req = dict(args, cleared=True, confirmed=True) | case
                self.assertEqual((await browser.post("/manage/reprint/start", json=req)).status_code, 400)
        a.reprints.tickets[args["token"]].expires = 0
        with self.assertRaises(HTTPException):
            await a.reprints.start(**args)
        args = await self.prepare(a)
        obj = self.obj
        obj.info["sha256"] = "3"*64
        with patch.object(a.reprints, "read_plate", return_value=(obj, {})):
            with self.assertRaises(HTTPException):
                await a.reprints.start(**args)
        self.assertFalse(a.state.attempts)
        a.printers[0].client.publish.assert_not_called()

    async def test_control_noop_and_unrelated_telemetry_cannot_ack(self):
        a, b, c = await self.cut()
        p = b.printers[0]
        p.switch_next = {}
        p.data["lights_report"] = [dict(node="chamber_light", mode="on")]
        p.studio_observed = dict(light=time.time())
        p._field_ticks = dict(light=time.monotonic())
        async def control(on):
            return await b.tasks.control(p, "light", (on,), Printer.set_chamber_light)

        with self.assertRaises(Conflict):
            await control(True)
        p.switch_next["light"] = time.monotonic() + 2
        with self.assertRaises(Conflict):
            await control(False)
        p.switch_next.clear()
        p.studio_observed["light"] -= 100
        with self.assertRaises(Conflict):
            await control(False)
        self.assertFalse(a.state.attempts)
        p.studio_observed["light"] = time.time()
        p._field_ticks["light"] -= 46
        with self.assertRaises(Conflict):
            await control(False)
        self.assertFalse(a.state.attempts)
        p._field_ticks["light"] = time.monotonic()
        self.assertTrue(await control(False))
        sent = json.loads(p.client.publish.call_args.args[1])["system"]
        plan = c.state.plans[self.key]
        self.assertEqual(sent["sequence_id"], plan["active"]["sequence"])
        p.data["lights_report"][0]["mode"] = "off"
        p.updated = p.state_updated = time.time()
        await b.tasks.reconcile()
        self.assertTrue(c.state.plans[self.key]["active"])
        p.studio_observed["light"] = time.time()
        p._field_ticks["light"] = time.monotonic()
        await b.tasks.reconcile()
        self.assertIsNone(c.state.plans[self.key]["active"])
        p.client.publish.assert_called_once()

    async def test_crash_after_publish_missing_receipt(self):
        await self.boundary("published")

    async def test_crash_after_receipt_before_commit(self):
        await self.boundary("observed")

    async def test_crash_after_accounting_no_duplicate_removal(self):
        await self.boundary("committed")

    async def boundary(self, fault):
        a, b, c = await self.cut()
        p = a.printers[0]
        original = a.tasks.receipt

        def publish(topic, raw, **kw):
            cmd = json.loads(raw)["print"]
            def report(**fields):
                value = dict(command="project_file", sequence_id=cmd["sequence_id"], result="success") | fields
                p.receive(None, None, SimpleNamespace(payload=json.dumps(dict(print=value))))
            # The client can receive synchronously. Delivery in observe() runs
            # outside the printer lock, as the real callback thread does.
            self.report = report
            return SimpleNamespace(rc=0)

        async def observe(printer, receipt, name):
            if fault == "published":
                raise Crash()
            self.report(file="another-job.gcode.3mf")
            self.assertEqual(receipt["status"], "sent")
            self.report(sequence_id="wrong")
            self.assertEqual(receipt["status"], "sent")
            self.report(subtask_name=name)
            self.assertEqual(receipt["status"], "accepted")
            if fault == "observed":
                raise Crash()
            return "accepted"

        async def done(*args):
            await original(*args)
            raise Crash()

        p.client.publish.side_effect = publish
        with patch.object(a.reprints, "observe", observe), patch.object(a.tasks, "receipt", done):
            with self.assertRaises(Crash):
                await a.reprints.start(**await self.prepare(a))
        self.wire("a", "a")
        for k in "bc":
            self.wire(k, "bc")
        await self.poll("bc")
        plan = c.state.plans[self.key]
        self.assertEqual(len(plan["items"]), 1 if fault == "committed" else 2)
        if fault != "committed":
            self.assertEqual(plan["active"]["state"], "uncertain")
            survivor = b.printers[0]
            survivor.data.update(gcode_state="RUNNING", subtask_name=plan["active"]["name"])
            survivor.updated = survivor.state_updated = time.time()
            await b.tasks.reconcile()
        for _ in range(2):
            await b.tasks.reconcile()
        self.assertEqual([r["taskId"] for r in c.state.plans[self.key]["items"]], [self.order[1]])
        self.assertTrue(b.history.reprint_pending(b.printers[0].info["id"]))
        self.assertIsNone(c.state.plans[self.key]["active"])
        p.client.publish.assert_called_once()
        b.printers[0].client.publish.assert_not_called()
