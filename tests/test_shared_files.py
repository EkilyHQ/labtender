"""Two paired ASGI collectors, independent browsers and private on-disk caches."""
import asyncio
import gzip
import hashlib
import io
import sqlite3
import struct
import tempfile
import time
import unittest
import zipfile
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from fastapi import Request
from fastapi.responses import Response

import file_folders
import file_cache
import jobs
import mesh
import reprint
from shared_files import Library, usable_reference
from test_mesh import A, B, Host, choice
from test_new_jobs import sliced
from file_cache import MIB

PNG = b"\x89PNG\r\n\x1a\n" + bytes(8) + struct.pack(">II", 1, 1)


class ListingClock(unittest.TestCase):
    def test_duration_is_bounded_by_fetch_and_cache_age_not_the_peer_clock(self):
        with patch.object(time, "time", return_value=1000), patch.object(time, "monotonic", return_value=120):
            for offset in (-70, 70):
                entry = dict(kind="staged", expires=1003+offset, expiresIn=3)
                self.assertFalse(usable_reference(entry.copy(), None))
                self.assertFalse(usable_reference(entry.copy(), 117))
                self.assertFalse(usable_reference(entry.copy(), 121))
                self.assertTrue(usable_reference(entry, 119))
                self.assertEqual(entry, dict(kind="staged", expires=1002))
            for invalid in (True, -1, 601, None, float("nan")):
                self.assertFalse(usable_reference(dict(kind="staged", expires=1200, expiresIn=invalid), 119))
            self.assertTrue(usable_reference(dict(kind="staged", expires=1010), 119))
            self.assertFalse(usable_reference(dict(kind="staged", expires=900), 119))
            self.assertTrue(usable_reference(dict(kind="archive"), None))


class SharedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.a, self.b = [
            Host(Path(self.enterContext(tempfile.TemporaryDirectory())), host, node)
            for host, node in [(A, "a"), (B, "b")]
        ]
        for h in self.a, self.b:
            self.addCleanup(h.db.db.close)
        self.a.connect(self.b)
        self.b.connect(self.a)
        left, right = self.a.room, self.b.room
        await left.probe(B)
        await right.probe(A)
        left.change(choice(left.status()["peers"][0]))
        right.change(choice(right.status()["peers"][0]))
        self.assertTrue(await left.pull(B.id))
        self.assertTrue(await right.pull(A.id))
        self.lib = left.files
        self.calls = Counter()
        self.raw = sliced(extra={"Metadata/plate_2.png": PNG, "Metadata/plate_1.png": PNG+b"1"})
        self.sha = hashlib.sha256(self.raw).hexdigest()
        self.base = "/manage/files/library/" + self.sha + "/2"
        self.stage = dict(sha256=self.sha, device="test", node="", plate=2)
        self.bad = False

        @self.b.dashboard.get("/api/v1/files")
        async def files(req: Request):
            self.assertTrue(req.scope[mesh.TUNNEL]())
            self.calls["files"] += 1
            if getattr(self, "show_staged", False):
                staged = self.b.admin.state.job_uploads.staged_files()
                for item in staged:
                    item["expires"] += getattr(self, "issuer_offset", 0)
                items = self.b.db.files({}, staged)
                return dict(nodeId=self.b.local["nodeId"], items=items)
            uses = [dict(kind="archive", record=n, plate=n, printer="A1", device="test",
                         at=n, filename="sample.gcode.3mf", task=f"sample-{n}") for n in [2, 1]]
            return dict(nodeId=self.b.local["nodeId"], studioPins=file_folders.pin_catalog(self.b.db), items=[dict(sha256=self.sha, size=len(self.raw), uses=uses)])

        @self.b.dashboard.get("/api/v1/print-history/{plate}/archive")
        @self.b.dashboard.get("/api/v1/print-history/{plate}/archive/{part}")
        async def part(plate: int, part: str = "info"):
            self.calls[part] += 1
            obj = jobs.Archive(io.BytesIO(self.raw), "sample.gcode.3mf", plate)
            if part == "info":
                return self.b.db.preview_info(obj)
            if part == "download":
                await asyncio.sleep(.01)
                return reprint.download(self.raw[:-1] + b"x" if self.bad else self.raw, obj.info["filename"])
            if part == "paths":
                return Response(b"broken" if self.bad else obj.paths(), headers={"Content-Encoding":"gzip"})
            return Response(obj.cover, media_type="image/png")

    async def test_new_original_is_readable_without_reloading_directory(self):
        self.assertNotIn(self.sha, self.lib.names)
        async with self.a.browser() as client:
            res = await client.post("/manage/files/upload", content=self.raw,
                                    headers={"X-Labtender-Filename": "part.gcode.3mf",
                                             "Content-Type": "application/octet-stream"})
            self.assertEqual(res.status_code, 200, res.text)
            self.assertTrue(res.json()["added"])
            download = await client.get(f"/manage/files/library/{self.sha}/2/download")
            self.assertEqual(download.content, self.raw)
        self.assertFalse(self.calls["download"])

    async def test_asset_tries_nearby_verified_content_before_retrying_one_host(self):
        await self.lib.merged([])
        room = self.a.room
        original = self.lib.sources[self.sha]
        # The second location is an independent, already-authorized copy.
        lan = replace(original[0], pk="near", link={"node": "d" * 32})
        relay = replace(original[0], pk="far", link={"node": "e" * 32})
        candidates = [relay, *original, lan]
        self.lib.sources[self.sha] = candidates
        room.links.update(near=lan.link, far=relay.link)
        room.visible["near"] = replace(B, id="near", direct=SimpleNamespace(source="lan"))
        hits = []

        async def receive(pk, path, limit):
            hits.append(pk)
            return b"invalid" if pk == "near" else self.raw

        with patch.object(room, "connected", side_effect=lambda pk: pk != "far"), \
             patch.object(room, "replica_target", return_value=B.id), \
             patch.object(room, "file_request", side_effect=receive):
            self.assertEqual(self.lib.read_order(candidates), [lan, original[0], relay, *original[1:]])
            room.writing["near"] = 1
            self.assertEqual(self.lib.read_order(candidates)[0], original[0])
            del room.writing["near"]
            self.assertEqual((await self.lib.asset(self.sha, 2, "download")).body, self.raw)
            self.assertEqual(hits, ["near", B.id])
            self.assertEqual((await self.lib.asset(self.sha, 2, "download")).body, self.raw)
            self.assertEqual(hits, ["near", B.id])

    async def test_weak_catalog_is_read_only_and_forgotten(self):
        room = self.a.room
        room.quality[B.id] = dict(stamp=time.time(), seen=time.monotonic(), gaps=0, delay=0)
        fresh, _, partial = await self.lib.merged([], mode="settle")
        self.assertFalse(partial)
        self.assertEqual(fresh[0]["sha256"], self.sha)
        room.reachable[B.id] -= 60
        saved, _, partial = await self.lib.merged([], mode="first")
        self.assertTrue(partial)
        self.assertTrue(saved[0]["snapshotOnly"])
        self.assertFalse(self.lib.sources)
        room.forget(B.id)
        self.assertFalse(room.views.records)
        self.assertEqual((await self.lib.merged([], mode="first"))[0], [])

    async def test_slow_directory_does_not_block_returns_or_duplicate_network_reads(self):
        room = self.a.room
        await room.views.start()
        self.addAsyncCleanup(room.views.close)
        live, _, _ = await self.lib.merged([], mode="settle")
        self.assertEqual(live[0]["sha256"], self.sha)
        request = room.file_request
        started, release = asyncio.Event(), asyncio.Event()

        async def delayed(*args, **kwargs):
            started.set()
            await release.wait()
            return await request(*args, **kwargs)

        with patch.object(room, "file_request", side_effect=delayed) as wire:
            sync = {}
            await self.lib.merged([], mode="refresh", sync=sync)
            await started.wait()
            self.assertEqual(sync["refreshing"], 1)
            self.assertEqual(sync["snapshots"], 1)
            try:
                async with asyncio.timeout(3):
                    results = await asyncio.gather(*(self.lib.merged([], mode="first") for _ in range(10)))
                for items, _, partial in results:
                    self.assertTrue(partial)
                    self.assertTrue(items[0]["snapshotOnly"])
                    self.assertEqual(items[0]["uses"][0]["kind"], "cached")
                self.assertFalse(self.lib.sources)
                self.assertEqual(wire.await_count, 1)
            finally:
                release.set()
            fresh, _, partial = await self.lib.merged([], mode="settle")
            self.assertFalse(partial)
            self.assertNotIn("snapshotOnly", fresh[0])
            self.assertEqual(wire.await_count, 1)
            self.assertIn(self.sha, self.lib.sources)

    async def test_paired_directory_transport(self):
        a,b = self.a,self.b
        file_folders.change(b.db, dict(action="create", parent=0, name="shared", revision=file_folders.read(b.db)["revision"]))
        self.lib.directory_checks.clear()
        await self.lib.pull_folders(B.id)
        self.assertEqual(file_folders.read(a.db)["folders"][0]["name"], "shared")
        self.assertFalse(self.calls["download"])

    async def test_pins_merge_across_paired_hosts_without_copying_model(self):
        def edit(db, action, **kwargs):
            rev = file_folders.read(db)["revision"]
            return file_folders.change(db, dict(action=action, revision=rev, **kwargs))

        a, b = self.a.db, self.b.db
        before = a.print_queues(["test"])
        edit(a, "create", parent=0, name="其他")
        edit(a, "create", parent=0, name="常用")
        edit(b, "create", parent=0, name="常用")
        edit(b, "pin", files=[self.sha], folders=[1])
        stale = file_folders.pin_catalog(b)
        await self.lib.merged([])
        state = file_folders.read(a)
        self.assertCountEqual(state["pins"], [self.sha, "folder-2"])
        await self.lib.merged([])
        self.assertEqual(file_folders.read(a), state)
        self.assertFalse(self.calls["download"])
        edit(a, "edit", id=2, name="重命名", parent=1)
        self.assertEqual(file_folders.read(a)["pins"], state["pins"])
        edit(a, "unpin", files=[self.sha], folders=[2])
        file_folders.merge_pins(a, stale)
        file_folders.merge_pins(b, file_folders.pin_catalog(a))
        self.assertNotIn("pins", file_folders.read(a))
        self.assertNotIn("pins", file_folders.read(b))
        self.assertEqual(before, a.print_queues(["test"]))

    async def test_pin_revision_and_trash_guards(self):
        from fastapi import HTTPException
        db = self.a.db
        rev = file_folders.read(db)["revision"]
        pin = dict(action="pin", files=[self.sha], folders=[], revision=rev)
        file_folders.change(db, pin)
        with self.assertRaises(HTTPException) as conflict:
            file_folders.change(db, pin)
        self.assertEqual(conflict.exception.status_code, 409)
        file_folders.change(db, pin | dict(action="trash", revision=rev+1))
        with self.assertRaises(HTTPException):
            file_folders.change(db, pin | dict(revision=rev+2))
        file_folders.change(db, pin | dict(action="restore", revision=rev+2))
        self.assertEqual(file_folders.read(db)["pins"], [self.sha])

    async def test_mesh_legacy_peer_explicit_lookup_and_verified_zip(self):
        from test_model_mesh import document
        self.raw = document()
        self.sha = hashlib.sha256(self.raw).hexdigest()
        [item], _, _ = await self.lib.merged([])
        await self.lib.annotate([item])
        self.assertEqual(item["mesh"], {})
        self.assertEqual(self.calls["download"], 0)
        path = "/manage/files/library/" + self.sha + "/2/mesh"
        archive = "/manage/files/bundle"
        async with self.a.browser() as desktop:
            row = dict(sha256=self.sha, plate=2, name="../CON")
            self.assertEqual((await desktop.post(path, json={})).json(), {"hasMesh": True})
            self.assertEqual(self.calls["download"], 1)
            self.assertEqual((await desktop.post(path.replace("/2/", "/9/"), json={})).status_code, 422)
            rows, _, _ = await self.lib.merged([])
            await self.lib.annotate(rows)
            await self.lib.scanner
            await self.lib.annotate(rows)
            self.assertEqual(rows[0]["mesh"], {"1": False, "2": True})
            for bad in ([], [row, row], [row | dict(plate=0)], [row | dict(sha256="not-file")]):
                response = await desktop.post(archive, json={"files": bad})
                self.assertIn(response.status_code, (400, 404))
            first = self.a.db.files({}, ())[0]
            self.lib.names[first["sha256"]] = "old.gcode.3mf"
            second = row | dict(sha256=first["sha256"])
            response = await desktop.post(archive, json={"files": [row, second]})
            self.assertEqual(response.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
                names = bundle.namelist()
                self.assertEqual(len(set(names)), 2)
                self.assertTrue(all("/" not in k and ".." not in k and k.endswith(".3mf") for k in names))
                self.assertEqual(bundle.read(names[0]), self.raw)
                self.assertEqual(hashlib.sha256(bundle.read(names[1])).hexdigest(), first["sha256"])
            self.assertEqual(self.calls["download"], 1)
            self.a.printer.client.publish.assert_not_called()

    async def test_cross_browser_and_restart_then_unpair(self):
        [item], stats, partial = await self.lib.merged([])
        self.assertEqual(item["uses"][0]["device"], "@"+self.b.local["nodeId"]+":test")
        self.assertFalse(partial)
        self.assertEqual(stats, dict(used=0, originals=0, limitMiB=2048))
        self.assertEqual(self.calls, {"files":1})
        async with self.a.browser() as phone, self.a.browser() as desktop:
            covers = await asyncio.gather(phone.get(self.base+"/cover"), desktop.get(self.base+"/cover"))
            self.assertEqual([c.content for c in covers], [PNG, PNG])
            self.assertEqual((await desktop.get(self.base[:-1]+"1/cover")).content, PNG+b"1")
            self.assertEqual((await phone.get(self.base)).json()["sha256"], self.sha)
            self.assertIn(b"G1 X1", (await phone.get(self.base+"/paths")).content)
            self.assertIn(b"G1 X1", (await desktop.get(self.base+"/paths")).content)
            self.assertEqual((self.calls["cover"], self.calls["paths"], self.calls["download"]), (2,1,0))
            self.a.room.update(A, {})
            [offline], stats, _ = await self.lib.merged([])
            self.assertTrue(all(u["kind"]=="cached" for u in offline["uses"]))
            self.assertEqual((await desktop.get(self.base+"/download")).status_code, 404)
            self.assertEqual((await desktop.get(self.base[:-1]+"1")).json()["paths"],False)
            self.assertIn(b"G1 X1", (await desktop.get(self.base+"/paths")).content)
            self.a.room.update(A,{B.id:B})
            self.assertTrue(await self.a.room.pull(B.id))
            await self.lib.merged([])
            results = await asyncio.gather(desktop.get(self.base+"/download"),phone.get(self.base[:-1]+"1/download"))
            self.assertTrue(all(r.content==self.raw for r in results))
            self.assertEqual(self.calls["download"],1)
            self.a.room.change(choice(self.a.room.status()["peers"][0],"remove"))
            self.assertEqual((await phone.get(self.b.base+"/api/v1/print-history/2/archive")).status_code,503)
            self.assertEqual((await phone.get(self.base+"/download")).content, self.raw)
            self.assertEqual((await phone.post("/manage/files/stage",json=self.stage|dict(node="b"*32))).status_code,503)
            # Cached original can be checked and queued on the surviving machine.
            receipt=await phone.post("/manage/files/stage",json=self.stage)
            self.assertEqual(receipt.status_code,200,receipt.text)
            request=dict(upload=receipt.json()["upload"],device="test",plate=2)
            preview=await phone.post("/manage/reprint/prepare",json=request)
            self.assertEqual(preview.status_code,200,preview.text)
            unsafe=await phone.post("/manage/reprint/start",json=dict(token=preview.json()["token"],confirmed=True))
            self.assertNotEqual(unsafe.status_code,200)
            queued=await phone.post("/manage/reprint/queue",json=request|dict(revision=0))
            self.assertEqual(queued.status_code,200,queued.text)
            self.assertEqual(self.a.db.queued_upload("test",1).info["sha256"], self.sha)
            self.a.printer.client.publish.assert_not_called()
        reboot=Library(self.a.room.path.parent,self.a.room,self.a.db,self.a.admin.state.reprints)
        [saved],stats,_=await reboot.merged([])
        self.assertTrue(saved["cachedOriginal"])
        self.assertEqual(stats["originals"],1)
        self.assertEqual((await reboot.asset(self.sha,1,"download")).body,self.raw)
        self.assertIn(b"G1 X1",gzip.decompress((await reboot.asset(self.sha,2,"paths")).body))
        self.assertEqual(self.calls["download"],1)
        # Simulate pressure after the node owns a queued upload. Only cache rows are evicted.
        payload = bytes(MIB)
        large = hashlib.sha256(payload).hexdigest()
        with patch("file_cache.shutil.disk_usage") as disk:
            disk.return_value.free=2**32
            self.assertTrue(reboot.cache.put(large, 1, "download", {}, payload))
            self.assertLessEqual(reboot.cache.resize(1)["used"], MIB)
        self.assertEqual(self.a.db.original(self.sha),self.raw)
        self.assertEqual(self.a.db.queued_upload("test",1).info["sha256"], self.sha)

    async def test_staged_preview_and_same_origin_dispatch_never_pull_original(self):
        self.show_staged = True
        self.issuer_offset = -750
        async with self.b.browser() as remote, self.a.browser() as local:
            upload = await remote.post(mesh.UPLOAD+"?device=test",content=self.raw,
                headers={"content-type":"application/octet-stream","x-labtender-filename":"remote.3mf"})
            self.assertEqual(upload.status_code, 200, upload.text)
            with patch.object(self.a.room, "file_request", wraps=self.a.room.file_request) as transfer:
                rows, _, partial = await self.lib.merged([])
                [entry] = [row for row in rows if row["sha256"] == self.sha]
                self.assertFalse(partial)
                self.assertEqual(entry["uses"][0]["kind"],"staged")
                self.assertLess(time.time(),entry["uses"][0]["expires"])
                self.assertNotIn("expiresIn",entry["uses"][0])
                self.assertEqual((await local.get(self.base+"/cover")).content,PNG)
                self.assertIn(b"G1 X1", (await local.get(self.base+"/paths")).content)
                result = await local.post("/manage/files/stage",json=self.stage|dict(node="b"*32))
                self.assertEqual(result.status_code,200,result.text)
                self.assertEqual(result.json()["sha256"],self.sha)
                paths = [call.args[1] for call in transfer.await_args_list]
                self.assertIn(mesh.LOCAL_STAGE, paths)
                self.assertNotIn(mesh.UPLOAD, paths)
                self.assertFalse(any(p.endswith("/download") for p in paths))
            # A peer cannot use this route as a proxy or fetch the resulting ticket from us.
            self.assertEqual((await local.post(mesh.LOCAL_STAGE,json=self.stage)).status_code,400)
            self.assertEqual(self.lib.cache.index()[0]["originals"],0)
            self.assertEqual((await local.post("/manage/files/stage",json=self.stage|dict(plate=24,node="b"*32))).status_code,400)
            self.a.room.update(A,{})
            [saved],_,_=await self.lib.merged([])
            self.assertEqual(saved["cachedParts"][2],["paths","cover"])
            self.assertIn(b"G1 X1", (await local.get(self.base+"/paths")).content)
            self.assertFalse(self.b.db.print_queues(["test"]))
            self.b.printer.client.publish.assert_not_called()

    async def test_no_bad_copy_or_wrong_node_and_no_relay(self):
        await self.lib.merged([])
        self.bad=True
        async with self.a.browser() as here, self.b.browser() as there:
            for part in ("paths","download"):
                result=await here.get(self.base+"/"+part)
                self.assertEqual(result.status_code,502,result.text)
            self.assertEqual(self.lib.cache.index()[1],[])
            self.bad=False
            self.assertEqual((await here.get(self.base+"/download")).content,self.raw)
            for path in (self.base, self.base+"/download", "/manage/files/cache", "/manage/files/stage"):
                self.assertEqual((await there.get(self.a.base+path)).status_code,404)
            self.assertIn((await here.get(self.base+"/../secret")).status_code,{404,422})
            url="/manage/files/cache"
            self.assertEqual((await here.post(url,json={"limitMiB":1},headers={"origin":"https://bad.example"})).status_code,403)
            for value in [True,0,-1,"10",65537]:
                self.assertEqual((await here.post(url,json={"limitMiB":value})).status_code,400)
            self.assertEqual((await here.post(url,json={"limitMiB":64})).json()["limitMiB"],64)
            self.assertEqual(file_cache.FileCache(self.lib.cache.path).index()[0]["limitMiB"],64)
        self.a.printer.client.publish.assert_not_called()
        self.b.printer.client.publish.assert_not_called()

    async def test_damaged_copy_does_not_hide_other_files_or_cache_a_bad_preview(self):
        await self.lib.merged([])
        await self.lib.asset(self.sha, 2, "cover")
        await self.lib.asset(self.sha, 2, "paths")
        self.a.room.update(A, {})
        with self.lib.cache.connection() as db:
            db.execute("UPDATE copies SET meta=x'00' WHERE part='cover'")
        [row], _, _ = await self.lib.merged([])
        self.assertEqual(row["cachedParts"], {2:["paths"]})
        self.assertIn(b"G1 X1", gzip.decompress((await self.lib.asset(self.sha, 2, "paths")).body))
        from shared_files import valid_data
        self.assertFalse(valid_data("top", PNG[:18], self.sha, 0))
        self.assertFalse(valid_data("cover", PNG[:16]+struct.pack(">II", 8000, 200), self.sha, 0))

    async def test_task_preview_reuses_cache_and_original_regenerates_offline(self):
        url=self.b.base+"/api/v1/print-history/2/archive"
        async with self.a.browser() as here:
            self.assertEqual((await here.get(url+"/cover")).content,PNG)
            self.assertEqual(self.calls["download"],0)
            await self.lib.merged([])
            self.assertEqual((await here.get(self.base+"/cover")).content,PNG)
            self.assertEqual(self.calls["cover"],1)
            self.assertEqual((await here.get(url+"/download")).content,self.raw)
            self.a.room.update(A,{})
            await self.lib.merged([])
            self.assertIn(b"G1 X1", (await here.get(self.base+"/paths")).content)
            self.assertEqual(self.calls["paths"],0)
            with patch("shared_files.preview_bytes", side_effect=AssertionError("should reuse rebuilt paths")):
                self.assertIn(b"G1 X1", (await here.get(self.base+"/paths")).content)

    async def test_local_duplicates_share_source_and_remote_target_gets_only_staging(self):
        async with self.a.browser() as here:
            upload=await here.post(mesh.UPLOAD+"?device=test",content=self.raw,
                                   headers={"content-type":"application/octet-stream","x-labtender-filename":"test.3mf"})
            self.assertEqual(upload.status_code,200)
            local=self.a.db.files({},self.a.admin.state.job_uploads.staged_files())
            items,_,_=await self.lib.merged(local)
            [item]=[f for f in items if f["sha256"]==self.sha]
            self.assertEqual(len(item["uses"]),3)
            staged=await here.post("/manage/files/stage",json=self.stage|dict(node="b"*32))
            self.assertEqual(staged.status_code,200,staged.text)
            doc=self.b.admin.state.job_uploads.get(staged.json()["upload"],self.b.printer)
            self.assertEqual(doc.sha256,self.sha)
            self.assertEqual(self.calls["download"],0)
            self.assertFalse(self.b.db.print_queues(["test"]))
            self.b.printer.client.publish.assert_not_called()


class CacheTests(unittest.TestCase):
    def test_lru_budget_protected_data_and_version_keys(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        db=file_cache.FileCache(root/"cache.db")
        db.resize(1)
        body=b"x"*(400*1024)
        with patch("file_cache.shutil.disk_usage") as disk:
            disk.return_value.free=2**32
            for n in (1,2):
                self.assertTrue(db.put("a"*64,n,"paths",{},body))
            self.assertEqual(db.get("a"*64,1,"paths")[1],body)
            db.put("a"*64,3,"paths",{},body)
            self.assertIsNone(db.get("a"*64,2,"paths"))
            self.assertIsNotNone(db.get("a"*64,1,"paths"))
            self.assertLessEqual(db.index()[0]["used"],MIB)
            self.assertFalse(db.put("b"*64,3,"paths",{},body*3))
            sha=hashlib.sha256(body).hexdigest()
            self.assertTrue(db.put(sha,1,"download",{},body))
            disk.return_value.free=50
            self.assertFalse(db.put("c"*64,1,"cover",{},body))
            with patch("file_cache.VERSION",99):
                updated=file_cache.FileCache(root/"cache.db")
                self.assertEqual(len(updated.index()[1]),1)
                self.assertEqual(updated.get(sha,12,"download")[1],body)
                with updated.connection() as conn:
                    conn.execute("UPDATE copies SET data=x'00'")
                self.assertIsNone(updated.get(sha,1,"download"))
                self.assertEqual(updated.index()[0]["used"],0)

class BackupCounts(unittest.TestCase):
    def test_verified_hosts_only(self):
        from types import SimpleNamespace
        from replication import identity
        links = {i:dict(node=str(i),key="key",name=str(i)) for i in range(6)}
        links[5] = links[0]
        store = SimpleNamespace(copies={},library={})
        lib = object.__new__(Library)
        lib.room = SimpleNamespace(links=links,identity=dict(locationName="上海"),
            details={i:dict(locationName="上海" if i==1 else "南宁") for i in links},
            connected=lambda i:i!=3,can_snapshot=lambda i:True,replication=SimpleNamespace(store=store))
        for i in range(2):
            key=identity(links[i])
            store.copies[key]=dict(recoverable=True,damaged=bool(i))
            store.library[key]=[dict(sha256=str(i))]*2
        self.assertEqual(lib.verified_copies(),["0"])
        files={"0":{},"1":{}}
        lib.backup_summary(files,{0:{"0"},1:{"1"},2:set(),3:{"1"},5:{"0"}})
        self.assertEqual(files["0"]["backup"],dict(hosts=["南宁 · 0"],pending=2))
        self.assertEqual(files["1"]["backup"],dict(hosts=[],pending=2))
