"""No live hosts or broker. Test the stream and studio trust boundaries."""
import asyncio
import json
import time
import unittest
from unittest.mock import patch

import mesh
import mesh_feed
import shared_devices
import studio_telemetry as live
import test_membership as club
from test_studio_center import Lab
from test_studio_devices import hardware, virtual


class Encoding(unittest.TestCase):
    def test_nested_delta_roundtrip_and_mixed_versions(self):
        data = dict(devices=[], timestamp=1, studio=dict(version=1, hosts=[
            dict(path=["one"], seal="a", sample={"at": 7, "age": .1},
                 devices=[dict(id="p", progress=1, remaining=6, panels=["camera"])]),
            dict(path=["two"], seal="b", devices=[])]))
        sender = mesh.StatusEncoder(True, relay=True)
        old_sender = mesh.StatusEncoder(True)
        base = None
        for seq in range(66):
            host = data["studio"]["hosts"][0]
            if seq == 1:
                host["devices"][0].pop("remaining")
            if seq == 2:
                host["path"] = ["different"]
            data["timestamp"] += 1
            host["devices"][0]["progress"] += 1
            host["sample"]["at"] += 2
            packet = json.loads(sender.encode(data))
            self.assertNotIn("hosts", json.loads(old_sender.encode(data)))
            if seq == 1:
                self.assertEqual(packet["hosts"][0][1]["rows"], [[0, {"progress": 3}, ["remaining"]]])
            if seq == 2:
                self.assertIn("studio", packet["changes"])
            self.assertEqual("full" in packet, seq % 60 == 0)
            base = mesh.merge_status(base, packet, seq)
            self.assertEqual(base, data)
        with self.assertRaises(ValueError):
            mesh.merge_status(base, dict(seq=66, changes={}, removed=[], hosts=[[2, {}]]), 66)

    def test_diagnostics_are_bounded_and_carry_only_timing_metadata(self):
        trace = mesh_feed.Timing()
        for n in range(540):
            trace.mark("collect", stamp=n, age=.1)
        self.assertEqual(len(trace.events), 512)
        trace.mark("loss", "a", error="TimeoutError")
        trace.mark("loss", "a", error="ReadError")
        trace.mark("receive", "a", stamp=542, clock=dict(session="a"*16, number=2), age=.2)
        self.assertIn("restoredAfter", trace.events[-1])
        sample = dict(at=time.time(), age=.5, clock=dict(session="a"*16, number=3))
        data = {"hosts": [dict(path=["b"], devices=[{"task":"private"}], sample=sample)]}
        trace.advertised("a", data)
        trace.advertised("a", data)
        restricted = trace.report({"a"})
        self.assertFalse(any(event.get("source") for event in restricted))
        full = trace.report({"a", "b"})
        self.assertEqual(sum(event["phase"] == "send" for event in full), 1)
        self.assertNotIn("private", json.dumps(full))
        self.assertNotIn("clock", mesh.studio.forwarded_sample(dict(sample, clock={"session":"bad"})))
        self.assertEqual(mesh.studio.forwarded_sample(sample)["clock"], sample["clock"])

    def test_detector_uses_interarrival_and_bounded_backoff(self):
        cadence = mesh_feed.Cadence()
        normal = cadence.observe(2)
        self.assertGreater(normal, 2)
        self.assertLess(normal, 4)
        self.assertGreater(cadence.observe(6), normal)
        self.assertLess(cadence.observe(15), mesh_feed.FRESH)
        with patch("mesh_feed.random.uniform", side_effect=lambda _low, high: high):
            self.assertEqual(mesh_feed.retry_delay(5, 10, now=150), 1.5)
            self.assertEqual(mesh_feed.retry_delay(5, 10, now=200), 16)

    def test_received_fields_cannot_grant_a_display_role(self):
        row, = shared_devices.aggregate([], [{"id":"bad", "telemetryOnly":True}], {}, "local")
        self.assertNotIn("telemetryOnly", row)


