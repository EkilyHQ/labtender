"""Characterize the legacy inputs to a studio migration. No live IO or dispatch.

Keep the source identities and ordering when the task center lands. Replace the
two isolation observations with the stronger guarantees in deploy/STUDIO.md.
"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import HTTPException

import compute
import shared_devices
from admin import persist
from print_history import History, QueueConflict
from test_reprint import archive


class StudioContinuity(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = {"id": "printer", "serial": "test-studio-A1"}
        self.physical = shared_devices.fingerprint(self.source)

    def history(self, node):
        db = History(self.root / (node + ".sqlite3"))
        self.addCleanup(db.connection().close)
        return db

    def test_switch_path_preserves_both_source_queues_and_distinct_equal_uploads(self):
        a, b = self.history("old"), self.history("new")
        raw = archive()
        queued = dict(record=None, task="Part", plate=raw.info["plate"])
        for rev in (0, 1):
            a.edit_queue("printer", rev, add=queued, upload=raw)
        old = a.edit_queue("printer", 2, entry=2, position=0)
        self.assertEqual([e["id"] for e in old["items"]], [2, 1])
        self.assertEqual(old["revision"], 3)
        with self.assertRaises(QueueConflict):
            a.edit_queue("printer", 2, entry=1)

        def view(up):
            local = dict(id="printer", kind="3d", online=up,
                         printQueue=b.print_queues(["printer"]).get("printer", dict(items=[], revision=0)))
            peer = dict(id="@" + "3"*32 + ":printer", meshNode="3"*32, kind="3d",
                        physical=self.physical, online=True, printQueue=old)
            rows = shared_devices.aggregate([local], [peer], {"printer": self.physical}, "Pi 5")
            default, = [d for d in rows if "alternateOf" not in d]
            return default

        # Today only the visual entry is merged. Never infer removals or an
        # authoritative revision from what the selected connection can see.
        self.assertEqual(view(False)["printQueue"], old)
        self.assertEqual(view(True)["printQueue"]["items"], [])
        self.assertEqual([d["waiting"] for d in view(True)["connections"]], [0, 2])
        new = b.edit_queue("printer", 0, add=queued, upload=raw)
        self.assertEqual(new["items"][0]["id"], 1)
        self.assertEqual(view(True)["printQueue"], new)
        self.assertEqual(view(False)["printQueue"], old)
        self.assertEqual(a.print_queues(["printer"])["printer"], old)
        for db, entry in ((a, 2), (a, 1), (b, 1)):
            self.assertEqual(db.queued_upload("printer", entry).info["sha256"], raw.info["sha256"])

    async def test_legacy_peer_lock_is_not_an_exclusive_partition_lease(self):
        rooms = [SimpleNamespace(snapshots={"other": [{"physical": self.physical}]},
                                 connected=lambda pk: False, file_request=AsyncMock()) for _ in range(2)]
        paths = [shared_devices.SharedDevices(room, {"devices": [self.source]}, None) for room in rooms]
        leases = [path.lease("printer") for path in paths]
        try:
            self.assertTrue(all(not lease.peers for lease in leases))
            # Both sides can pass these *local checks* during a partition.
            # Do not call any printer or infer that a print actually started.
            for action in ("reserve", "check"):
                await asyncio.gather(*(lease.check(action) for lease in leases))
            for room in rooms:
                room.file_request.assert_not_awaited()
        finally:
            await asyncio.gather(*(lease.close() for lease in leases))

    def test_restart_keeps_compute_deduplication_but_not_progress(self):
        plugins = SimpleNamespace(path=self.root / "plugins.json", persist=persist, room=None)
        ident = "a" * 32
        before = compute.Scheduler(plugins)
        before.receipts.reserve("studio", ident)
        before.tasks[ident] = compute.Task(ident, {}, "b"*64, None, progress=35)
        self.assertEqual(before.lookup(ident).progress, 35)
        after = compute.Scheduler(plugins)
        with self.assertRaises(HTTPException) as missing:
            after.lookup(ident)
        self.assertEqual(missing.exception.status_code, 404)
        with self.assertRaises(HTTPException) as repeated:
            after.receipts.reserve("studio", ident)
        self.assertEqual(repeated.exception.status_code, 409)
