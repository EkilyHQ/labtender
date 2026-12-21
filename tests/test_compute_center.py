"""Real ASGI signing between temporary collectors. No printer commands."""
import asyncio
import io
import json
import time
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode

from fastapi import HTTPException

import bed_model
import compute
import compute_center as center
import compute_policy as rules
import compute_profile as perf
import filament_analysis as analysis
import host_plugins
import jobs
import slice_stats
import studio_report
import test_host_plugins as paired
from admin import persist
from test_compute import METRICS
from test_slice_stats import archive
from test_studio_report import record

SHA = sha256(archive()).hexdigest()
NAME = analysis.Analyzer.id
VIEW = "/manage/compute/center"
LIMITS = "/manage/compute/limits"


def scores(n):
    return dict(version=perf.PROFILE_VERSION, single=n, multi=n, ai=n)


def candidate(n, *, route="lan", kind=NAME, board=False, **extra):
    m = METRICS | {"profile": scores(n), "class": "board" if board else "workstation", "cpu": 0} | extra
    return dict(node="a"*32, name="node", provider=NAME, transport=route, compute=m, busy=False,
                capability=kind, analysisVersion=str(slice_stats.VERSION))


def plate(n=1):
    return analysis.Plate(SHA, n, slice_stats.VERSION, int(time.time()), len(archive()))


