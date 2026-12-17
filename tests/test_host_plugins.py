"""Two in-process hosts. Only the explicit optional smoke test runs a real slicer."""

import asyncio
import hashlib
import io
import json
import os
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from test_mesh import A, B, Host, choice
from test_new_jobs import sliced

import bambu_slicer as bambu
import host_plugins as plugins
import shared_devices as devices
import software_update
from admin import persist

ID = "f" * 32
JOB = plugins.PREFIX + "/" + ID
STL = "?provider=bambu-studio&model=A1&format=stl&diameter=0.4&color=0078FF&bed=textured&plate=1"
HEAD = {"content-type": "application/octet-stream"}
SAMPLE = b"solid test\nendsolid test"
ENABLE = {"id": "bambu-studio", "action": "enable"}


class Dummy(bambu.BambuStudio):
    def __init__(self):
        self.presets = [dict(model="A1", diameter="0.4", quality="0.20mm Standard")]

    def prepare(self, folder, raw, options):
        bambu.check_stl(raw)
        return ["test"], None

    def verify(self, folder, options, expected):
        data = (folder / bambu.OUTPUT).read_bytes()
        return dict(size=len(data), sha256=hashlib.sha256(data).hexdigest(), plate=2)


class Linked(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.a, self.b = [
            Host(Path(self.enterContext(tempfile.TemporaryDirectory())), h, n)
            for h, n in [(A, "a"), (B, "b")]
        ]
        self.left, self.right = self.a.room, self.b.room
        for host in self.a, self.b:
            self.addCleanup(host.db.db.close)
            self.addAsyncCleanup(host.room.plugins.close)
        self.a.connect(self.b)
        self.b.connect(self.a)
        for room, other in [(self.left, B), (self.right, A)]:
            await room.probe(other)
            room.change(choice(room.status()["peers"][0]))
        await self.left.pull(B.id)
        await self.right.pull(A.id)
        self.local = await self.enterAsyncContext(self.a.browser())
        self.remote = await self.enterAsyncContext(self.b.browser())
        self.url = self.b.base + JOB

    async def dummy(self):
        self.enterContext(patch.dict(plugins.PROVIDERS, {"bambu-studio": Dummy}))
        result = await self.remote.post("/manage/plugins", json=ENABLE)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()[0]["available"])
        await self.left.pull(B.id)

    async def test_installation_lifecycle_local_only(self):
        self.assertFalse((await self.remote.get("/manage/plugins")).json()[0]["installed"])
        self.assertEqual((await self.local.get("/manage/slicing")).json(), [])
        self.assertEqual(
            (await self.local.post(self.b.base + "/manage/plugins", json=ENABLE)).status_code, 404
        )
        self.assertEqual(
            (await self.remote.post("/manage/plugins", json=ENABLE | {"exe": "any"})).status_code, 400
        )
        self.assertEqual(
            (await self.local.post(self.url + STL, headers=HEAD, content=SAMPLE)).status_code, 409
        )
        await self.dummy()
        workers = (await self.local.get("/manage/slicing")).json()
        self.assertEqual([d["transport"] for d in workers], ["tailscale"])
        self.assertNotIn("path", json.dumps(workers))
        fresh = plugins.Plugins(self.right.path.parent, self.right, persist)
        self.assertTrue(fresh.catalog()[0]["enabled"])
        for act in ["disable", "enable", "refresh", "remove"]:
            result = (await self.remote.post("/manage/plugins", json=ENABLE | {"action": act})).json()[0]
            self.assertEqual(result["enabled"], act in ("enable", "refresh"))
            self.assertEqual(result["installed"], act != "remove")
        await self.left.pull(B.id)
        self.assertEqual((await self.local.get("/manage/slicing")).json(), [])

    async def test_job_scopes_and_idempotency(self):
        await self.dummy()
        gate = asyncio.Event()
        data = sliced()

        async def synthesize(argv, folder, job):
            await gate.wait()
            (folder / bambu.OUTPUT).write_bytes(data)

        dispatch = self.enterContext(patch("host_plugins.run_cli", side_effect=synthesize))
        queue = self.a.db.print_queues(["test"])
        for i in range(2):
            r = await self.local.post(self.url + STL, headers=HEAD, content=SAMPLE)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["inputSha256"], hashlib.sha256(SAMPLE).hexdigest())
        self.assertEqual((await self.remote.get(JOB)).status_code, 404)
        self.assertEqual(
            (await self.local.post(self.url + STL, headers=HEAD, content=SAMPLE + b"X")).status_code, 409
        )
        self.assertEqual(
            (await self.remote.post("/manage/plugins", json=ENABLE | {"action": "disable"})).status_code,
            409,
        )
        gate.set()
        await self.right.plugins.items[ID].task
        r = await self.local.get(self.url)
        self.assertEqual(r.json()["phase"], "ready", r.text)
        self.assertEqual((await self.local.get(self.url + "/download")).content, data)
        self.assertEqual(dispatch.call_count, 1)
        self.assertEqual((await self.local.post(self.url + "/cancel", json={})).status_code, 200)
        self.assertEqual((await self.local.get(self.url)).status_code, 404)
        self.assertEqual(self.a.db.print_queues(["test"]), queue)
        self.a.printer.client.publish.assert_not_called()
        self.b.printer.client.publish.assert_not_called()

    async def test_only_strict_inputs_and_revocation(self):
        await self.dummy()
        for query in (
            STL + "&binary=other",
            STL + "&plate=2",
            STL.replace("0.4", "0.7"),
            STL.replace("A1", "../"),
            STL.replace("textured", "custom"),
        ):
            self.assertEqual(
                (await self.local.post(self.url + query, headers=HEAD, content=SAMPLE)).status_code, 400
            )
        await self.local.post(self.url + STL, headers=HEAD, content=b"not stl")
        await self.right.plugins.items[ID].task
        self.assertEqual((await self.local.get(self.url)).json()["phase"], "failed")
        self.right.change(choice(self.right.status()["peers"][0], "remove"))
        self.assertFalse(self.right.plugins.items)

    async def test_failure_never_exposes_partial_output_or_holds_updates(self):
        await self.dummy()
        for n, case in enumerate(("space", "timeout", "invalid")):
            ident = str(n) * 32
            path = self.url.replace(ID, ident)

            async def simulate(argv, folder, item):
                (folder / bambu.OUTPUT).write_bytes(b"partial")
                if case == "timeout":
                    raise TimeoutError
                raise RuntimeError("sensitive path")

            with (
                # Admission passed, then the temp disk filled before execution.
                patch("compute.resources", return_value=dict(
                    version=1, cores=4, cpu=10, memory=2048, free=2048)),
                patch(
                    "host_plugins.shutil.disk_usage",
                    return_value=SimpleNamespace(free=0 if case == "space" else 2**30),
                ),
                patch("host_plugins.run_cli", side_effect=simulate) as cli,
            ):
                result = await self.local.post(path + STL, headers=HEAD, content=SAMPLE)
                self.assertEqual(result.status_code, 200, result.text)
                await self.right.plugins.items[ident].task
            row = (await self.local.get(path)).json()
            self.assertEqual(row["phase"], "failed")
            self.assertIsNone(row["result"])
            self.assertNotIn("sensitive", row["message"])
            self.assertIn(
                {"space": "768 MiB", "timeout": "超时", "invalid": "无法切片"}[case], row["message"]
            )
            self.assertEqual(cli.call_count, 0 if case == "space" else 1)
            self.assertEqual((await self.local.get(path + "/download")).status_code, 409)
            self.assertFalse(self.right.plugins.pending)

    async def test_ready_results_block_upgrade_until_retrieval_or_expiry(self):
        await self.dummy()
        state = SimpleNamespace(plugins=self.right.plugins)

        async def simulate(argv, folder, item):
            (folder / bambu.OUTPUT).write_bytes(sliced())

        with patch("host_plugins.run_cli", side_effect=simulate):
            for n in range(plugins.CAPACITY):
                ident = str(n) * 32
                path = self.url.replace(ID, ident)
                r = await self.local.post(path + STL, headers=HEAD, content=SAMPLE)
                self.assertEqual(r.status_code, 200, r.text)
                await state.plugins.items[ident].task
                self.assertEqual(state.plugins.items[ident].phase, "ready")
                self.assertIn("切片", software_update.busy(state, None, lambda: True))
            r = await self.local.post(self.url + STL, headers=HEAD, content=SAMPLE)
            self.assertEqual(r.status_code, 409)
            self.assertEqual(len(state.plugins.items), plugins.CAPACITY)
            for item in state.plugins.items.values():
                item.expires = 0
            state.plugins.prune()
            self.assertFalse(state.plugins.pending)
            self.assertEqual((await self.local.get(path + "/download")).status_code, 404)

    async def test_removing_pair_during_processing_revokes_download(self):
        await self.dummy()
        gate = asyncio.Event()
        started = asyncio.Event()

        async def wait_cli(argv, folder, item):
            started.set()
            await gate.wait()
            (folder / bambu.OUTPUT).write_bytes(sliced())

        with patch("host_plugins.run_cli", side_effect=wait_cli):
            result = await self.local.post(self.url + STL, headers=HEAD, content=SAMPLE)
            self.assertEqual(result.status_code, 200)
            await asyncio.wait_for(started.wait(), 3)
            item = self.right.plugins.items[ID]
            self.right.change(choice(self.right.status()["peers"][0], "remove"))
            gate.set()
            await item.task
            self.assertEqual(item.phase, "cancelled")
            self.assertIsNone(item.data)
            self.assertFalse(self.right.plugins.items)

    async def test_duplicate_printer_is_local_first_and_stays_independently_addressable(self):
        row = dict(serial="test-a1-0001")
        ident = devices.fingerprint(row)
        self.assertEqual(ident, devices.fingerprint({"serial": "TEST-A1-0001"}))
        self.assertIsNone(devices.fingerprint({"name": "test-a1-0001", "host": "192.0.2.1"}))
        self.b.extra.update(physical=ident, kind="3d")
        await self.left.pull(B.id)
        local = [dict(name="My A1", id="mine", kind="3d", online=True)]
        rows = devices.aggregate(local, self.left.devices(), {"mine": ident}, "Here")
        self.assertEqual(rows[1]["alternateOf"], "mine")
        self.assertEqual(rows[0]["connections"][0]["id"], "mine")
        self.assertEqual(rows[0]["connections"][1]["id"], "@" + self.b.local["nodeId"] + ":test")
        self.assertEqual(len([d for d in rows if not d.get("alternateOf")]), 1)
        self.assertNotIn("physical", json.dumps(rows))
        self.assertNotIn("connections", local[0])
        rows = devices.aggregate(local, self.left.devices(), {}, "Here")
        self.assertTrue(all(not d.get("alternateOf") for d in rows))

    async def test_start_lock_bound_to_paired_peer_recheck_before_publish(self):
        row = dict(id="test", serial="test-a1-0001")
        for host in [self.a, self.b]:
            host.room.shared.config["devices"] = [row]
            host.extra["physical"] = devices.fingerprint(row)
        await self.left.pull(B.id)
        await self.right.pull(A.id)
        left = self.left.shared
        right = self.right.shared
        lease = left.lease("test")
        self.assertEqual(lease.peers, {B.id})
        await lease.check("reserve")
        with self.assertRaises(HTTPException):
            right.lease("test")
        await lease.check("check")
        await lease.close()
        self.assertFalse(right.holds)
        self.assertEqual(
            (await self.local.post(self.b.base + devices.START_LOCK, json={})).status_code, 404
        )
        self.assertEqual((await self.remote.post(devices.START_LOCK, json={})).status_code, 403)
        right.service.busy.add("test")
        with self.assertRaises(HTTPException):
            await lease.check("reserve")
        right.service.busy.clear()
        await lease.check("reserve")
        self.left.update(A, {})
        with self.assertRaises(HTTPException):
            await lease.check("check")
        self.assertFalse(left.lease("test").peers)
        self.a.printer.client.publish.assert_not_called()
        self.b.printer.client.publish.assert_not_called()

    async def shared_printers(self):
        row = dict(id="test", serial="test-a1-0001")
        for host in self.a, self.b:
            host.room.shared.config["devices"] = [row]
            host.extra["physical"] = devices.fingerprint(row)
        await self.left.pull(B.id)
        await self.right.pull(A.id)

    async def confirmed(self, client):
        resp = await client.post("/manage/reprint/prepare", json={"device": "test", "record": 1})
        token = resp.json()["token"]
        resp = await client.post("/manage/reprint/bed", json={"token": token})
        return dict(token=token, check=resp.json()["check"], cleared=True, slots=[0, 2], confirmed=True)

    async def test_two_connections_cannot_issue_two_simultaneous_starts(self):
        await self.shared_printers()
        upload = self.enterContext(patch("jobs.upload_copy", return_value="unique.gcode.3mf"))
        self.enterContext(patch("reprint.Reprints.observe", return_value="accepted"))
        one, two = await asyncio.gather(self.confirmed(self.local), self.confirmed(self.remote))
        url = "/manage/reprint/start"
        result = await asyncio.gather(self.local.post(url, json=one), self.remote.post(url, json=two))
        codes = sorted(r.status_code for r in result)
        self.assertIn(codes, [[409, 409], [202, 409]])
        sent = self.a.printer.client.publish.call_count + self.b.printer.client.publish.call_count
        self.assertEqual(sent, codes.count(202))
        self.assertEqual(sent, upload.call_count)
        if not sent:
            # A deliberate fresh attempt can proceed once reservations clear.
            again = await self.local.post(url, json=await self.confirmed(self.local))
            self.assertEqual(again.status_code, 202, again.text)
            self.a.printer.client.publish.assert_called_once()
            self.b.printer.client.publish.assert_not_called()
        self.assertEqual(len(self.left.shared.holds) + len(self.right.shared.holds), 1)

    async def test_changed_peer_during_last_telemetry_wait_never_publishes(self):
        await self.shared_printers()

        async def lose_peer(*args):
            self.left.update(A, {})

        self.enterContext(patch("reprint.Reprints.refresh_if_needed", side_effect=lose_peer))
        self.enterContext(patch("jobs.upload_copy", return_value="local.gcode.3mf"))
        data = await self.confirmed(self.local)
        response = await self.local.post("/manage/reprint/start", json=data)
        self.assertEqual(response.status_code, 409, response.text)
        self.a.printer.client.publish.assert_not_called()
        self.b.printer.client.publish.assert_not_called()
        self.assertFalse(self.left.shared.service.busy)
        self.assertFalse(self.a.db.reprint_pending("test"))

    async def test_solo_operation_is_local_and_lost_peer_halts_inflight_start(self):
        await self.shared_printers()
        self.enterContext(patch("reprint.Reprints.observe", return_value="accepted"))

        def interrupted(*args, **kwargs):
            self.left.update(A, {})
            return "unique.gcode.3mf"

        upload = self.enterContext(patch("jobs.upload_copy", side_effect=interrupted))
        url = "/manage/reprint/start"
        response = await self.local.post(url, json=await self.confirmed(self.local))
        self.assertEqual(response.status_code, 409, response.text)
        self.a.printer.client.publish.assert_not_called()
        upload.side_effect = None
        upload.return_value = "unique2.gcode.3mf"
        with patch.object(self.left, "file_request", side_effect=AssertionError("unexpected relay")):
            response = await self.local.post(url, json=await self.confirmed(self.local))
            self.assertEqual(response.status_code, 202, response.text)
        self.a.printer.client.publish.assert_called_once()
        self.b.printer.client.publish.assert_not_called()

    async def test_reslice_requires_capability_and_exact_file(self):
        await self.dummy()
        query = "?format=mesh&provider=bambu-studio&plate=2&model=A1&diameter=0.4&bed=textured&material=source"
        path = "/manage/files/reslice/" + ID + query
        files = self.a.db.files({}, ())
        await self.left.files.merged(files)
        data = dict(sha256=files[0]["sha256"], node=self.b.local["nodeId"])
        for change in ({"node": "old"}, {"sha256": "x"}, {"url": "file.3mf"}):
            self.assertEqual((await self.local.post(path, json=data | change)).status_code, 400)
        for change in ("diameter=1.7", "bed=test", "material=other", "plate=0"):
            key = change.split("=")[0]
            old = next(x for x in query[1:].split("&") if x.startswith(key + "="))
            self.assertEqual((await self.local.post(path.replace(old, change), json=data)).status_code, 400)
        for change in ({"node": "a" * 32}, {"node": "c" * 32}):
            self.assertEqual((await self.local.post(path, json=data | change)).status_code, 409)
        response = await self.local.post(path, json=data | dict(sha256="0" * 64))
        self.assertEqual(response.status_code, 404)
        with patch.object(self.left.files, "asset", return_value=SimpleNamespace(body=b"bad")):
            self.assertEqual((await self.local.post(path, json=data)).status_code, 409)
        with patch.object(self.left.plugins, "choices", return_value=[dict(node=data["node"], reslice=False)]):
            self.assertEqual((await self.local.post(path, json=data)).status_code, 409)
        self.assertFalse(self.right.plugins.items)
        self.a.printer.client.publish.assert_not_called()

    @unittest.skipUnless(os.environ.get("LABTENDER_TEST_BAMBU_CLI") == "1", "requires Bambu Studio")
    async def test_remote_reslice_from_a1_to_x2d_different_nozzle_without_mutation(self):
        import jobs
        import reprint

        await self.remote.post("/manage/plugins", json=ENABLE)
        await self.left.pull(B.id)
        before = self.a.db.print_queues(["test"])
        original = await self.local.post(self.url + STL, headers=HEAD, content=cube())
        self.assertEqual(original.status_code, 200, original.text)
        await self.right.plugins.items[ID].task
        status = (await self.local.get(self.url)).json()
        self.assertEqual(status["phase"], "ready", status)
        source = (await self.local.get(self.url + "/download")).content
        sha = hashlib.sha256(source).hexdigest()
        cached = dict(size=len(source), slices={}, uses=[dict(kind="cached", filename="A1.gcode.3mf",
                                                               device="@peer:test", printer="A1", plate=1)])
        self.assertTrue(self.left.files.cache.put(sha, 1, "download", cached, source))
        await self.local.post(self.url + "/cancel", json={})
        ident = "e" * 32
        path = "/manage/files/reslice/" + ident
        body = dict(sha256=sha, node=self.b.local["nodeId"])
        opts = dict(provider="bambu-studio", model="X2D", format="mesh", diameter="0.6",
                    plate="1", material="source", bed="smooth")
        created = await self.local.post(path, params=opts, json=body)
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(created.json()["inputSha256"], sha)
        await self.right.plugins.items[ident].task
        output = self.b.base + plugins.PREFIX + "/" + ident
        status = (await self.local.get(output)).json()
        self.assertEqual(status["phase"], "ready", status)
        data = (await self.local.get(output + "/download")).content
        self.assertEqual(hashlib.sha256(data).hexdigest(), status["result"]["sha256"])
        self.assertNotEqual(status["result"]["sha256"], sha)
        self.assertTrue(status["result"]["preview"])
        view = output + "/preview"
        private_view = plugins.PREFIX + "/" + ident + "/preview"
        for suffix in ("", "/paths"):
            self.assertEqual((await self.remote.get(private_view + suffix)).status_code, 404)
        info = await self.local.get(view)
        self.assertEqual(info.status_code, 200, info.text)
        self.assertEqual(info.json()["sha256"], status["result"]["sha256"])
        self.assertEqual(info.json()["plate"], 1)
        self.assertEqual(info.json()["slice"]["model"], "Bambu Lab X2D")
        response = await self.local.get(view + "/paths")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"G1 ", response.content)
        self.assertNotIn(b";", response.content)
        await self.local.post(output + "/cancel", json={})
        self.assertEqual((await self.local.get(view)).status_code, 404)
        plan = reprint.slice_plan(jobs.Archive(io.BytesIO(data), "result.gcode.3mf", 1), uploaded=True)
        self.assertEqual(plan["model"], "Bambu Lab X2D")
        self.assertEqual(sorted(plan["nozzles"].values()), [0.6, 0.6])
        self.assertEqual(plan["filaments"][0]["color"], "0078FF")
        self.assertEqual(self.left.files.cache.get(sha, 1, "download")[1], source)
        self.assertEqual(self.a.db.print_queues(["test"]), before)
        self.a.printer.client.publish.assert_not_called()
        self.b.printer.client.publish.assert_not_called()

    @unittest.skipUnless(os.environ.get("LABTENDER_TEST_BAMBU_CLI") == "1", "requires a local Bambu Studio")
    async def test_real_offline_slice_and_existing_target_preflight(self):
        import new_jobs
        import reprint

        cli = (await self.remote.post("/manage/plugins", json=ENABLE)).json()[0]
        self.assertTrue(cli["available"])
        model = cube()
        result = await self.local.post(self.url + STL, headers=HEAD, content=model)
        self.assertEqual(result.status_code, 200, result.text)
        await self.right.plugins.items[ID].task
        status = (await self.local.get(self.url)).json()
        self.assertEqual(status["phase"], "ready", status)
        data = (await self.local.get(self.url + "/download")).content
        self.assertEqual(hashlib.sha256(data).hexdigest(), status["result"]["sha256"])
        doc, model = new_jobs.inspect_file(self.a.printer, data, "test.gcode.3mf")
        _, plan = reprint.load_slice(None, None, "test", document=doc, plate=1)
        self.assertEqual(model, "Bambu Lab A1")
        self.assertEqual(plan["nozzles"], {0: 0.4})
        self.assertEqual(plan["filaments"][0]["color"], "0078FF")
        self.a.printer.client.publish.assert_not_called()
        self.b.printer.client.publish.assert_not_called()

    @unittest.skipUnless(os.environ.get("LABTENDER_TEST_BAMBU_CLI") == "1", "requires Bambu Studio")
    async def test_real_x2d_binary_and_preserve_unsliced_project(self):
        # Generate a source project offline from official stock settings. No
        # production models, existing profiles, printer sockets or print jobs.
        await self.remote.post("/manage/plugins", json=ENABLE)
        driver = self.right.plugins.drivers["bambu-studio"]
        model = binary_cube()
        query = STL.replace("model=A1", "model=X2D").replace("bed=textured", "bed=smooth")
        post = await self.local.post(self.url + query, headers=HEAD, content=model)
        self.assertEqual(post.status_code, 200, post.text)
        await self.right.plugins.items[ID].task
        done = (await self.local.get(self.url)).json()
        self.assertEqual(done["phase"], "ready", done)
        self.assertEqual(done["inputSha256"], hashlib.sha256(model).hexdigest())
        await self.local.post(self.url + "/cancel", json={})
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            settings = dict(
                model="A1", diameter="0.4", format="stl", plate="1", color="0078FF", bed="textured"
            )
            cmd, _ = driver.prepare(folder, cube(), settings)
            args = cmd[: cmd.index("--slice")] + ["--export-3mf", "source.3mf", cmd[-1]]
            await plugins.run_cli(args, folder, SimpleNamespace(cancelled=False))
            project = (folder / "source.3mf").read_bytes()
        path = self.b.base + plugins.PREFIX + "/" + "3" * 32
        post = await self.local.post(
            path + "?provider=bambu-studio&model=A1&format=3mf&plate=1", headers=HEAD, content=project
        )
        self.assertEqual(post.status_code, 200, post.text)
        await self.right.plugins.items["3" * 32].task
        done = (await self.local.get(path)).json()
        self.assertEqual(done["phase"], "ready", done)
        self.assertEqual(done["result"]["plate"], 1)
        self.assertEqual(done["inputSha256"], hashlib.sha256(project).hexdigest())
        self.a.printer.client.publish.assert_not_called()
        self.b.printer.client.publish.assert_not_called()