class Feeds(Lab):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        club.create(self.a)
        for room in (self.b, self.c, self.d):
            club.enroll(self.a, room)
        await self.poll()

    async def test_secondary_view_does_not_redirect_commands(self):
        room = self.d
        node = self.a.identity["nodeId"]
        now = time.time()
        room.quality["a"] = dict(stamp=now - 7, delay=0, gaps=0)
        self.assertTrue(room.connected("a"))
        for gateway, age in (("b", 9), ("c", 1)):
            room.studio.learned[gateway][node].sample = dict(stamp=now-age, delay=0, gaps=0)
        self.assertNotIn(node, room.members())
        self.assertEqual(room.members(telemetry=True)[node].route.nodes[1], "c"*32)
        self.assertEqual(room.replica_target("a"), "a")
        normal = next(d for d in room.device_sources() if d[0] == node)
        dashboard = next(d for d in room.device_sources(dashboard=True) if d[0] == node)
        self.assertIsNone(normal[4])
        self.assertEqual(dashboard[4], "c"*32)
        room.quality["c"] = dict(stamp=now, interrupted=True, delay=0, gaps=0)
        self.assertNotIn(node, room.members(telemetry=True))
        room.quality.clear()
        self.assertNotIn(node, room.members(telemetry=True))

    async def test_pushed_directory_does_not_extend_or_overwrite_direct_sample(self):
        r = self.b
        args = "a", r.visible["a"], r.here, r.links["a"]
        clock = dict(session="e"*16, number=5, age=.05)
        data = dict(devices=r.snapshots["a"], sampleClock=clock, timestamp=time.time())
        self.assertTrue(await r.accept_status(*args, mesh.encode_status(data), None, preflight=True))
        quality, seen = r.quality["a"].copy(), r.reachable["a"]
        directory = self.a.studio.advertise("b")
        wire = mesh.encode_status(dict(data, devices=[], studio=directory, relayOnly=True))
        signal = r.feed.changed
        self.assertFalse(await r.accept_status(*args, wire, None, preflight=True))
        with patch.object(r.workspace, "receive") as receive:
            self.assertTrue(await r.accept_status(*args, wire, None, stream=True))
            receive.assert_not_called()
        self.assertTrue(signal.is_set())
        self.assertEqual((r.quality["a"], r.reachable["a"]), (quality, seen))
        self.assertEqual(r.snapshots["a"], data["devices"])
        self.assertIn("d"*32, r.studio.learned["a"])
        r.quality["a"]["seen"] -= 11
        self.assertFalse(await r.accept_status(*args, wire, None, stream=True))

    async def test_subscribers_wake_together_and_cancellation_leaves_no_waiters(self):
        f = self.a.feed
        catalog = asyncio.Event()
        event = f.changed
        tasks = [asyncio.create_task(mesh_feed.wait_for_change(event, timeout=2, views=catalog))
                 for _ in range(3)]
        await asyncio.sleep(.02)
        tasks[0].cancel()
        f.notify()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), .5)
        self.assertTrue(tasks[0].cancelled())
        self.assertFalse(f.changed.is_set())
        self.assertFalse(catalog._waiters)


