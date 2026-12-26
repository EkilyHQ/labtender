"""Concurrent signed reads with one persistent writer, using disposable studios."""
import asyncio
import os
import threading
import time
from unittest.mock import patch

import httpx
import mesh
from print_history import History
from replica_data import CHUNK, HISTORY, sha
from replica_store import Store
from replication import identity, RETRY
import test_membership as club
from test_replication import mount
from test_studio_center import Lab


class FairReplication(Lab):
    async def asyncSetUp(self):
        with patch("test_mesh.History", side_effect=lambda path: History(path.with_name(HISTORY))):
            await super().asyncSetUp()
        club.create(self.a)
        club.enroll(self.a, self.b)
        club.enroll(self.a, self.c)
        await self.poll("abc")
        self.data = os.urandom(2 * CHUNK + 17)
        self.digest = sha(self.data)
        for k in "abc":
            host = self.hosts[k]
            if k != "a":
                with host.db.db as db:
                    db.execute("INSERT INTO slice_files VALUES(?,?)", (self.digest, self.data))
            sync = mount(host, host.room.path.parent)
            await sync.scan()
            self.assertIsNotNone(sync.snapshot)
        self.receiver = self.a.replication
        for k in "bc":
            self.assertTrue(await self.a.pull(k))

    async def test_slow_source_never_holds_other_recovery_point_or_double_appends(self):
        receiver = self.receiver
        slow = asyncio.Event()
        release = asyncio.Event()
        request = self.a.file_request
        calls = []

        async def hold(pk, path, *args):
            calls.append((pk, path))
            if pk == "c" and not slow.is_set():
                await slow.wait()
            if pk == "b" and path.endswith(f"/{self.digest}/{CHUNK}"):
                slow.set()
                await release.wait()
            return await request(pk, path, *args)

        with patch.object(self.a, "file_request", side_effect=hold), \
             patch.object(receiver.store, "append", wraps=receiver.store.append) as append:
            task = asyncio.create_task(receiver.tick())
            try:
                async with asyncio.timeout(5):
                    await slow.wait()
                    while receiver.receipt("c").get("phase") != "current":
                        await asyncio.sleep(.02)
                self.assertTrue(receiver.transferring)
                self.assertFalse(receiver.receipt("b").get("recoverable"))
                self.assertTrue(receiver.receipt("c")["recoverable"])
                self.assertEqual(receiver.store.blob(self.digest).read_bytes(), self.data)
            finally:
                release.set()
                await task
        offsets = [call.args[2] for call in append.call_args_list if call.args[0] == self.digest]
        self.assertEqual(offsets, [0, CHUNK, 2 * CHUNK])
        self.assertNotIn(("b", f"/manage/replica/{self.digest}/{2*CHUNK}"), calls)
        self.assertFalse(receiver.transferring)
        reopened = Store(receiver.store.root)
        reopened.refresh()
        for k in "bc":
            self.assertTrue(reopened.copies[identity(self.a.links[k])]["recoverable"])

    async def test_next_revision_does_not_wait_for_a_stalled_peer(self):
        sync = self.receiver
        held = asyncio.Event()
        request = self.a.file_request

        async def hold(pk, path, *args):
            if pk == "b":
                self.assertFalse(held.is_set(), "duplicate read from the stalled host")
                held.set()
                await asyncio.Event().wait()
            return await request(pk, path, *args)

        with patch.object(self.a, "file_request", side_effect=hold):
            worker = asyncio.create_task(sync.run())
            try:
                async with asyncio.timeout(7):
                    await held.wait()
                    while sync.receipt("c")["phase"] != "current":
                        await asyncio.sleep(.02)
                    prior = sync.receipt("c")["version"]
                    new = b"second-revision"
                    with self.hosts["c"].db.db as db:
                        db.execute("INSERT INTO slice_files VALUES(?,?)", (sha(new), new))
                    await self.c.replication.scan()
                    self.assertTrue(await self.a.pull("c"))
                    self.assertNotEqual(self.c.replication.snapshot.revision, prior)
                    while sync.receipt("c")["phase"] != "current":
                        await asyncio.sleep(.02)
                self.assertEqual(sync.receipt("c")["version"], self.c.replication.snapshot.revision)
                self.assertEqual(sync.store.blob(sha(new)).read_bytes(), new)
                self.assertTrue(sync.transferring)
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
        self.assertTrue(worker.cancelled())
        self.assertFalse(sync.transferring)

    async def test_withdrawn_source_stops_before_commit_and_congestion_backs_off(self):
        receiver = self.receiver
        request = self.a.file_request
        async def interrupt(pk, path, *args):
            result = await request(pk, path, *args)
            if pk == "b" and path.endswith(f"/{self.digest}/0"):
                self.a.writing[pk] = 1
            return result
        with patch.object(self.a, "file_request", side_effect=interrupt):
            await receiver.tick()
        self.assertEqual(receiver.receipt("b")["phase"], "pending")
        self.assertTrue(receiver.receipt("c")["recoverable"])
        key = identity(self.a.links["b"])
        self.assertLess(receiver.next_pull[key] - time.monotonic(), RETRY)
        self.a.writing.clear()
        receiver.next_pull[key] = 0
        await receiver.tick()
        self.assertTrue(receiver.receipt("b")["recoverable"])
        self.assertNotIn(key, receiver.retries)

    async def test_two_candidates_cannot_both_reserve_the_last_free_space(self):
        first = self.b.replication.snapshot.spec
        second = self.c.replication.snapshot.spec
        store = self.receiver.store
        store.limit = sum(first["sizes"].values()) + CHUNK
        missing = store.prepare(first, identity(self.a.links["b"])[1])
        reserved = {key: first["sizes"][key] for key in missing}
        # Both manifests reference the same 2 MiB object. It counts once.
        self.assertIn(self.digest, store.prepare(second, identity(self.a.links["c"])[1], reserved))
        with self.assertRaises(OSError):
            store.prepare(second, identity(self.a.links["c"])[1],
                          reserved | {"0"*64: 2 * CHUNK})

    async def test_rejected_index_does_not_consume_another_readers_reserved_space(self):
        first = self.b.replication.snapshot.spec
        second = self.c.replication.snapshot.spec
        store = self.receiver.store
        owner = identity(self.a.links["b"])[1]
        other = identity(self.a.links["c"])[1]
        missing = store.prepare(first, owner)
        reserved = {key: first["sizes"][key] for key in missing}
        used = store.usage()
        store.limit = used + sum(reserved.values())
        with self.assertRaises(OSError):
            store.prepare(second, other, reserved)
        self.assertEqual(store.usage(), used)
        self.assertFalse(store.pending(second, other).exists())

    async def test_transport_loss_is_transient_while_a_bad_reply_is_not(self):
        sync = self.receiver
        def fault(request):
            raise httpx.ReadError("closed", request=request)
        with patch.object(self.a, "transport", httpx.MockTransport(fault)):
            with self.assertRaises(mesh.ReplicaInterrupted):
                await self.a.file_request("b", mesh.BACKUP, CHUNK)
            await sync.sync("b")
        key = identity(self.a.links["b"])
        self.assertEqual(sync.state[key]["phase"], "pending")
        self.assertLess(sync.next_pull[key] - time.monotonic(), 3)
        with patch.object(self.a, "transport", httpx.MockTransport(
                lambda _: httpx.Response(200, content=b"bad reply"))):
            await sync.sync("b")
        self.assertEqual(sync.state[key]["phase"], "error")
        self.assertGreater(sync.next_pull[key] - time.monotonic(), 30)
        self.assertFalse(sync.receipt("b").get("recoverable"))

    async def test_cancelled_disk_writer_is_drained_before_unlock(self):
        sync = self.receiver
        entered, release = threading.Event(), threading.Event()

        def block():
            entered.set()
            release.wait(timeout=5)

        async def save():
            async with sync.writer:
                await sync.write(block)
        task = asyncio.create_task(save())
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            task.cancel()
            await asyncio.sleep(.03)
            self.assertTrue(sync.writer.locked())
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(task.cancelled())
        self.assertFalse(sync.writer.locked())