def binary_cube():
    points = [
        tuple(map(float, line.split()[1:])) for line in cube().splitlines() if line.startswith(b"vertex")
    ]
    return (
        bytes(80)
        + struct.pack("<I", len(points) // 3)
        + b"".join(
            struct.pack("<12fH", 0, 0, 0, *points[i], *points[i + 1], *points[i + 2], 0)
            for i in range(0, len(points), 3)
        )
    )


def cube():
    vs = [(x * 12.0, y * 12.0, z * 12.0) for z in range(2) for x, y in [(0, 0), (1, 0), (1, 1), (0, 1)]]
    parts = ["solid sample"]
    for face in [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]:
        for i, j, k in [(0, 1, 2), (0, 2, 3)]:
            a, b, c = (vs[face[t]] for t in (i, j, k))
            u, v = [[x - y for x, y in zip(p, a)] for p in [b, c]]
            n = [(u[i - 2] * v[i - 1] - v[i - 2] * u[i - 1]) / 144 for i in range(3)]
            parts.extend(["facet normal %f %f %f" % tuple(n), "outer loop"])
            parts.extend("vertex %f %f %f" % p for p in [a, b, c])
            parts.extend(["endloop", "endfacet"])
    return ("\n".join([*parts, "endsolid sample"]) + "\n").encode()


class Inputs(unittest.TestCase):
    def test_missing_stl_normals_only_reconstructed_on_slicer_copy(self):
        raw = binary_cube()
        fixed = bambu.check_stl(raw)
        self.assertEqual(fixed[:84], raw[:84])
        for i in range(84, len(raw), 50):
            self.assertEqual(raw[i : i + 12], bytes(12))
            self.assertEqual(fixed[i + 12 : i + 50], raw[i + 12 : i + 50])
            self.assertEqual(sum(abs(x) for x in struct.unpack_from("<3f", fixed, i)), 1)
        self.assertIs(bambu.check_stl(fixed), fixed)
        bad = bytearray(raw)
        struct.pack_into("<f", bad, 96, float("nan"))
        with self.assertRaises(bambu.Invalid):
            bambu.check_stl(bad)
        self.assertIsInstance(bambu.check_stl(cube()), bytes)

    def test_project_safety_and_machine(self):
        def archive(extra=None, **settings):
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as z:
                z.writestr("3D/3dmodel.model", "<model/>")
                z.writestr(
                    "Metadata/project_settings.config",
                    json.dumps(dict(printer_model="Bambu Lab A1", **settings)),
                )
                for name, value in (extra or {}).items():
                    z.writestr(name, value)
            return data.getvalue()

        self.assertTrue(bambu.check_project(archive(), "A1"))
        for raw, model in [
            (archive(), "X2D"),
            (archive(post_process=["any"]), "A1"),
            (archive(other={"post_process": ["any"]}), "A1"),
            (archive({"../outside": "sample"}), "A1"),
            (archive({"Metadata/plate_1.gcode": "existing"}), "A1"),
            (
                archive(
                    {"_rels/.rels": '<Relationships><r Target="https://example.invalid"/></Relationships>'}
                ),
                "A1",
            ),
        ]:
            with self.assertRaises(bambu.Invalid):
                bambu.check_project(raw, model)
