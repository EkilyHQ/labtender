"""Old database and signer are permanently absent. All transports are fixtures."""
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import photo_print
import studio_members as sm
import studio_migration
import studio_plans
import studio_queue_view
from studio_tasks import snapshot
from photo import Photo
from shared_devices import fingerprint
from test_new_jobs import jpeg
from test_studio_devices import hardware, virtual
from test_studio_tasks import TaskLab, test_slice as example_slice
import test_membership


class TestOrphan(TaskLab):
    async def asyncSetUp(self):
        self.enterContext(patch("studio_devices.ipp_hosts", return_value={}))
        self.enterContext(patch("studio_devices.Announcements.read", return_value={}))
        await super().asyncSetUp()

    async def lose(self, a, b, c):
        # Even a definite transport failure never authorizes takeover.
        self.wire("a", "a")
        for name in "bc":
            self.wire(name, "bc")
        self.assertIsNone((await c.tasks.preview(self.key))["snapshot"])
        await c.revoke(a.me)
        test_membership.remove(c.room, a.room)
        await self.poll("bc")
        await self.converge("bc")
        self.assertIsNone(c.peer(a.me))
        self.assertTrue(c.state.devices[self.key]["rotate"])

    @staticmethod
    def report(c, key):
        return next(d for d in studio_migration.report(c)["devices"] if d["physical"] == key)

    async def signed_empty_cutover(self, b, c, key):
        # Exercise the voter independently of preview. Reuse the original
        # wire layout and authentic signatures from both isolated machines.
        rows = []
        for node in (b, c):
            receipt = await node.tasks.inventory(key)
            rows.append(await node.tasks.inventory(key, snapshot(receipt)))
        data = c.tasks.cutover_data(key, [], rows)
        def command(recovery):
            return sm.signed(c.channel.signer, studio_plans.COMMAND, dict(group=c.log.group, by=c.me,
                membership=c.log.version, epoch=c.state.epoch, op="f" * 32, kind="migrate",
                at=int(time.time()), data=dict(recovery=data) if recovery else data))
        return command(False), command(True)

    async def test_history_duplicates_repair_order_and_cold_open(self):
        a, b, c = await self.devices()
        for revision in range(2):
            a.history.edit_queue("test", revision, add=dict(record=1, task="Fixture", plate=2, seconds=1609))
        a.history.edit_queue("test", 2, entry=2, position=0)
        await a.catalog.tick()
        old = studio_queue_view.inventory_record(c.state, a.me, self.key)
        gen = old["value"]["queue"]["generation"]
        order = [sm.digest([c.log.group, a.me, gen, self.key, "test", i]) for i in (2, 1)]
        sha = old["files"][0]["sha"]
        await b.content.tick()
        self.assertTrue(b.vault.has(sha))
        await self.lose(a, b, c)
        c.vault.discard(sha)
        c.content.checked.discard(sha)
        view = await c.tasks.preview(self.key)
        self.assertTrue(view["snapshot"], view)
        self.assertEqual([t["taskId"] for r in view["sources"] for t in r["items"]], order)
        self.assertTrue(c.vault.has(sha))
        with self.assertRaises(ValueError):
            await c.tasks.migrate(self.key, view["snapshot"], order[::-1], True)
        self.assertFalse(c.tasks.guards)
        result = await c.tasks.migrate(self.key, view["snapshot"], order, True)
        self.assertEqual([r["taskId"] for r in result["items"]], order)
        b.disconnect()
        b = test_membership.reboot(self, "b").center
        self.wire("b", "b")
        plan = b.state.plans[self.key]
        self.assertTrue(b.state.recovery_protocol)
        self.assertEqual([r["taskId"] for r in plan["items"]], order)
        for i, uid in zip((2, 1), order):
            self.assertEqual(plan["mapping"][uid], [a.me, gen, "test", i, 3])
            self.assertEqual(b.state.tasks[uid]["history"], [a.me, gen, 1])
            self.assertEqual(b.state.tasks[uid]["file"]["sha"], sha)
        self.assertTrue(b.state.devices[self.key]["rotate"])
        self.assertFalse(b.state.attempts)
        self.assertIsNone(b.peer(a.me))
        self.primary.client.publish.assert_not_called()

    async def test_verified_rotation_then_takeover_without_a_new_source_signature(self):
        a, b, c = await self.devices()
        obj = example_slice()
        a.history.edit_queue("test", 0, add=dict(record=None, task="A", plate=2, seconds=35), upload=obj)
        await a.catalog.tick()
        await b.content.tick()
        await self.lose(a, b, c)
        self.actual.update(host="192.168.30.51", code="Qa-00006")
        b.devices.announcements.read.return_value = {self.row["serial"]: {self.actual["host"]}}
        self.enterContext(patch.object(c.devices, "allowed", return_value=None))
        request = dict(physical=self.key, revision=1, code=self.actual["code"])
        async with self.hosts["c"].browser() as browser:
            response = await browser.post("/manage/studio/rotate", json=request)
            self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(c.state.devices[self.key]["rotate"])
        view = await c.tasks.preview(self.key)
        order = [i["taskId"] for r in view["sources"] for i in r["items"]]
        self.assertEqual(len(order), 1)
        result = await c.tasks.migrate(self.key, view["snapshot"], order, True)
        self.assertEqual([t["taskId"] for t in result["items"]], order)
        # The old disk comes back with its original keys and pre-cutover
        # database. It has no vote, no route and no right to publish.
        a.disconnect()
        test_membership.reboot(self, "a")
        await self.poll("abc")
        await self.converge("bc")
        for n in b, c:
            self.assertFalse(n.peer(a.me))
            self.assertNotIn(a.me, n.state.voters)
            self.assertEqual([r["taskId"] for r in n.state.plans[self.key]["items"]], order)
            self.assertEqual(await n.content.read(obj.info["sha256"]), obj.buf.getvalue())
            self.assertFalse(n.state.attempts)

    async def test_incomplete_page_cannot_certify_an_empty_queue_or_accept_forged_omission(self):
        a, b, c = await self.devices()
        await a.catalog.tick()
        uid, page = next((k, v) for k, v in a.state.coverage.items() if v["source"] == a.me)
        coverage = {k: v for k, v in page.items() if k != "source"}
        await a.submit("catalog", dict(stream=uid, revision=a.state.revisions[uid], changes=[],
                                       coverage=dict(coverage, complete=False)))
        await self.lose(a, b, c)
        view = await c.tasks.preview(self.key)
        self.assertFalse(view["snapshot"])
        self.assertTrue(any(dict(kind="incomplete") in r["pending"] for r in view["sources"]))
        self.assertEqual(self.report(c, self.key)["legacy"]["incomplete"], 1)
        self.assertFalse(studio_queue_view.departed(c.state, self.key, strict=False))
        self.assertFalse(c.tasks.guards)
        old, new = await self.signed_empty_cutover(b, c, self.key)
        for cmd in (old, new):
            with self.assertRaises(ValueError):
                c.state.transition(cmd, c.log, live=True)
        with self.assertRaises(ValueError):
            c.state.transition(new, c.log, live=False)
        replay, _ = c.state.transition(old, c.log, live=False)
        self.assertTrue(replay.plans[self.key]["migrated"])

    async def test_certified_history_reference_is_required_even_when_slice_survives(self):
        a, b, c = await self.devices()
        a.history.edit_queue("test", 0, add=dict(record=1, task="Fixture", plate=2, seconds=1609))
        changes = a.catalog.changes
        def without_events(*args):
            return [r for r in changes(*args) if r["type"] != "history"]
        with patch.object(a.catalog, "changes", without_events):
            await a.catalog.tick()
        await c.content.tick()
        await self.lose(a, b, c)
        preview = await c.tasks.preview(self.key)
        self.assertFalse(preview["snapshot"])
        self.assertIn(dict(kind="history", record=1, entry=1), [e for r in preview["sources"] for e in r["pending"]])
        self.assertFalse(any(r["missing"] for r in preview["sources"]))

    async def test_newer_stop_receipt_vetoes_old_signed_empty_observation(self):
        a, b, c = await self.devices()
        await a.catalog.tick()
        a.history.edit_queue("test", 0, add=dict(record=None, task="added", plate=2, seconds=10), upload=example_slice())
        scanned = await a.tasks.inventory(self.key)
        proof = await a.tasks.inventory(self.key, snapshot(scanned))
        await self.lose(a, b, c)
        self.assertFalse(studio_queue_view.freeze_conflict(c.state, self.key, a.me, dict(proof, revision=9)))
        self.assertTrue(studio_queue_view.freeze_conflict(c.state, self.key, a.me, proof))
        c.vault.put("queue-freeze", self.key + "/" + a.me, proof)
        preview = await c.tasks.preview(self.key)
        self.assertFalse(preview["snapshot"])
        self.assertIn(dict(kind="freeze-conflict"), [e for r in preview["sources"] for e in r["pending"]])
        self.assertFalse(c.tasks.guards or c.state.attempts)

    async def test_matching_frozen_receipt_preserves_history_and_upload_bindings(self):
        a, b, c = await self.devices()
        a.history.edit_queue("test", 0, add=dict(record=1, task="Fixture", plate=2, seconds=1609))
        a.history.edit_queue("test", 1, add=dict(record=None, task="Fixture", plate=2, seconds=14),
                             upload=example_slice())
        await a.catalog.tick()
        scanned = await a.tasks.inventory(self.key)
        proof = await a.tasks.inventory(self.key, snapshot(scanned))
        await self.lose(a, b, c)
        self.assertFalse(studio_queue_view.freeze_conflict(c.state, self.key, a.me, proof))
        c.vault.put("queue-freeze", self.key + "/" + a.me, proof)
        view = await c.tasks.preview(self.key)
        self.assertTrue(view["snapshot"])
        self.assertEqual([t["taskId"] for r in view["sources"] for t in r["items"]],
                         [r["taskId"] for r in proof["items"]])

    async def test_existing_majority_must_verify_feature_before_freezing_any_survivors(self):
        a, b, c = await self.devices()
        await a.catalog.tick()
        await self.lose(a, b, c)
        view = await c.tasks.preview(self.key)
        self.assertTrue(view["snapshot"])
        with patch.object(c, "qualified_voters", return_value={c.me}):
            with self.assertRaises(ValueError):
                await c.tasks.migrate(self.key, view["snapshot"], [], True)
        self.assertFalse(c.tasks.guards or b.tasks.guards)

    async def test_one_surviving_copy_never_freezes_healthy_writers(self):
        a, b, c = await self.devices()
        a.history.edit_queue("test", 0, add=dict(record=1, task="Fixture", plate=2, seconds=1609))
        await a.catalog.tick()
        await c.content.tick()
        await self.lose(a, b, c)
        view = await c.tasks.preview(self.key)
        order = [i["taskId"] for r in view["sources"] for i in r["items"]]
        self.assertTrue(view["snapshot"])
        with patch.object(c.content, "protect", return_value={c.me}):
            with self.assertRaises(ValueError):
                await c.tasks.migrate(self.key, view["snapshot"], order, True)
        self.assertFalse(c.tasks.guards or b.tasks.guards)
        self.assertFalse(c.state.attempts)

    async def test_missing_original_not_recovered_by_filename_or_replaced_with_empty(self):
        a, b, c = await self.devices()
        obj = example_slice()
        a.history.edit_queue("test", 0, add=dict(record=None, task="Fixture", plate=2, seconds=16), upload=obj)
        await a.catalog.tick()
        sha = obj.info["sha256"]
        await self.lose(a, b, c)
        for node in (b, c):
            node.vault.discard(sha)
            node.content.checked.discard(sha)
        view = await c.tasks.preview(self.key)
        missing, = (item for r in view["sources"] for item in r["missing"])
        self.assertEqual(missing["sha"], sha)
        self.assertFalse(view["snapshot"])
        self.assertIn(missing["taskId"], self.report(c, self.key)["taskIds"])
        self.assertFalse(c.tasks.guards or c.state.attempts)
        # An original recovered out of band still has to match the old
        # digest, size and plate. No dispatch is implied by recovery.
        await b.content.save(obj.buf.getvalue())
        self.assertTrue((await c.tasks.preview(self.key))["snapshot"])
        self.assertFalse(c.tasks.guards or c.state.attempts)

    async def test_one_dispatch_in_flight_does_not_fence_another_printer(self):
        a, b, c = await self.devices()
        another = hardware("other", "ISOLATED02", "192.168.30.13")
        a.config["devices"].append(another)
        a.printers.append(virtual(another))
        await a.devices.tick()
        other = fingerprint(another)
        self.assertIn(other, a.state.devices)
        with patch.dict(a.reprints.dispatching, test=SimpleNamespace(digest="e"*64, entry=None)):
            await a.catalog.tick()
        await self.lose(a, b, c)
        self.assertFalse((await c.tasks.preview(self.key))["snapshot"])
        preview = await c.tasks.preview(other)
        self.assertTrue(preview["snapshot"], preview)
        await c.tasks.migrate(other, preview["snapshot"], [], True)
        self.assertTrue(c.state.plans[other]["migrated"])
        self.assertNotIn(self.key, c.tasks.guards)
        self.assertTrue(c.state.devices[other]["rotate"])
        self.assertFalse(c.state.attempts)

    async def test_uncertain_send_on_a_previous_connection_only_blocks_its_printer(self):
        a, b, c = await self.devices()
        another = hardware("other", "ISOLATED02", "192.168.30.13")
        a.config["devices"].append(another)
        a.printers.append(virtual(another))
        await a.devices.tick()
        other = fingerprint(another)
        alias = "studio_" + self.key[:32]
        self.assertTrue(a.history.note_send(alias, digest="d"*64, task="previous"))
        self.assertFalse((await c.tasks.preview(self.key))["snapshot"])
        self.assertTrue((await c.tasks.preview(other))["snapshot"])
        await a.catalog.tick()
        await self.lose(a, b, c)
        affected = await c.tasks.preview(self.key)
        self.assertFalse(affected["snapshot"])
        receipt, = [p for r in affected["sources"] for p in r["pending"] if p["kind"] == "sent"]
        self.assertEqual((receipt["sourceDevice"], receipt["sha"]), (alias, "d"*64))
        self.assertTrue((await c.tasks.preview(other))["snapshot"])

    async def test_retargeted_slice_cannot_rebind_an_archived_identity(self):
        a, b, c = await self.devices()
        obj = example_slice()
        a.history.edit_queue("test", 0, add=dict(record=None, task="Part", plate=2, seconds=14), upload=obj)
        await a.catalog.tick()
        await c.content.tick()
        source = a.history.studio_source
        def changed(device, **kwargs):
            gen, q, pending = source(device, **kwargs)
            q["items"][0]["sha256"] = "d"*64
            return gen, q, pending
        a.catalog.retry_at = 0
        with patch.object(a.history, "studio_source", changed):
            await a.catalog.tick()
        await self.lose(a, b, c)
        view = await c.tasks.preview(self.key)
        self.assertFalse(view["snapshot"])
        self.assertIn(dict(kind="review", entry=1), [p for r in view["sources"] for p in r["pending"]])
        self.assertTrue(c.vault.has(obj.info["sha256"]))
        self.assertFalse(c.tasks.guards or c.state.attempts)

    async def photo_fixture(self):
        a, b, c = await self.devices()
        row = dict(id="photo", host="192.168.30.13", name="Photo", model="Smart 2 Pro",
                   templateId="princiao-smart-2-pro", enabled=True,
                   ipp_uuid="16d380bd-095d-48a0-bc13-60390d331974")
        key = fingerprint(row)
        p = Photo(row)
        media = "na_index-4x6_4x6in"
        status = dict(state="IDLE", accepting=True, ribbon=45, errors=[], media=media)
        p.latest = (time.time(), status)
        p.updated_tick = time.monotonic()
        p.read_status = Mock(return_value=(status, p.ipp_uuid, {"document-format-supported": "image/jpeg"}))
        p.stop = lambda: None
        a.config["devices"].append(row)
        a.printers.append(p)
        ipp = self.enterContext(patch.object(photo_print, "ipp", return_value=[{"job-id": 7}]))
        doc = photo_print.prepare(p, jpeg(), media)
        return a, b, c, key, ipp, doc

    async def test_photo_uncertain_is_durable_bound_to_physical_uuid_and_not_replayed(self):
        a, b, c, photo, ipp, doc = await self.photo_fixture()
        ipp.side_effect = [[], TimeoutError]
        self.assertEqual(a.reprints.standalone_photo(doc), dict(status="uncertain"))
        a.history.db.close()
        a.history.db = None
        self.addCleanup(a.history.connection().close)
        doc.printer.info["id"] = "renamed"
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            a.reprints.standalone_photo(doc)
        self.assertEqual(ipp.call_count, 3)
        doc.printer.info["id"] = "photo"
        await a.devices.tick()
        await a.catalog.tick()
        pending, = a.history.pending_photo(photo)
        self.assertIn(pending, a.tasks.scan_local(photo)[0]["pending"])
        # A DB restored to an earlier point in the same generation must
        # not remove the stronger, signed observation of an uncertain send.
        with a.history.connection() as db:
            db.execute("DELETE FROM photo_sends WHERE attempt=?", (pending["attempt"],))
        a.catalog.retry_at = 0
        await a.catalog.tick()
        self.assertIn(pending, a.tasks.scan_local(photo)[0]["pending"])
        await self.lose(a, b, c)
        view = await c.tasks.preview(photo)
        self.assertFalse(view["snapshot"])
        self.assertIn(pending, [x for r in view["sources"] for x in r["pending"]])
        self.assertEqual(self.report(c, photo)["legacy"]["review"], 1)
        self.assertTrue((await c.tasks.preview(self.key))["snapshot"])
        self.assertFalse(c.state.attempts or c.tasks.guards)

    async def test_photo_accepted_job_and_empty_inventory_survive_loss(self):
        a, b, c, photo, ipp, doc = await self.photo_fixture()
        self.assertEqual(a.reprints.standalone_photo(doc), dict(status="accepted", job=7))
        self.assertFalse(a.history.pending_photo(photo))
        await a.devices.tick()
        await a.catalog.tick()
        await self.lose(a, b, c)
        self.assertTrue((await c.tasks.preview(photo))["snapshot"])
        rows = [r["value"]["photoSubmission"] for r in c.catalog.records("directory")
                if "photoSubmission" in r["value"]]
        self.assertEqual([r["job"] for r in rows], [7])
        self.assertEqual(self.report(c, photo)["legacy"]["empty"], 1)
        self.assertEqual(ipp.call_count, 3)

    async def test_only_an_exact_photo_reply_can_clear_a_signed_pending_send(self):
        a, b, c, photo, ipp, doc = await self.photo_fixture()
        await a.devices.tick()
        attempt = a.history.reserve_photo(photo, "a"*64, doc.media)
        await a.catalog.tick()
        self.assertFalse((await c.tasks.preview(photo))["snapshot"])
        a.history.photo_result("f"*32, 9)
        self.assertFalse((await c.tasks.preview(photo))["snapshot"])
        a.history.photo_result(attempt, 9)
        a.catalog.retry_at = 0
        await a.catalog.tick()
        self.assertTrue((await c.tasks.preview(photo))["snapshot"])
        await self.lose(a, b, c)
        self.assertTrue((await c.tasks.preview(photo))["snapshot"])
        self.assertEqual(ipp.call_count, 1)

    async def test_rejected_ipp_preflight_never_records_a_fake_job_id(self):
        from fastapi import HTTPException
        a, b, c, photo, ipp, doc = await self.photo_fixture()
        ipp.side_effect = TimeoutError
        with self.assertRaises(HTTPException):
            a.reprints.standalone_photo(doc)
        self.assertFalse(a.history.pending_photo(photo))
        await a.devices.tick()
        await a.catalog.tick()
        receipt, = [r["value"]["photoSubmission"] for r in c.catalog.records("directory")
                    if "photoSubmission" in r["value"]]
        self.assertIsNone(receipt["job"])
        self.assertEqual(receipt["status"], "not-sent")
        self.assertTrue(all(len(args.args) == 2 for args in ipp.call_args_list))

    async def test_old_photo_source_with_no_inventory_is_unknown_and_never_replayed(self):
        a, b, c, photo, ipp, doc = await self.photo_fixture()
        await a.devices.tick()
        await self.lose(a, b, c)
        self.assertFalse((await c.tasks.preview(photo))["snapshot"])
        self.assertEqual(self.report(c, photo)["legacy"]["lost"], 1)
        self.assertFalse(studio_queue_view.departed(c.state, photo, strict=False))
        old, new = await self.signed_empty_cutover(b, c, photo)
        for cmd in (old, new):
            with self.assertRaises(ValueError):
                c.state.transition(cmd, c.log, live=True)
        replay, _ = c.state.transition(old, c.log, live=False)
        self.assertTrue(replay.plans[photo]["migrated"])
        self.assertEqual(ipp.call_count, 1)