class IndependentReadings(Lab):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.ca, self.cb, self.cc = await self.start()
        hw = hardware()
        self.ca.config["devices"] = [hw]
        self.printer = virtual(hw)
        self.ca.printers[:] = [self.printer]
        self.cb.printers.clear()
        self.cc.printers.clear()
        await self.ca.devices.tick()
        await self.converge()
        self.key = shared_devices.fingerprint(hw)
        self.send = live.Live(self.a, 4222, "not-a-real-token")
        self.view = live.Live(self.c, 4222, "not-a-real-token")
        self.assertTrue(self.send.refresh() and self.view.refresh())
        self.topic = live.subject(self.ca.log.group, self.ca.me)
        self.report = dict(physical=self.key, revision=self.ca.state.devices[self.key]["revision"],
                           state="RUNNING", progress=55, updated=time.time() - 1)
        self.frame = dict(rows=[self.report], number=1, session="a"*16, age=0, stamp=time.time()-.5)

    def packet(self, body=None, to=None, purpose=live.PURPOSE):
        return self.send.channel.packet(to or self.cc.me, purpose, self.frame if body is None else body)[0]

    def row(self, view=None, **extras):
        d = dict(studioPhysical=self.key, online=False, printQueue=dict(revision=8))
        d.update(extras)
        (view or self.view).display([d])
        return d

    async def test_no_leak_or_control_authority_and_no_replay(self):
        packet = self.packet()
        self.assertNotIn(self.key.encode(), packet)
        before = self.c.reachable.copy()
        self.assertTrue(self.view.receive(self.topic, packet))
        self.assertFalse(self.view.receive(self.topic, packet))
        self.assertFalse(self.view.receive(self.topic, self.packet()))
        row = self.row()
        self.assertTrue(row["telemetryOnly"])
        self.assertEqual((row["lastState"], row["progress"]), ("RUNNING", 55))
        self.assertFalse(row["online"] or row.get("jobId") or row.get("canReprint"))
        self.assertTrue(row["printQueue"]["readOnly"])
        self.assertEqual(self.c.reachable, before)
        self.assertNotIn("telemetryOnly", self.row(online=True))
        self.assertNotIn("telemetryOnly", self.row(updated=time.time()))
        self.printer.client.publish.assert_not_called()

    async def test_wrong_recipient_purpose_epoch_and_malformed_payloads(self):
        cases = [self.packet(to=self.cb.me), self.packet(purpose="compute"),
                 self.packet(dict(self.frame, stamp=time.time()-12)),
                 self.packet(dict(self.frame, age=20)),
                 self.packet(dict(self.frame, rows=[self.report | {"revision": 42}])),
                 self.packet(dict(self.frame, rows=[self.report | {"command": "print"}])),
                 self.packet(dict(self.frame, rows=[self.report | {"progress": 101}])),
                 b"invalid"]
        for packet in cases:
            self.assertFalse(self.view.receive(self.topic, packet))
        self.assertFalse(self.view.receive("unknown", self.packet()))
        self.assertNotIn("telemetryOnly", self.row())

    async def test_small_positive_clock_skew_is_bounded_by_the_signed_frame(self):
        now = time.time()
        with patch.object(live.time, "time", return_value=now):
            def packet(lead, updated):
                return self.packet(dict(self.frame, stamp=now+lead,
                                        rows=[dict(self.report, updated=now+updated)]))

            self.assertFalse(self.view.receive(self.topic, packet(.251, .013)))
            self.assertFalse(self.view.receive(self.topic, packet(.012, .013)))
            self.assertTrue(self.view.receive(self.topic, packet(.04, .013)))
            shown = self.row()
            self.assertTrue(shown["telemetryOnly"])
            self.assertFalse(shown["online"])
            self.assertAlmostEqual(shown["updated"], now-.027, places=5)
            self.assertLess(self.view.frames[self.ca.me]["expires"]-time.monotonic(), 10)
            self.assertFalse(self.view.receive(self.topic, packet(.04, .013)))

    async def test_monotonic_expiry_restart_and_revocation(self):
        self.assertTrue(self.view.receive(self.topic, self.packet()))
        self.assertTrue(self.row()["telemetryOnly"])
        self.view.frames[self.ca.me]["expires"] = time.monotonic() - 1
        for reader in (self.view, live.Live(self.c, 4222, "not-a-real-token")):
            row = self.row(reader)
            self.assertNotIn("telemetryOnly", row)
            self.assertEqual(row["progress"], 55)
        pending = self.packet()
        club.remove(self.c, self.a)
        self.assertFalse(self.view.receive(self.topic, pending))
        self.assertNotIn("progress", self.row())

    async def test_paused_verified_identity_and_reading_revision(self):
        self.assertTrue(self.view.receive(self.topic, self.packet()))
        self.assertTrue(self.row()["telemetryOnly"])
        with patch.dict(self.c.state, paused=True):
            self.assertFalse(self.view.refresh())
            self.assertNotIn("progress", self.row())
        self.c.deny_snapshot("a", self.c.links["a"])
        self.assertFalse(self.view.receive(self.topic, self.packet()))
        self.assertNotIn("progress", self.row())

    async def test_payload_is_minimal_even_with_pending_job_and_private_configuration(self):
        with patch.dict("os.environ", LABTENDER_DEMO="1"):
            from app import Collected
        now = time.time()
        payload = self.send.local(Collected(time.monotonic(), timestamp=now, devices=[
            dict(id="test", updated=now, online=True, task="do not send", state="RUNNING",
                 progress=55, jobId="never", errors=[], serial="secret", printQueue={"items": [1]})]))
        self.assertEqual(payload["rows"], [dict(self.report, updated=now)])
        self.printer.state_updated -= 60
        self.assertEqual(self.send.local(Collected(time.monotonic(), timestamp=now, devices=[
            dict(id="test", updated=now, online=True, state="RUNNING", progress=55)]))["rows"], [])


    async def test_only_requested_local_health_includes_current_member_timings(self):
        self.assertTrue(self.view.receive(self.topic, self.packet()))
        async with self.hosts["c"].browser() as browser:
            plain = await browser.get("/manage/studio/health")
            self.assertNotIn("timing", plain.json())
            health = await browser.get("/manage/studio/health?timing=1")
            self.assertEqual(health.status_code, 200)
            timings = health.json()["timing"]
            self.assertEqual(timings[-1]["phase"], "nats")
            self.assertNotIn(self.key, json.dumps(timings))
            self.assertNotIn(self.view.token, json.dumps(timings))
            self.assertNotIn("progress", json.dumps(timings))

    async def test_final_progress_survives_real_restart_without_a_route(self):
        self.assertTrue(self.view.receive(self.topic, self.packet()))
        self.assertTrue(self.row()["telemetryOnly"])
        later = self.report | {"progress": 56, "updated": time.time() - .25}
        frame = dict(self.frame, rows=[later], number=2, stamp=time.time() - .1)
        self.assertTrue(self.view.receive(self.topic, self.packet(frame)))
        self.assertEqual(self.row()["progress"], 56)
        self.view.frames[self.ca.me]["expires"] = time.monotonic() - 1
        self.assertNotIn("telemetryOnly", self.row())
        self.cc.disconnect()
        self.c = club.reboot(self, "c")
        self.wire("c", "c")
        self.assertFalse(self.c.connected("a"))
        view = live.Live(self.c, 4222, "not-a-real-token")
        row = self.row(view)
        self.assertNotIn("telemetryOnly", row)
        self.assertEqual((row["progress"], row["lastState"]), (56, "RUNNING"))
        self.assertFalse(row["online"] or row["canReprint"])
        self.assertTrue(row["printQueue"]["readOnly"])

    async def test_corrupt_optional_value_and_oversized_message_do_not_hide_the_dashboard(self):
        self.cc.vault.put("telemetry-last", self.key, {"member": self.ca.me})
        d = self.row()
        self.assertFalse(d["online"])
        self.assertNotIn("progress", d)
        self.assertFalse(self.view.receive(self.topic, b"x" * (live.LIMIT + 1)))
        self.assertTrue(self.view.receive(self.topic, self.packet()))
        self.assertTrue(self.row()["telemetryOnly"])

    async def test_recent_broker_keeps_fast_bounded_retries_after_restart(self):
        from nats.aio.client import Client
        delays = []
        delay = mesh_feed.retry_delay

        def retry(count, last):
            delays.append(delay(count, last))
            if len(delays) == 7:
                raise asyncio.CancelledError
            return 0

        with patch.object(Client, "connect", side_effect=[None] + [ConnectionRefusedError()] * 6), \
             patch.object(Client, "close"), patch.object(self.view, "session"), \
             patch.object(mesh_feed, "retry_delay", side_effect=retry), \
             patch("mesh_feed.random.uniform", side_effect=lambda low, high: high):
            with self.assertRaises(asyncio.CancelledError):
                await self.view.run()
        self.assertEqual(len(delays), 7)
        self.assertLessEqual(max(delays), 1.5)

    async def test_disallowed_paths_and_invalid_configuration_do_not_start(self):
        home = self.c.path.parent
        config = home / "live-nats.json"
        self.assertIsNone(live.configured(self.c, home))
        spec = dict(port=4222, token="not-a-real-token")
        for obj in (dict(spec, host="anywhere"), dict(spec, token="abc"), dict(spec, port=True),
                    dict(spec, port=70000), [], "bad"):
            config.write_text(json.dumps(obj))
            with self.assertLogs(live.log, level="WARNING") as records:
                self.assertIsNone(live.configured(self.c, home))
            self.assertNotIn(spec["token"], str(records.output))
        config.write_text(json.dumps(spec))
        self.assertIsInstance(live.configured(self.c, home), live.Live)
        with patch.object(type(self.c), "overlay_only", property(lambda _: True)):
            self.assertFalse(self.view.refresh())
            self.assertFalse(self.view.receive(self.topic, self.packet()))
