"""Loss between per-device legacy fences and the single queue decision."""
from unittest.mock import patch

import test_membership as membership
from studio_plans import Conflict
from test_studio_tasks import TaskLab, test_slice as fixture_slice


class InterruptedCutover(TaskLab):
    def isolate(self):
        self.wire("a", "a")
        for key in "bc":
            self.wire(key, "bc")

    async def interrupted(self):
        a, b, c = await self.devices()
        obj = fixture_slice()
        a.history.edit_queue("test", 0, add=dict(record=None, task="Queued", plate=2, seconds=1609), upload=obj)
        self.ref = await c.content.save(obj.buf.getvalue())
        before = await c.tasks.preview(self.key)
        self.order = [i["taskId"] for source in before["sources"] for i in source["items"]]
        self.token = before["snapshot"]
        self.assertEqual(len(self.order), 1)
        send = c.call

        async def fail_one(who, method, data, **kw):
            if who == b.me and method == "freeze":
                return None
            return await send(who, method, data, **kw)

        with patch.object(c, "call", fail_one), self.assertRaises(Conflict):
            await c.tasks.migrate(self.key, self.token, self.order, True)
        self.assertIn(self.key, a.tasks.guards)
        self.assertNotIn(self.key, b.tasks.guards)
        self.assertTrue(c.tasks.frozen_receipt(self.key, a.me)["frozen"])
        self.assertIsNone(c.tasks.frozen_receipt(self.key, b.me))
        self.assertNotIn(self.key, c.state.plans)
        return a, b, c

    async def test_cold_resume_with_fenced_source_permanently_absent(self):
        a, b, c = await self.interrupted()
        c.disconnect()
        c = membership.reboot(self, "c").center
        self.isolate()
        await self.poll("bc")
        await self.converge("bc")
        review = await c.tasks.preview(self.key)
        self.assertEqual(review["waiting"], [])
        self.assertEqual(review["snapshot"], self.token)
        first = await c.tasks.migrate(self.key, self.token, self.order, True)
        self.assertEqual([i["taskId"] for i in first["items"]], self.order)
        self.assertEqual(first, await c.tasks.migrate(self.key, self.token, self.order, True))
        self.assertTrue(b.vault.has(self.ref["sha"]))
        self.assertIn(a.me, c.state.frozen_sources[self.key])
        self.assertFalse(c.state.attempts)

    async def test_a_valid_fence_cannot_replace_missing_originals(self):
        a, b, c = await self.interrupted()
        self.isolate()
        for node in b, c:
            node.vault.discard(self.ref["sha"])
        with self.assertRaises(Conflict):
            await c.tasks.migrate(self.key, self.token, self.order, True)
        self.assertNotIn(self.key, c.state.plans)
        self.assertFalse(c.state.attempts)

    async def test_independent_receiver_can_finish_without_the_old_writers_signature_again(self):
        a, b, c = await self.interrupted()
        self.assertEqual(b.tasks.frozen_receipt(self.key, a.me), c.tasks.frozen_receipt(self.key, a.me))
        b.vault.discard(self.ref["sha"])
        b.disconnect()
        b = membership.reboot(self, "b").center
        self.isolate()
        await self.poll("bc")
        await self.converge("bc")
        self.assertEqual((await b.tasks.preview(self.key))["snapshot"], self.token)
        result = await b.tasks.migrate(self.key, self.token, self.order, True)
        self.assertEqual([i["taskId"] for i in result["items"]], self.order)
        self.assertFalse(b.state.attempts)

    async def test_unrelated_objects_are_not_readable_by_freeze_repair(self):
        from studio_tasks import snapshot
        a, b, c = await self.interrupted()
        row = c.tasks.frozen_receipt(self.key, a.me)
        ref = await c.content.save(b"private uncommitted data")
        body = dict(source=a.me, physical=self.key, epoch=row["epoch"], snapshot=snapshot(row), ref=ref)
        with self.assertRaises(Conflict):
            await c.tasks.receive(b.me, "restore-frozen", body)
        self.assertFalse(b.vault.has(ref["sha"]))

    async def test_reads_unconfirmed_and_stale_receipts_never_count_as_fences(self):
        a, _, c = await self.devices()
        read = await a.tasks.inventory(self.key)
        self.isolate()
        for row in [read, dict(read, frozen=True), dict(read, epoch=c.state.epoch - 1),
                    dict(read, membership="0" * 64)]:
            c.vault.put("queue-freeze", self.key + "/" + a.me, row)
            review = await c.tasks.preview(self.key)
            self.assertIsNone(review["snapshot"])
            self.assertTrue(review["waiting"])
        self.assertNotIn(self.key, c.state.plans)
        self.assertNotIn(self.key, a.tasks.guards)
