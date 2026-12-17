"""Offline, synthetic images and paired ASGI hosts only. No camera or printer access."""

import asyncio
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import test_host_plugins as f
from PIL import Image, ImageDraw
from test_compute import METRICS

import bed_ai
import bed_check
import bed_model as m
import host_plugins
import shared_devices


def image(n, label):
    buf = io.BytesIO()
    frame = Image.new("RGB", (192, 144), "#303744")
    draw = ImageDraw.Draw(frame)
    if label == "dark":
        draw.rectangle((0, 0, 191, 143), fill="#161819")
    elif label == "flat":
        draw.rectangle((0, 0, 191, 143), fill="#999999")
    else:
        draw.rectangle((8, 12, 184, 132), fill="#a3a4a1")
        # Each print has two views with a large task-specific reference mark.
        x, y = (n % 8) * 21 + 10, (n // 8) * 18 + 16
        draw.rectangle((x, y, x + 12, y + 12), fill="#323433")
        if label == "occupied":
            draw.rectangle((42, 62, 130, 114), fill="#a51c22")
    frame.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def data(camera, count=16):
    frames = {}
    rows = []
    for i in range(count):
        for label in m.LABELS:
            key = str(len(rows))
            frames[key] = image(i, label)
            rows.append(
                dict(
                    id=key,
                    task={"record": i + 1},
                    source="web",
                    origin="history",
                    captured=i,
                    sha256=m.digest(frames[key]),
                    label=label,
                    excluded=False,
                    shared=True,
                    trashed=0,
                )
            )
    return rows, frames, m.features(rows, frames.get, [], camera)


def generate(camera, n=16):
    raw = data(camera, n)[2]
    result = m.Trainer().run(raw, {"camera": camera}, lambda *_: None)
    m.verify_result(raw, result, camera)
    return result


CAM = "a" * 64


class Model(unittest.TestCase):
    def test_split_by_execution_quality_conflicts_and_privacy(self):
        rows, frames, raw = data(CAM)
        doc = json.loads(raw)
        counts = doc["counts"]
        train, val = m.split(doc["rows"], counts)
        self.assertEqual((counts["groups"], counts["validationGroups"]), (16, 4))
        self.assertEqual((len(train), len(val)), (24, 8))
        for i in range(16):
            present = [m.describe(frames[str(i * 2 + j)])[1] in {v for _, v in train} for j in range(2)]
            self.assertEqual(present[0], present[1])
        self.assertNotIn(b"record/", raw)
        self.assertEqual(counts["trainOccupied"], 12)
        self.assertFalse(m.group(rows[0] | dict(task={"sha256": "c" * 64}), [])[0])
        for i, kind in enumerate(["dark", "flat", "ungrouped", "unlabeled", "trash", "private", "excluded"]):
            key = "_" + str(i)
            frames[key] = image(21, kind)
            rows.append(
                rows[0]
                | dict(
                    id=key,
                    sha256=m.digest(frames[key]),
                    shared=kind != "private",
                    trashed=kind == "trash",
                    excluded=kind == "excluded",
                    label="pending" if kind == "unlabeled" else "clear",
                    task={} if kind == "ungrouped" else {"record": i + 35},
                )
            )
        doc = json.loads(m.features(rows, frames.get, [], CAM))
        for k in ("dark", "flat", "ungrouped", "unlabeled"):
            self.assertEqual(doc["counts"][k], 1)
        self.assertEqual(doc["counts"]["total"], 36)
        self.assertEqual(len(doc["rows"]), 32)
        k, y, value = doc["rows"][0]
        doc["rows"].extend([[k, y, value], [k, "occupied", value]])
        m.split(doc["rows"], doc["counts"])
        self.assertEqual((doc["counts"]["similar"], doc["counts"]["conflicts"]), (1, 2))
        with self.assertRaises(m.Invalid):
            m.split(doc["rows"][:5], counts)
        self.assertFalse(
            m.group(rows[-1] | dict(task={}, origin="printing"), [(1, 0, 20, None), (2, 0, 20, None)])[0]
        )

    def test_holdout_keeps_rare_clear_frames_in_training_and_is_deterministic(self):
        # A fixed prefix would take six of eight clear frames from the 14 jobs.
        sizes = [
            (2, 3),
            (1, 2),
            (1, 1),
            (2, 2),
            (0, 1),
            (1, 2),
            (0, 4),
            (0, 5),
            (1, 2),
            (0, 2),
            (0, 2),
            (0, 2),
            (0, 3),
            (0, 3),
        ]
        groups = [str(i).zfill(2) for i in range(len(sizes))]
        rows = [
            (key, label, None)
            for key, size in zip(groups, sizes)
            for label, n in zip(m.LABELS, size)
            for _ in range(n)
        ]
        hold = m.validation_groups(groups, rows)
        self.assertEqual(len(hold), 4)
        self.assertEqual(hold, m.validation_groups(groups[::-1], rows[::-1]))
        self.assertEqual(sum(k in hold and y == "clear" for k, y, _ in rows), 2)
        self.assertTrue(all(sum(k not in hold and y == label for k, y, _ in rows) >= 3 for label in m.LABELS))
        with self.assertRaises(m.Invalid):
            m.validation_groups(groups[:6], [(k, m.LABELS[i % 2], None) for i, k in enumerate(groups[:6])])

    def test_false_clear_gate_dark_frames_and_validation_integrity(self):
        raw = generate(CAM)
        model = m.validate(raw, CAM)
        self.assertEqual(m.infer(model, image(0, "dark"))["label"], "uncertain")
        self.assertEqual(m.infer(model, image(0, "flat"))["reason"], "flat")
        self.assertEqual(m.infer(model, image(10, "occupied"))["label"], "occupied")
        self.assertEqual(m.infer(model, image(11, "clear"))["label"], "clear")
        for overrides in ({"falseClear": 1}, {"occupied": 2}, {"occupiedGroups": 1}, {"clearHits": 0}):
            limited = model | dict(metrics=model["metrics"] | overrides)
            self.assertEqual(m.infer(limited, image(11, "clear"))["reason"], "validation")
        altered = model | {"bias": 80}
        with self.assertRaises(m.Invalid):
            m.verify_result(data(CAM)[2], m.encode(altered), CAM)
        with self.assertRaises(m.Invalid):
            m.verify_result(data(CAM, 15)[2], raw, CAM)
        for update in ({"center": []}, {"camera": "unknown"}, {"exec": "no"}, {"scale": [0] * m.FEATURES}):
            with self.assertRaises(m.Invalid):
                m.validate(m.encode(model | update), CAM)

    def test_immutable_versions_restart_rollback_and_corrupt_storage(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        s = bed_ai.Models(home)
        raw = generate(CAM)
        v1 = s.put(raw, CAM)
        with self.assertRaises(m.Invalid):
            s.load(CAM)
        s.select(CAM, v1, None, False)
        v2 = s.put(generate(CAM, 17), CAM)
        s.select(CAM, v2, v1, False)
        with self.assertRaises(m.Invalid):
            s.select(CAM, v1, v1, False)
        with self.assertRaises(m.Invalid):
            s.load(CAM, v1)
        for n in range(8):
            s.put(m.encode(m.validate(raw) | dict(source=m.digest(bytes([n])))), CAM)
        s = bed_ai.Models(home)
        self.assertEqual(len(s.catalog()[CAM]["versions"]), bed_ai.KEEP)
        self.assertEqual(s.catalog()[CAM]["active"], v2)
        self.assertEqual(s.catalog()[CAM]["previous"], v1)
        s.select(CAM, v1, v2, True)
        self.assertEqual(s.raw(CAM, v1), raw)
        with s.db(True) as db:
            db.execute("UPDATE models SET payload=? WHERE version=?", (b"broken", v2))
        with self.assertRaises(m.Invalid):
            s.select(CAM, v2, v1, True)
        self.assertTrue(any(v.get("damaged") for v in s.catalog()[CAM]["versions"]))
        self.assertEqual(s.load(CAM), m.validate(raw))
        with self.assertRaises(m.Invalid):
            s.put(raw, "b" * 64)


class Studio(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await f.Linked.asyncSetUp(self)
        self.enterContext(patch("compute.resources", return_value=METRICS))
        self.enterContext(patch("compute.POLL", 0.01))
        self.photos = self.a.admin.state.photos
        d = dict(
            id="test",
            serial="TEST-SERIAL",
            name="Local Printer",
            bed_photo_opt_in="first",
            bed_photo_policy=bed_check.POLICY,
        )
        self.cam = shared_devices.fingerprint(d)
        self.photos.config.update(devices=[d])
        self.b.admin.state.photos.config.update(devices=[d.copy()])
        self.a.printer.client.serial = self.b.printer.client.serial = d["serial"]
        self.a.printer.snapshot = Mock(return_value={"state": "FINISH", "kind": "3d", "online": True})
        self.b.printer.snapshot = Mock(return_value={"state": "FINISH", "kind": "3d", "online": True})
        self.schedule = self.left.plugins.scheduler

    async def asyncTearDown(self):
        self.a.printer.client.publish.assert_not_called()
        self.b.printer.client.publish.assert_not_called()

    def seed(self, first=0, last=16):
        for i in range(first, last):
            for label in m.LABELS:
                check = bed_check.Check(0, image=image(i, label), captured=2000 + i)
                self.photos.add("test", check, label, "web", "history", 1, "textured", dict(record=i + 1))

    async def api(self, action, *, client=None, code=200, **kwargs):
        res = await (client or self.local).post(
            bed_ai.API, json=dict(action=action, camera=self.cam, **kwargs)
        )
        self.assertEqual(res.status_code, code, res.text[:190])
        return res.json()

    async def enable(self, client, provider):
        r = await client.post("/manage/plugins", json=dict(id=provider, action="enable"))
        self.assertEqual(r.status_code, 200, r.text[:220])

    async def train(self, key):
        r = await self.api("train", id=key * 32, target=None)
        t = self.schedule.lookup(r["id"])
        await asyncio.wait_for(t.runner, 8)
        self.assertEqual(t.phase, "ready", t.message)
        self.assertIsNone(t.data)
        self.assertEqual(t.node, self.b.local["nodeId"])
        self.assertFalse(self.left.plugins.pending)
        self.assertFalse(self.right.plugins.pending)
        return t.result["sha256"]

    async def test_paired_train_ship_restart_offline_compare_rollback_and_human_review(self):
        self.seed()
        self.photos.config["devices"][0].pop("bed_photo_policy")
        self.seed(20, 21)
        self.photos.config["devices"][0]["bed_photo_policy"] = bed_check.POLICY
        await self.enable(self.remote, m.Trainer.id)
        await self.enable(self.local, m.Inspector.id)
        await self.left.pull(f.B.id)
        self.assertFalse((await self.local.get("/manage/slicing")).json())
        v = await self.train("c")
        card = (await self.local.get(bed_ai.API)).json()["cameras"][0]
        self.assertIsNone(card["active"])
        self.assertEqual(card["versions"][0]["metrics"]["total"], 32)
        self.assertEqual((card["clear"], card["occupied"]), (16, 16))
        await self.api("activate", version=v, expected=None)
        await self.api("distribute", id="f" * 32, target=self.b.local["nodeId"], version=v, code=409)
        await self.enable(self.remote, m.Inspector.id)
        await self.left.pull(f.B.id)
        shipped = await self.api("distribute", id="f" * 32, target=self.b.local["nodeId"], version=v)
        t = self.schedule.lookup(shipped["id"])
        await asyncio.wait_for(t.runner, 5)
        self.assertEqual(t.phase, "ready", t.message)
        self.assertIsNone(self.right.plugins.models.catalog()[self.cam]["active"])
        await self.api("activate", client=self.remote, version=v, expected=None)
        self.assertEqual(self.right.plugins.models.load(self.cam), self.left.plugins.models.load(self.cam))
        self.seed(16, 17)
        newer = await self.train("d")
        self.assertNotEqual(v, newer)
        await self.api("activate", version=newer, expected=v)
        await self.api("rollback", version=v, expected=newer)
        self.left.update(f.A, {})
        with patch.object(self.left, "file_request", side_effect=AssertionError):
            fresh = host_plugins.Plugins(self.left.path.parent, self.left, f.persist)
            ai = bed_ai.Service(fresh, self.photos, self.a.db)
            suggestion = await ai.assist("test", image(12, "occupied"))
            self.assertEqual((suggestion["label"], suggestion["version"]), ("occupied", v))
            self.assertEqual((await ai.assist("test", image(1, "dark")))["label"], "uncertain")
            self.assertIsNone(await ai.assist("other", image(1, "clear")))
            current = self.photos.list("test")
            ref = next(r for r in current if r["label"] == "occupied" and r["shared"])
            predicted = await self.api("predict", photo=ref["id"])
            self.assertEqual(predicted["prediction"]["label"], ref["label"])
            await self.api("predict", photo=next(r["id"] for r in current if not r["shared"]), code=404)
            self.assertEqual(current, self.photos.list("test"))
            await fresh.close()
        # An affirmative hint never satisfies the explicit human check or publishes commands.
        p = self.a.printer
        p.camera = Mock(
            available=True, fresh=AsyncMock(side_effect=lambda: (image(10, "clear"), time.time()))
        )
        p.requested = time.time()
        r = await self.local.post("/manage/reprint/prepare", json=dict(device="test", record=1))
        self.assertEqual(r.status_code, 200, r.text[:200])
        token = r.json()["token"]
        r = await self.local.post("/manage/reprint/bed", json={"token": token})
        self.assertEqual(r.status_code, 200, r.text[:200])
        self.assertEqual(r.json()["prediction"]["label"], "clear")
        body = dict(token=token, check=r.json()["check"], slots=[0, 2], cleared=False, confirmed=True)
        self.assertNotEqual((await self.local.post("/manage/reprint/start", json=body)).status_code, 200)
        self.assertEqual(current, self.photos.list("test"))

    async def test_withdrawal_during_idle_wait_never_dispatches(self):
        self.seed()
        await self.enable(self.remote, m.Trainer.id)
        self.b.printer.snapshot.return_value.update(state="RUNNING")
        await self.left.pull(f.B.id)
        with patch.object(self.left, "file_request", side_effect=AssertionError) as outgoing:
            r = await self.api("train", id="a" * 32, target=None)
            t = self.schedule.lookup(r["id"])
            await asyncio.sleep(0.04)
            self.assertEqual(t.phase, "waiting")
            row = self.photos.list("test")[0]
            self.photos.edit_many([dict(id=row["id"], revision=row["revision"])], "exclude", "本机")
            self.b.printer.snapshot.return_value.update(state="FINISH")
            await self.left.pull(f.B.id)
            await asyncio.wait_for(t.runner, 4)
            outgoing.assert_not_called()
        self.assertEqual(t.phase, "failed")
        self.assertIn("已变更", t.message)
        self.assertFalse(self.left.plugins.models.catalog())

    async def test_missing_receipt_does_not_resend_withdrawn_features(self):
        from fastapi import HTTPException

        self.seed()
        await self.enable(self.remote, m.Trainer.id)
        await self.left.pull(f.B.id)
        sends = 0

        async def lost_request(pk, path, limit, **kwargs):
            nonlocal sends
            if path.endswith("/cancel"):
                return b"{}"
            if kwargs.get("body"):
                sends += 1
                row = self.photos.list("test")[0]
                self.photos.edit_many([dict(id=row["id"], revision=row["revision"])], "trash", "本机")
                raise HTTPException(502)
            raise HTTPException(404)

        with patch.object(self.left, "file_request", side_effect=lost_request):
            r = await self.api("train", id="a" * 32, target=None)
            t = self.schedule.lookup(r["id"])
            await asyncio.wait_for(t.runner, 4)
        self.assertEqual(sends, 1)
        self.assertEqual(t.phase, "failed")
        self.assertIn("已变更", t.message)
        self.assertFalse(self.left.plugins.models.catalog())

    async def test_disabled_permissions_unavailable_changed_samples_and_typed_options(self):
        self.seed()
        await self.api("train", id="c" * 32, target=None, code=409)
        await self.api("train", id="c" * 32, target=None, execute="test", code=400)
        await self.api("activate", version="a" * 64, expected=None, code=409)
        self.assertEqual((await self.local.get(self.b.base + bed_ai.API)).status_code, 404)
        self.assertEqual((await self.local.post(self.b.base + bed_ai.API, json={})).status_code, 404)
        self.assertEqual(
            (
                await self.local.post(bed_ai.API, json={}, headers={"origin": "https://other.invalid"})
            ).status_code,
            403,
        )
        await self.enable(self.remote, m.Trainer.id)
        self.b.printer.snapshot.return_value.update(state="RUNNING")
        await self.left.pull(f.B.id)
        self.assertTrue((await self.local.get(bed_ai.API)).json()["workers"][0]["busy"])
        self.b.printer.snapshot.return_value.update(state="FINISH")
        await self.left.pull(f.B.id)
        with patch.object(self.photos.ai, "unchanged", side_effect=[True, True, False]):
            r = await self.api("train", id="c" * 32, target=None)
            t = self.schedule.lookup(r["id"])
            await asyncio.wait_for(t.runner, 6)
            self.assertEqual(t.phase, "failed")
            self.assertIn("已变更", t.message)
        self.assertFalse(self.left.plugins.models.catalog())
        self.assertFalse(self.left.plugins.pending)
        self.assertFalse(self.right.plugins.pending)
