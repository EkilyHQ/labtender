"""Real SQLite archives, no network or hardware."""
import hashlib
import io
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException

import file_folders as folders
import jobs
import test_file_library
import test_reprint
from print_history import History, QueueConflict


class Protection(unittest.TestCase):
    setUp = test_file_library.FilesTest.setUp
    attach = test_file_library.FilesTest.attach

    def read(self):
        return folders.read(self.history, references=True)

    def edit(self, action, **kw):
        return folders.change(self.history, dict(action=action, revision=self.read()["revision"], **kw))

    def one(self, action):
        return self.edit(action, files=[self.sha], folders=[])

    def due(self):
        return folders.expire(self.history, time.time() + folders.RETENTION + 5)

    def check_digest(self, obj):
        self.assertEqual(hashlib.sha256(obj.buf.getvalue()).hexdigest(), self.sha)

    def enqueue(self, rev=0, record=None):
        obj = None if record else jobs.Archive(io.BytesIO(self.raw), "Queue.gcode.3mf", 2)
        self.history.edit_queue("test", rev, add=dict(task="Same", plate=2, record=record), upload=obj)

    def test_history_and_independent_uploads_are_counted_per_entry(self):
        rid = self.attach("Same", self.raw, 2, 1)
        self.enqueue(record=rid)
        self.enqueue(1, rid)
        self.enqueue(2)
        before = self.history.queue_details("test")
        self.one("trash")
        self.assertEqual(self.read()["references"][self.sha], {"queue": 3})
        for response in [self.one("purge")["cleanup"], self.edit("empty")["cleanup"], self.due()]:
            self.assertEqual(response["skipped"], 1)
            self.assertEqual(response["protected"], {self.sha: {"queue": 3}})
        self.assertEqual(self.history.queue_details("test"), before)
        self.check_digest(self.history.queued_upload("test", 3))
        self.check_digest(self.history.archived(rid))
        for revision, entry in [(3, 1), (4, 3)]:
            self.history.edit_queue("test", revision, entry=entry)
            self.assertEqual(self.due()["skipped"], 1)
        self.check_digest(self.history.archived(rid))
        self.history.edit_queue("test", 5, entry=2)
        self.assertEqual(self.due()["deleted"], 1)
        self.assertIsNone(self.history.original(self.sha))
        self.assertFalse(self.history.page({"test"})["items"][0]["archived"])
        with self.assertRaises(QueueConflict):
            self.enqueue(6, rid)

    def test_queue_only_restores_bytes_after_last_release(self):
        self.enqueue()
        self.one("trash")
        self.history.edit_queue("test", 1, entry=1)
        self.assertEqual(self.history.original(self.sha), self.raw)
        self.assertIsNone(folders.expire(self.history))
        self.one("restore")
        f, = self.history.files(self.names, retained=True)
        self.assertTrue(f["cachedOriginal"])
        self.assertEqual(f["uses"][0]["plate"], 2)
        self.assertEqual(self.history.original(self.sha), self.raw)
        self.one("trash")
        self.assertEqual(self.one("purge")["cleanup"]["deleted"], 1)
        self.assertIsNone(self.history.original(self.sha))

    def test_organized_upload_outlives_queue_but_has_no_launch_authority(self):
        self.enqueue()
        self.edit("create", parent=0, name="Parts")
        self.edit("move", parent=1, files=[self.sha])
        self.history.edit_queue("test", 1, entry=1)
        self.assertEqual(self.history.original(self.sha), self.raw)
        self.assertFalse(self.history.queue_details("test")["items"])
        with self.assertRaises(QueueConflict):
            self.history.queued_upload("test", 1)
        self.assertEqual(self.history.files(self.names), [])
        item, = self.history.files(self.names, retained=True)
        self.assertTrue(item["cachedOriginal"])
        self.assertEqual(item["uses"][0]["plate"], 2)
        self.assertEqual(self.read()["placements"], {self.sha: 1})
        self.one("trash")
        self.assertEqual(self.one("purge")["cleanup"]["deleted"], 1)
        self.assertIsNone(self.history.original(self.sha))

    def test_unfiled_or_corrupt_upload_is_not_promoted(self):
        self.enqueue()
        self.history.edit_queue("test", 1, entry=1)
        self.assertIsNone(self.history.original(self.sha))
        self.enqueue(2)
        self.edit("rename", sha=self.sha, name="Sample")
        with self.history.connection() as db:
            db.execute("UPDATE queued_uploads SET content=?", (b"not the same slice",))
        self.history.edit_queue("test", 3, entry=3)
        self.assertFalse(self.history.files(self.names, retained=True))

    def test_folder_is_atomic_and_empty_skips_protected_only(self):
        self.enqueue()
        self.edit("create", parent=0, name="Outer")
        self.edit("create", parent=1, name="Inner")
        self.edit("move", parent=2, files=[self.sha])
        self.edit("trash", files=[], folders=[1])
        self.assertEqual(self.edit("purge", files=[], folders=[1])["cleanup"]["skipped"], 1)
        other = test_file_library.sliced(header="; another")
        self.attach("Separate", other, 2, 1)
        other_sha = hashlib.sha256(other).hexdigest()
        self.edit("trash", files=[other_sha], folders=[])
        result = self.edit("empty")["cleanup"]
        self.assertEqual((result["deleted"], result["skipped"]), (1, 1))
        self.assertIsNone(self.history.original(other_sha))
        self.assertEqual(len(self.read()["folders"]), 2)
        self.check_digest(self.history.queued_upload("test", 1))
        self.history.edit_queue("test", 1, entry=1)
        self.assertEqual(self.due()["deleted"], 1)
        self.assertEqual(self.read()["folders"], [])

    def test_independent_trash_keeps_parent_until_last_child_released(self):
        self.enqueue()
        self.edit("create", parent=0, name="Outer")
        self.edit("move", parent=1, files=[self.sha])
        self.one("trash")
        self.edit("trash", files=[], folders=[1])
        self.assertEqual(self.edit("purge", files=[], folders=[1])["cleanup"]["skipped"], 1)
        self.assertEqual(self.due()["skipped"], 2)
        self.edit("restore", files=[], folders=[1])
        self.one("restore")
        self.assertEqual(self.read()["placements"][self.sha], 1)
        self.check_digest(self.history.queued_upload("test", 1))

    def test_legacy_entries_require_manual_cleanup_and_expired_refs_are_visible(self):
        self.attach("Same", self.raw, 2, 1)
        self.enqueue(record=1)
        self.one("trash")
        with self.history.connection() as db:
            db.execute("UPDATE file_info SET trashed=1000")
            db.execute("DELETE FROM recycled_files")
        self.assertEqual(self.read()["deferred"], 1)
        self.history.edit_queue("test", 1, entry=1)
        self.assertEqual(self.due()["skipped"], 1)
        self.check_digest(self.history.archived(1))
        self.assertEqual(self.one("purge")["cleanup"]["deleted"], 1)
        self.assertIsNone(self.history.original(self.sha))

    def test_live_archive_then_new_reference_to_same_content(self):
        self.history.record([self.event])
        self.history.attach(1, "test", jobs.Archive(io.BytesIO(self.raw), "Same.gcode.3mf", 2))
        self.one("trash")
        self.assertEqual(self.due()["protected"][self.sha], {"printing": 1})
        self.history.record([self.event | dict(state="PAUSE", seen=2)])
        self.assertEqual(self.one("purge")["cleanup"]["skipped"], 1)
        self.history.record([self.event | dict(state="FINISH", seen=3)])
        later = self.attach("Later", self.raw, 2, 4)
        self.assertEqual(self.one("purge")["cleanup"]["deleted"], 1)
        self.check_digest(self.history.archived(later))

    def test_dispatch_handoff_survives_restart_and_uncertain_receipt(self):
        self.enqueue()
        self.one("trash")
        self.assertTrue(self.history.reserve_reprint("test", 1, None, digest=self.sha, task="Same"))
        self.history.resolve_reprint("test", 1, "uncertain")
        self.assertEqual(self.read()["references"][self.sha], {"queue": 1})
        self.history.resolve_reprint("test", 1, "accepted")
        self.history.db.close()
        self.history = History(self.history.path)
        self.assertEqual(self.due()["protected"][self.sha], {"pending": 1})
        self.history.record([self.event | dict(seen=time.time(), first=time.time())])
        self.assertEqual(self.due()["skipped"], 1)
        self.history.record([self.event | dict(state="FINISH", seen=time.time(), first=time.time())])
        self.assertEqual(self.due()["deleted"], 1)

    def test_two_connections_cannot_leave_a_dangling_reprint(self):
        rid = self.attach("Same", self.raw, 2, 1)
        self.one("trash")
        peer = History(self.history.path)
        peer.connection()
        self.addCleanup(peer.db.close)
        gate = threading.Barrier(2)
        def enqueue():
            gate.wait(5)
            try:
                peer.edit_queue("test", 0, add=dict(task="Same", record=rid, plate=2))
                return True
            except QueueConflict:
                return False
        with ThreadPoolExecutor() as pool:
            task = pool.submit(enqueue)
            gate.wait(5)
            result = self.one("purge")["cleanup"]
            if task.result():
                self.assertEqual(result["skipped"], 1)
                self.check_digest(peer.archived(rid))
            else:
                self.assertEqual(result["deleted"], 1)
                self.assertFalse(peer.queue_details("test")["items"])

    def test_untrashed_or_stale_requests_cannot_delete(self):
        self.attach("Same", self.raw, 2, 1)
        with self.assertRaises(HTTPException):
            self.one("purge")
        self.one("trash")
        revision = self.read()["revision"]
        self.one("restore")
        with self.assertRaises(HTTPException):
            folders.change(self.history, dict(action="empty", revision=revision))
        self.check_digest(self.history.archived(1))


class Confirmation(unittest.TestCase):
    def test_pending_preflight_expiry_and_access(self):
        api = test_reprint.ReprintAPI()
        self.addCleanup(api.doCleanups)
        api.setUp()
        sha = api.history.archived(1).info["sha256"]
        url = "/manage/files/folders"
        self.assertTrue(api.prepare()["token"])
        action = dict(action="trash", revision=0, files=[sha], folders=[])
        data = api.post(url, action).json()
        self.assertEqual(data["references"][sha], {"pending": 1})
        action.update(action="purge", revision=data["revision"])
        self.assertEqual(api.client.post(url, json=action).status_code, 403)
        self.assertEqual(api.post(url, action).json()["cleanup"]["skipped"], 1)
        for ticket in api.history.launches.tickets.values():
            ticket.expires = time.monotonic() - 1
        self.assertEqual(api.post(url, action).json()["cleanup"]["deleted"], 1)
        self.assertIsNone(api.history.original(sha))