class Policy(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "profile.json"
        self.history = perf.Profile(self.path, persist)

    def test_hard_floors_tiers_and_tiny_files(self):
        def admitted(row, age, size=perf.MIB, rule=rules.ANALYSIS):
            return bool(rules.rank(row, rule, self.history, size, age)[0])

        for score, threshold in [(601, 0), (300, 60), (100, 300), (30, 900)]:
            if threshold:
                self.assertFalse(admitted(candidate(score), threshold-1))
            self.assertTrue(admitted(candidate(score), threshold))
        self.assertTrue(admitted(candidate(20, route="local"), 0, 200_000))
        self.assertFalse(admitted(candidate(20), 0, 200_000))
        for props in [dict(memory=127), dict(cpu=60), dict(free=599),
                      dict(limits=dict(rules.LIMITS, minMemory=8192))]:
            self.assertFalse(admitted(candidate(1000, route="local", **props), 10**7, 100))
        weak = rules.Policy(rules.Requirements(1, 1, 100), rules.TRAIN.weights, 1)
        self.assertFalse(admitted(candidate(1000, kind="bed-train", board=True), 999999, rule=weak))
        self.assertFalse(admitted(candidate(1000, kind="bed-train", memory=4095), 999999, rule=weak))
        self.assertFalse(admitted(candidate(299, kind="bed-train"), 999999, rule=rules.TRAIN))
        for score, age in [(800, 0), (500, 600), (300, 3600)]:
            self.assertTrue(admitted(candidate(score, kind="bed-train"), age, rule=rules.TRAIN))
        with self.assertRaises(ValueError):
            rules.Policy(rules.Requirements(), (1, 2), 1)
        with self.assertRaises(ValueError):
            rules.Policy(rules.Requirements(), rules.TRAIN.weights, 1, thresholds=((0, 1), (10, 2)))

    async def test_measurement_and_route_specific_learning_survive_restart(self):
        self.assertFalse(await self.history.measure(lambda: False))
        self.assertFalse(self.path.exists())
        self.assertTrue(await self.history.measure(lambda: True))
        self.assertEqual(perf.public(self.history.scores), self.history.scores)
        old = candidate(640)
        faster = candidate(940) | dict(node="b"*32)
        def eta(row, size=perf.MIB):
            return rules.rank(row, rules.ANALYSIS, self.history, size, 0, 3)[0][0]
        self.assertLess(eta(faster)["total"], eta(old)["total"])
        for n in (100, 50):
            await self.history.complete(faster["node"], NAME, "lan", perf.MIB, n, 3, .5)
        self.assertGreater(eta(faster)["total"], eta(old)["total"])
        self.assertEqual(eta(faster)["queue"], 3)
        self.assertEqual(eta(faster | dict(transport="tailscale"))["samples"], 0)
        self.assertEqual(eta(faster, 20*perf.MIB)["samples"], 0)
        self.history = perf.Profile(self.path, persist)
        self.assertEqual(self.history.today, 2)
        self.assertEqual(eta(faster)["samples"], 2)
        self.assertEqual(next(iter(self.history.series.values()))["seconds"], 85)
        self.assertNotIn("sha256", self.path.read_text())
        self.path.write_text("not json")
        broken = perf.Profile(self.path, persist)
        self.assertTrue(broken.warning)
        self.assertIsNone(broken.scores)
        self.assertFalse(broken.series)
        self.assertIsNone(compute.public(METRICS | dict(limits={"minMemory": 1})))
        self.assertNotIn("profile", compute.public(METRICS | dict(profile=scores(-1))))

    def test_untrusted_results_not_promoted(self):
        opts = plate().options()
        with self.assertRaises(analysis.Invalid):
            analysis.Analyzer().run(b"bad", opts, lambda *_: None)
        for v in (dict(version="0"), dict(plate="01"), dict(sha256="x"), dict(unsafe="shell")):
            with self.assertRaises(analysis.Invalid):
                analysis.Analyzer.validate(opts | v)
        result = slice_stats.analyze(archive(), SHA, 1)
        for v in (analysis.encode(opts | dict(plate="2"), result),
                  analysis.encode(opts, result | {"extra": 1}),
                  b"[]"*40000, b'{"detail":null}'):
            with self.assertRaises(ValueError):
                analysis.decode(v, opts)


class Cluster(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch("compute.resources", return_value=METRICS))
        self.enterContext(patch("compute.POLL", .01))
        await paired.Linked.asyncSetUp(self)
        self.a.printer.snapshot = self.b.printer.snapshot = lambda: dict(kind="3d", state="FINISH", online=True)
        self.pa, self.pb = self.left.plugins, self.right.plugins
        self.scheduler = self.pa.scheduler
        self.scheduler.profile.scores = scores(30)
        self.pb.scheduler.profile.scores = scores(950)
        self.service, self.db = self.pa.analysis, self.a.db
        self.assertTrue(self.pa.center_peers)

    async def asyncTearDown(self):
        for h in self.a, self.b:
            h.printer.client.publish.assert_not_called()

    async def enable(self):
        result = await self.remote.post("/manage/plugins", json=dict(id=NAME, action="enable"))
        self.assertEqual(result.status_code, 200, result.text)
        await self.left.pull(paired.B.id)

    async def test_dashboard_returns_local_while_scheduler_and_tabs_share_slow_worker(self):
        waiting, release = asyncio.Event(), asyncio.Event()
        original = self.left.file_request

        async def delayed(*args, **kwargs):
            waiting.set()
            await release.wait()
            return await original(*args, **kwargs)

        with patch.object(self.left, "file_request", side_effect=delayed) as reads:
            full = asyncio.create_task(self.pa.center.snapshot())
            try:
                async with asyncio.timeout(2):
                    await waiting.wait()
                    replies = await asyncio.gather(*(self.local.get(VIEW, headers={"X-Lab-View": "first"})
                                                      for _ in range(5)))
                for reply in replies:
                    own, peer = reply.json()["hosts"]
                    self.assertEqual(own["status"], "online")
                    self.assertEqual(peer["status"], "refreshing")
                    self.assertNotIn("summary", peer)
                self.assertFalse(full.done())
                self.assertEqual(reads.await_count, 1)
            finally:
                release.set()
                completed = await full
            self.assertEqual(completed["hosts"][1]["status"], "online")
            self.assertEqual((await self.local.get(VIEW)).json()["hosts"][1]["status"], "online")
            self.assertEqual(reads.await_count, 1)
            self.assertFalse(self.pa.center.pending)

    async def test_signed_offload_owner_storage_and_reuse_for_two_prints(self):
        record(self.db, 10, 50)
        record(self.db, 80, 120)
        self.assertFalse(self.pb.capabilities())
        self.assertTrue(self.pb.catalog()[-1]["localOnly"])
        await self.enable()
        self.pa.analysis_blocked = lambda: True  # collector printing, separate from control traffic
        with patch.object(slice_stats, "analyze", wraps=slice_stats.analyze) as parse:
            await self.service.tick()
            self.assertEqual(self.service.pending, 1)
            task = self.service.task
            await asyncio.wait_for(task.runner, 3)
            self.assertEqual(task.phase, "ready", task.message)
            self.assertEqual(task.node, self.b.local["nodeId"])
            self.assertEqual(task.attempts, 1)
            self.assertIsNone(task.data)
            await self.service.tick()
            self.assertEqual(self.service.pending, 0)
            self.assertEqual(self.scheduler.profile.today, 1)
            self.assertEqual(self.pb.scheduler.profile.today, 0)
            self.assertEqual(parse.call_count, 1)
            self.assertEqual(self.b.db.db.execute("SELECT count(*) FROM plate_stats").fetchone()[0], 0)
            result = studio_report.combine([studio_report.local(self.db, {})], 0, 0)["all"]
            self.assertEqual((result["finished"], result["grams"]["covered"]), (2, 2))
            record(self.b.db, 40, 70)
            await self.pb.analysis.tick()
            self.assertIsNone(self.pb.analysis.task)
            self.assertEqual(self.pb.analysis.reused, 1)
            self.assertEqual(parse.call_count, 1)
            self.assertEqual(self.b.db.db.execute(
                "SELECT sha,plate,version FROM plate_stats").fetchone()[:], plate().key)
            report = await self.local.get(VIEW)
            self.assertEqual(report.status_code, 200, report.text)
            doc = report.json()
            self.assertEqual([h["status"] for h in doc["hosts"]], ["online", "online"])
            self.assertEqual(doc["hosts"][1]["summary"]["reused"], 1)
            for private in ("private name", SHA, "sha256", "options", "camera", "links"):
                self.assertNotIn(private, report.text)

    async def test_two_origins_start_simultaneously_compute_once_and_reuse(self):
        record(self.db, 1, 20)
        record(self.b.db, 2, 24)
        services = self.service, self.pb.analysis
        gate = asyncio.Event()
        original = analysis.Work.cached
        arrivals = set()
        async def synchronize(work, *, claim):
            if claim:
                arrivals.add(work)
                if len(arrivals) == 2:
                    gate.set()
                await asyncio.wait_for(gate.wait(), 2)
            return await original(work, claim=claim)
        with (patch.object(analysis.Work, "cached", synchronize),
              patch.object(slice_stats, "analyze", wraps=slice_stats.analyze) as parse):
            await asyncio.gather(*(s.tick() for s in services))
            await asyncio.wait_for(asyncio.gather(*(s.task.runner for s in services)), 4)
        self.assertEqual(parse.call_count, 1)
        self.assertEqual(sum(s.reused for s in services), 1)
        self.assertEqual(sum(s.plugins.scheduler.profile.today for s in services), 1)
        for s in services:
            self.assertEqual(s.task.phase, "ready", s.task.message)
            self.assertTrue(s.ledger.cached(plate().options()))

    async def test_lower_id_starts_while_previous_negative_reply_is_in_flight(self):
        record(self.db, 1, 20)
        record(self.b.db, 2, 24)
        low, high = sorted((self.service, self.pb.analysis), key=lambda s: s.plugins.room.identity["nodeId"])
        miss, release = asyncio.Event(), asyncio.Event()
        first, second = high.reuse, low.reuse

        async def delay_response(*a, **kw):
            hit = await first(*a, **kw)
            if kw.get("wait") and not miss.is_set():
                miss.set()
                await asyncio.wait_for(release.wait(), 2)
            return hit

        async def later_start(*a, **kw):
            hit = await second(*a, **kw)
            if kw.get("wait"):
                release.set()
            return hit

        with (patch.object(high, "reuse", delay_response), patch.object(low, "reuse", later_start),
              patch.object(slice_stats, "analyze", wraps=slice_stats.analyze) as parse):
            await high.tick()
            await asyncio.wait_for(miss.wait(), 2)
            await low.tick()
            await asyncio.wait_for(asyncio.gather(low.task.runner, high.task.runner), 4)
        self.assertEqual(parse.call_count, 1)
        self.assertEqual(low.task.phase, "ready")
        self.assertEqual(high.reused, 1)

    async def test_commit_and_competing_status_share_archive_visibility(self):
        record(self.db, 1, 20)
        ledger = self.service.ledger
        job = ledger.next()[-1]
        opts = job.options()
        running = analysis.encode(opts, "running")
        self.assertEqual(ledger.cached(opts, claiming=True), running)
        raw = ledger.load(job)
        detail = analysis.Analyzer().run(raw, opts, lambda *_: None)
        data = analysis.decode(detail, opts)
        # The file was moved to the bin just before a reply arrived.
        with self.db.db as db:
            db.execute("INSERT INTO file_folders(id,name,parent) VALUES(1,'folder',0)")
            db.execute("INSERT INTO file_placements VALUES(?,1)", (job.sha,))
            db.execute("INSERT INTO hidden_folders VALUES(1,123)")
        self.assertFalse(ledger.store(job, data))
        self.assertIsNone(ledger.cached(opts, claiming=True))
        self.assertEqual(ledger.next()[0], 0)
        with self.db.db as db:
            db.execute("DELETE FROM hidden_folders")
        self.assertEqual(ledger.next()[0], 1)
        self.assertTrue(ledger.store(job, data))
        reply = ledger.cached(opts, claiming=True)
        self.assertEqual(analysis.decode(reply, opts), data)
        self.assertEqual(ledger.next()[0], 0)

    async def test_waiting_origin_takes_new_result_without_open_worker(self):
        record(self.db, 1, 20)
        record(self.b.db, 2, 24)
        self.pa.analysis_blocked = lambda: True
        await self.service.tick()
        task = self.service.task
        await self.pb.analysis.tick()
        await asyncio.wait_for(self.pb.analysis.task.runner, 2)
        self.service.work.probe_after = 0
        self.scheduler.notify()
        await asyncio.wait_for(task.runner, 2)
        self.assertEqual((task.phase,task.attempts,self.service.reused), ("ready", 0, 1))

    async def test_manual_slicing_still_applies_worker_hard_limits(self):
        await paired.Linked.dummy(self)
        for value in (None, METRICS | {"memory": 511}, METRICS | {"free": 767}):
            with patch.object(self.pb, "resources", return_value=value):
                response = await self.local.post(self.url + paired.STL, headers=paired.HEAD, content=paired.SAMPLE)
            self.assertEqual(response.status_code, 409)
            self.assertFalse(self.pb.items)

    async def test_waiting_is_lazy_and_retains_tier_across_restart(self):
        record(self.db, 10, 50)
        self.pa.analysis_blocked = lambda: True
        with patch.object(self.service.ledger, "load", wraps=self.service.ledger.load) as read:
            await self.service.tick()
            t = self.service.task
            await asyncio.sleep(.04)
            self.assertEqual(t.phase, "waiting")
            self.assertFalse(self.scheduler.pending)
            self.assertEqual(read.call_count, 0)
            jobs_waiting = (await self.local.get(VIEW)).json()["hosts"][0]["summary"]["tasks"]
            self.assertIn("设备任务", jobs_waiting[0]["reasons"][0])
            self.scheduler.cancel(t)
            await t.runner
            self.db.db.execute("UPDATE analysis_queue SET queued=queued-901")
            self.db.db.commit()
            service = analysis.Coordinator(self.pa, self.db)
            self.pa.analysis_blocked = lambda: False
            await service.tick()
            self.assertGreaterEqual(service.task.age(), 900)
            await asyncio.wait_for(service.task.runner, 3)
            self.assertEqual(service.task.phase, "ready", service.task.message)
            self.assertEqual(service.task.node, self.a.local["nodeId"])

    async def test_measurement_guards_and_automatic_first_score(self):
        p = self.pb
        self.b.printer.snapshot = lambda: dict(kind="3d", state="UNKNOWN", online=False)
        self.assertFalse(p.idle())
        self.assertEqual(p.measure_reason(), "")
        with patch.object(p, "control_busy", return_value=True):
            self.assertTrue(p.measure_reason())
        for field, value in [("cpu", 99), ("memory", 1), ("free", 1)]:
            with patch.object(p, "resources", return_value=METRICS | {field: value}):
                self.assertTrue(p.measure_reason())
        with patch.object(p, "resources", return_value=METRICS | {"free": 150}), \
                patch("host_plugins.shutil.disk_usage") as disk:
            disk.return_value.free = 5600 << 20
            self.assertEqual(p.measure_reason(), "")
            disk.assert_called_with(p.path.parent)
            disk.return_value.free = 512 << 20
            self.assertIn("档案", p.measure_reason())
            self.assertFalse(p.idle())
        for state in ("PAUSE", "RUNNING", "PREPARE"):
            self.b.printer.snapshot = lambda: dict(kind="3d", state=state, online=True)
            self.assertTrue(p.measure_reason())
        self.b.printer.snapshot = lambda: dict(kind="3d", state="UNKNOWN", online=False)
        profile = p.scheduler.profile
        profile.scores = None
        with patch.object(perf, "benchmark", return_value=scores(65)) as bench:
            task = asyncio.create_task(p.maintain())
            try:
                async with asyncio.timeout(9):
                    while not profile.scores or profile.measuring:
                        await asyncio.sleep(.05)
                self.assertEqual(profile.scores, scores(65))
                bench.assert_called_once()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_analysis_reserves_data_disk_instead_of_tmpfs(self):
        await self.enable()
        with patch.object(self.pb, "resources", return_value=METRICS | {"free": 72}), \
                patch("host_plugins.shutil.disk_usage") as disk:
            disk.return_value.free = 4800 << 20
            self.assertEqual(self.pb.capabilities()[0]["compute"]["free"], 4800)
            self.assertEqual(self.pb.worker_resources("slice", self.pb.resources())["free"], 72)
            disk.return_value.free = 599 << 20
            self.assertEqual(self.pb.capabilities()[0]["compute"]["free"], 599)
            disk.side_effect = OSError()
            self.assertIsNone(self.pb.capabilities()[0]["compute"])

    async def test_analysis_skips_only_inactive_offline_3d(self):
        row = dict(kind="3d", state="UNKNOWN", online=False)
        self.b.printer.snapshot = lambda: row.copy()
        self.assertTrue(self.pb.blocked("bed-train"))
        self.assertFalse(self.pb.blocked("filament-analysis"))
        for change in (dict(state="RUNNING"), dict(state="PAUSE"), dict(online=True),
                       dict(kind="photo"), dict(state=None), dict(transferring=True), dict(connection="stale")):
            self.b.printer.snapshot = lambda: row | change
            self.assertTrue(self.pb.blocked("filament-analysis"), change)
        self.b.printer.snapshot = lambda: row.copy()
        with patch.object(self.b.printer, "data", {"gcode_state": "RUNNING"}, create=True):
            self.assertTrue(self.pb.blocked("filament-analysis"))
        with patch.object(self.pb, "control_busy", return_value=True):
            self.assertTrue(self.pb.blocked("filament-analysis"))

    async def test_remote_measurement(self):
        target = {"node": self.b.local["nodeId"]}
        url = "/manage/compute/measure"
        self.b.printer.snapshot = lambda: dict(kind="3d", state="UNKNOWN", online=False)
        self.assertTrue(self.pb.training_blocked())
        profile = self.pb.scheduler.profile
        profile.scores = None
        with patch.object(perf, "benchmark", return_value=scores(72)) as bench:
            self.assertEqual((await self.local.post(compute.MEASURE, json=target)).status_code, 404)
            self.assertEqual((await self.local.post(self.b.base + compute.MEASURE, json=target)).status_code, 404)
            res = await self.local.post(url, json=target)
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(profile.scores, scores(72))
            self.assertEqual(self.scheduler.profile.scores, scores(30))
            self.assertGreater(profile.measured_at, 0)
            self.assertEqual(perf.Profile(profile.path, persist).measured_at, profile.measured_at)
            bench.return_value = scores(83)
            self.assertEqual((await self.local.post(url, json=target)).status_code, 200)
            self.assertEqual(profile.scores, scores(83))
            self.pb.limits["offload"] = False
            self.assertNotEqual((await self.local.post(url, json=target)).status_code, 200)
            self.pb.limits["offload"] = True
            profile.measuring = True
            self.assertEqual((await self.local.post(url, json=target)).status_code, 409)
            profile.measuring = False
            self.b.printer.snapshot = lambda: dict(kind="3d", state="RUNNING", online=False)
            self.assertEqual((await self.local.post(url, json=target)).status_code, 409)
            self.assertEqual(bench.call_count, 2)

    async def test_permissions_host_limits_and_legacy_peer(self):
        self.assertEqual((await self.local.get(compute.SUMMARY)).status_code, 404)
        self.assertEqual((await self.local.get(self.b.base + compute.SUMMARY)).status_code, 404)
        self.assertEqual((await self.local.post(self.b.base + LIMITS, json={})).status_code, 404)
        self.assertEqual((await self.local.post(LIMITS, json=dict(rules.LIMITS, maxCpu=True))).status_code, 400)
        limits = dict(rules.LIMITS, offload=False, minDisk=10000)
        self.assertEqual((await self.remote.post(LIMITS, json=limits)).json(), limits)
        self.assertEqual(host_plugins.Plugins(self.right.path.parent, self.right, persist).limits, limits)
        await self.enable()
        receipt = plate().options()
        ident = compute.WORK + "/" + "a"*32
        with patch("host_plugins.shutil.disk_usage") as disk, self.assertRaises(HTTPException) as err:
            disk.return_value.free = 9999 << 20
            await self.left.file_request(paired.B.id, ident, 8192, body=archive(), query=urlencode(receipt))
        self.assertEqual(err.exception.status_code, 409)
        self.assertFalse(self.pb.items)
        self.b.legacy = True
        await self.left.pull(paired.B.id)
        doc = (await self.local.get(VIEW)).json()
        self.assertEqual(doc["hosts"][1]["status"], "unsupported")
        self.assertNotIn("summary", doc["hosts"][1])

    async def test_queued_training_never_moves_to_board_or_exposes_photos(self):
        ident = "b"*32
        job = self.scheduler.launch(ident, {"provider": bed_model.Trainer.id, "camera": "a"*64},
                                    b"secret", age=10**6)
        await asyncio.sleep(.025)
        self.assertEqual(job.attempts, 0)
        self.assertIsNone(job.expires)
        self.assertEqual(center.describe(job).minimum, 300)
        self.assertNotIn("secret", (await self.local.get(VIEW)).text)
        self.scheduler.cancel(job)
        await job.runner

    async def test_priority_aging_and_exclusive_reservation(self):
        await self.enable()
        row = candidate(950)
        proposals = [dict(row, transport="lan", node=self.b.local["nodeId"])]
        options = plate().options()
        urgent = compute.Task("b"*32, options, SHA, None, capability=NAME,
                              policy=rules.SLICE, size=perf.MIB)
        deferred = compute.Task("c"*32, options, SHA, None, capability=NAME,
                                policy=rules.ANALYSIS, size=perf.MIB)
        self.scheduler.tasks = {t.id: t for t in (urgent, deferred)}
        with patch.object(self.pa, "choices", return_value=proposals):
            self.assertEqual(list(self.scheduler.plan()), [urgent.id])
            deferred.created -= 951
            self.assertEqual(list(self.scheduler.plan()), [deferred.id])
            deferred.claimed, deferred.node = True, proposals[0]["node"]
            self.assertFalse(self.scheduler.plan())
        self.scheduler.tasks.clear()

    async def test_known_near_completion_forecast_never_grants_a_busy_slot(self):
        fast = candidate(990) | dict(node="a"*32, name="Mac", busy=True)
        slow = candidate(120) | dict(node="b"*32, name="Pi")
        now = time.monotonic()
        running = compute.Task("a"*32, plate().options(), SHA, None, capability=NAME,
                               policy=rules.ANALYSIS, size=perf.MIB, claimed=True,
                               node=fast["node"], started=now-4, phase="analyzing",
                               estimate=dict(total=106, queue=100))
        other = compute.Task("b"*32, plate().options(), SHA, None, capability=NAME,
                             policy=rules.ANALYSIS, size=10*perf.MIB, created=now-901)
        self.scheduler.tasks = {x.id: x for x in (running, other)}
        with patch.object(self.pa, "choices", return_value=[fast, slow]):
            self.assertFalse(self.scheduler.plan())
            self.assertIn("更早完成", other.reasons[0]["reason"])
            self.assertFalse(other.claimed)
            running.phase = "reconnecting"
            self.assertEqual(self.scheduler.plan()[other.id][0], slow)
            running.phase = "analyzing"
            fast["compute"]["memory"] = 14
            self.assertEqual(self.scheduler.plan()[other.id][0], slow)
            fast["compute"]["memory"] = 4096
            other.forecast_until = now-1
            self.assertEqual(self.scheduler.plan()[other.id][0], slow)
            running.claimed = False
            running.expires = now + 600
            fast["busy"] = False
            self.assertEqual(self.scheduler.plan()[other.id][0], fast)
        self.scheduler.tasks.clear()

    async def test_offload_policy_and_control_busy_block_reads_even_with_tiny_file(self):
        await self.enable()
        record(self.db, 10, 50)
        self.pa.limits = dict(rules.LIMITS, offload=False)
        self.pa.analysis_blocked = lambda: True
        with patch.object(self.service.ledger, "load", wraps=self.service.ledger.load) as read:
            await self.service.tick()
            item = self.service.task
            await asyncio.sleep(.03)
            self.assertIn("已关闭归档外发", str(item.reasons))
            self.pa.limits = rules.LIMITS.copy()
            self.pa.control_busy = lambda: True
            self.scheduler.notify()
            await asyncio.sleep(.03)
            self.assertIn("等待设备操作", str(item.reasons))
            self.assertEqual(read.call_count, 0)
            self.pa.control_busy = lambda: False
            self.scheduler.notify()
            await asyncio.wait_for(item.runner, 2)
            self.assertEqual(item.phase, "ready")
            self.assertEqual(read.call_count, 1)

    async def test_parent_in_trash_does_not_show_pending_or_distribute(self):
        record(self.db, 10, 50)
        with self.db.db as db:
            db.execute("INSERT INTO file_folders(id,name,parent) VALUES(1,'parent',0)")
            db.execute("INSERT INTO file_folders(id,name,parent) VALUES(2,'child',1)")
            db.execute("INSERT INTO file_placements VALUES(?,2)", (SHA,))
            db.execute("INSERT INTO hidden_folders VALUES(1,123)")
        self.assertFalse(studio_report.local(self.db, {}).rows[0].pending)
        await self.service.tick()
        self.assertEqual(self.service.pending, 0)
        with self.db.db as db:
            db.execute("DELETE FROM hidden_folders")
        self.assertTrue(studio_report.local(self.db, {}).rows[0].pending)
        self.assertEqual(self.service.ledger.next()[0], 1)

    async def test_corrupt_or_removed_inputs_cannot_be_published(self):
        record(self.db, 10, 50)
        ledger = self.service.ledger
        n, _, _, work = ledger.next()
        self.assertEqual(n, 1)
        with self.db.db as db:
            db.execute("UPDATE slice_files SET content=x'00' WHERE sha=?", (SHA,))
        with self.assertRaises(compute.Failed):
            ledger.load(work)
        self.assertFalse(ledger.store(work, "null", reused=True))
        with self.db.db as db:
            db.execute("UPDATE slice_files SET content=zeroblob(?) WHERE sha=?", (work.size, SHA))
        self.assertFalse(ledger.store(work, "null", reused=True))
        with self.db.db as db:
            db.execute("DELETE FROM slice_files WHERE sha=?", (SHA,))
        self.assertFalse(ledger.valid(work))
        self.assertFalse(ledger.store(work, "null"))
        self.assertIsNone(ledger.cached(plate().options()))
        self.assertEqual(ledger.next()[0], 0)
