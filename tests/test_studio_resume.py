"""A startup shortcut may reuse a local projection, never an authorization."""
import json
import sqlite3
import zlib
from unittest.mock import patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import studio_resume as resume
import studio_store as store
from deploy import prepare_resume
from studio_consensus import Journal, slot_key
from studio_event_fixture import make_events
from studio_plans import Conflict
from test_studio_center import Lab


class Resume(Lab):
    async def prime(self):
        self.center, self.bv, self.cv = await self.start()
        a = self.center
        self.vault = a.vault
        with patch.object(resume, "STEP", 1):
            self.assertEqual(self.open().restored, 0)
        self.saved = self.vault.get(resume.SCOPE, resume.KEY)
        self.assertEqual(self.saved["position"], a.journal.position())
        return a

    def open(self, *, reuse=True, vault=None):
        a = self.center
        return Journal(vault or self.vault, a.channel.signer, a.log, resume=reuse)

    def compare(self, expected):
        actual = self.open()
        full = self.open(reuse=False)
        self.assertEqual(actual.restored, expected)
        self.assertEqual(full.restored, 0)
        self.assertEqual(actual.replay["verified"], full.state.slot - expected)
        self.assertEqual(resume.fields(actual.state), resume.fields(full.state))
        self.assertEqual(resume.fields(actual.events.view), resume.fields(full.events.view))
        self.assertEqual(actual.events.heads, full.events.heads)
        self.assertEqual(actual.high, full.high)
        self.assertEqual(actual.pending(), full.pending())
        return actual

    async def test_incremental_tail_and_residual_events_are_always_checked(self):
        a = await self.prime()
        cut = a.state.slot
        self.compare(cut)
        _, rows = make_events(a, 70)
        self.bv.journal.events.ingest(rows, witness=a.me)
        self.cv.journal.events.ingest(rows, witness=a.me)
        await a.checkpoint()
        self.assertGreater(a.state.slot, cut)
        make_events(a, 2, key=2)
        self.assertEqual(len(self.compare(cut).events.rows), 2)
        with patch.object(resume, "STEP", 1):
            self.compare(cut)
        self.compare(a.state.slot)
        self.vault.drop("events")
        with self.assertRaises((ValueError, Conflict)):
            self.open()

    async def test_cache_never_grants_a_vote_or_erases_an_accept(self):
        a = await self.prime()
        j = a.journal
        ballot = [j.high + 33, a.me]
        ask = dict(ballot=ballot, position=j.position())
        proofs = [v.journal.promise(a.me, ask)["proof"] for v in (a, self.bv)]
        cmd = j.command("council", dict(voters=sorted(a.state.voters), automatic=False))
        j.accept(a.me, dict(**ask, proofs=proofs, value=cmd))
        with self.vault.decision():
            self.vault.put("system", "ballot", ballot[0])
        opened = self.compare(j.state.slot)
        self.assertTrue(opened.pending())
        self.assertTrue(opened.blocks_edit_hint())
        self.assertEqual(opened.accepted_at, 0)
        self.assertEqual(opened.high, ballot[0])
        self.assertEqual(opened.promise(a.me, dict(ask, ballot=[1, a.me])), dict(higher=ballot[0]))

    async def test_wrong_build_membership_or_seal_cannot_select_a_projection(self):
        a = await self.prime()
        for change in (dict(build="old"), dict(member="changed"), dict(prefix="bad"),
                       dict(body=store.encode(zlib.compress(b"[]"))),
                       dict(body=store.encode(zlib.compress(b"{}") + b"junk"))):
            self.vault.put(resume.SCOPE, resume.KEY, dict(self.saved, **change))
            self.compare(0)
        self.vault.put(resume.SCOPE, resume.KEY, self.saved)
        with patch.object(resume, "LIMIT", 16):
            self.compare(0)
        self.compare(a.state.slot)
        self.vault.db.execute("UPDATE records SET value=zeroblob(55) WHERE scope=?", (resume.SCOPE,))
        self.compare(0)
        self.assertFalse(self.vault.db.in_transaction)

    async def test_original_prefix_change_forces_full_validation(self):
        a = await self.prime()
        slot = slot_key(1)
        row = self.vault.get("log", slot)
        self.vault.put("log", slot, row)  # Same plaintext, fresh ciphertext.
        self.compare(0)
        with patch.object(resume, "STEP", 1):
            self.compare(0)
        self.compare(a.state.slot)
        row["votes"][0]["signature"] = "00" * 64
        self.vault.put("log", slot, row)
        with self.assertRaises((ValueError, Conflict, InvalidSignature)):
            self.open()
        self.vault.drop("log", slot)
        with self.assertRaises((ValueError, Conflict)):
            self.open()

    async def test_bad_tail_and_position_do_not_fall_back_to_old_head(self):
        a = await self.prime()
        await a.submit("council", dict(voters=sorted(a.state.voters), automatic=False))
        self.assertGreater(a.state.slot, self.saved["position"][0])
        self.compare(self.saved["position"][0])
        self.vault.drop("log", slot_key(a.state.slot))
        with self.assertRaises((ValueError, Conflict)):
            self.open()

    async def test_floor_revocation_and_wrong_owner_checked_before_resume(self):
        a = await self.prime()
        floor = self.vault.floor
        with patch.object(resume, "restore", side_effect=AssertionError("unauthorized")):
            with self.assertRaises(ValueError):
                Journal(self.vault, Ed25519PrivateKey.generate(), a.log, resume=True)
            self.vault.put("system", "floor", [floor[0]-1, floor[1]])
            with self.assertRaises(ValueError):
                self.open()
            self.vault.put("system", "floor", floor)
            self.vault.put("system", "revoked", True)
            with self.assertRaises(ValueError):
                self.open()
        self.vault.revoke()
        reopened = store.Store(a.home, a.room.key, a.log.group)
        try:
            self.assertIsNone(reopened.get(resume.SCOPE, resume.KEY))
        finally:
            reopened.close()

    async def test_cache_failure_cannot_block_startup_and_audits_do_not_reuse(self):
        a = await self.prime()
        cold = store.Store(a.home, a.room.key, a.log.group, readonly=True)
        try:
            with patch.object(resume, "restore", side_effect=AssertionError("audit")):
                self.assertEqual(self.open(vault=cold).restored, 0)
        finally:
            cold.close()
        self.vault.drop(resume.SCOPE)
        floor = self.vault.floor
        with patch.object(resume, "STEP", 1), patch.object(
                self.vault, "put", side_effect=sqlite3.OperationalError("disk full")):
            self.compare(0)
        self.assertFalse(self.vault.db.in_transaction)
        self.assertEqual(self.vault.floor, floor)
        self.assertIsNone(self.vault.get(resume.SCOPE, resume.KEY))

    async def test_upgrade_preparation_publishes_only_a_sealed_accelerator(self):
        a = await self.prime()
        self.vault.drop(resume.SCOPE)
        def originals():
            return list(self.vault.db.execute("SELECT * FROM records WHERE scope!=?", (resume.SCOPE,)))
        before = originals()
        with patch.object(prepare_resume, "STEP", 1):
            self.assertEqual(prepare_resume.prepare(a.home, a.room.key, a.log), a.state.slot)
        self.assertEqual(before, originals())
        self.compare(a.state.slot)
        self.vault.drop(resume.SCOPE)
        # A real acceptance fence advances while the read transaction is open.
        def concurrent(journal):
            with self.vault.decision():
                self.vault.put("system", "ballot", 5000)
            return resume.capture(journal)
        with patch.object(prepare_resume, "STEP", 1), patch.object(prepare_resume, "capture", concurrent):
            self.assertEqual(prepare_resume.prepare(a.home, a.room.key, a.log), 0)
        self.assertIsNone(self.vault.get(resume.SCOPE, resume.KEY))
        self.assertEqual(self.compare(0).high, 5000)

    def test_user_arrays_are_data_and_keep_types(self):
        data = dict(studio=[["map", [["a", 1]]], {"type": "set", "row": [True, None]}],
                    folders={0: {"b", "a"}, (1, "x"): ("k", 3.14)})
        self.assertEqual(resume._unpack(json.loads(json.dumps(resume._pack(data)))), data)
        with self.assertRaises((KeyError, ValueError)):
            resume._unpack(["arbitrary-name", []])
