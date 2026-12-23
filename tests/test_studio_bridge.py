"""The everyday entry point must work before, during and after cutover."""
import asyncio
import dataclasses
import ipaddress
import json
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException
from device_adapters import DRIVERS
from shared_devices import aggregate, fingerprint
from studio_queue_view import clean_queue, observation, project, retain
from test_studio_center import Lab
from test_studio_devices import hardware, virtual
from test_studio_tasks import TaskLab, test_slice as example_slice
import test_membership
import studio_store

ONE = "a" * 32
TWO = "b" * 32
KEY = fingerprint(hardware())
REMOTE = "@" + TWO + ":test"


def queue(name, rev=1, **fields):
    return dict(revision=rev, items=[] if not name else [dict(id=1, task=name, plate=2,
                record=None, seconds=36)], **fields)


def linked(local, remote):
    a = dict(kind="3d", id="test", name="A1", online=True, canReprint=True, printQueue=local)
    b = dict(a, id=REMOTE, meshNode=TWO, meshOnline=True, physical=KEY, printQueue=remote)
    return a, b


def render(a, b):
    return project(aggregate([a], [b], {"test": KEY}, "Pi"), ONE)


class TestProjection(unittest.TestCase):
    def test_primary_changes_without_losing_or_coalescing_equal_submissions(self):
        a, b = linked(queue("same"), queue("same"))
        x, y = render(a, b)
        q = x["printQueue"]
        self.assertTrue(q["readOnly"] and q["needsOrder"])
        self.assertEqual(q, y["printQueue"])
        self.assertEqual(q["revision"], -1)
        self.assertEqual(len(set(t["taskId"] for t in q["items"])), 2)
        self.assertEqual([t["sourceEntry"] for t in q["items"]], [1, 1])
        self.assertEqual([t["sourceDevice"] for t in q["items"]], ["test", REMOTE])
        a["online"] = False
        self.assertEqual(render(a, b)[1]["printQueue"], q)
        self.assertEqual(a["printQueue"], queue("same"))
        self.assertEqual(b["printQueue"], queue("same"))
        reverse = project(aggregate([dict(a, online=True, printQueue=b["printQueue"])],
            [dict(b, meshNode=ONE, id="@"+ONE+":test", printQueue=a["printQueue"])],
            {"test":KEY}, "other"), TWO)
        self.assertEqual([t["taskId"] for t in reverse[0]["printQueue"]["items"]],
                         [t["taskId"] for t in q["items"]])

    def test_sole_nonempty_available_source_and_obsolete_snapshots(self):
        a, b = linked(queue(""), queue("keep", 3))
        x, y = render(a, b)
        self.assertEqual(x["alternateOf"], REMOTE)
        self.assertEqual(y["printQueue"], queue("keep", 3))
        stamp = int(time.time())-30
        cached = dict(physical=KEY, **retain(b, None, stamp))
        b.update(meshOnline=False, online=False, printQueue=None)
        observation(b, cached)
        x, y = render(a, b)
        self.assertNotIn("alternateOf", x)
        q = x["printQueue"]
        self.assertEqual(q["items"][0]["task"], "keep")
        self.assertEqual(q["snapshotAt"], stamp)
        self.assertTrue(q["readOnly"])
        for bad in (queue("", 2), queue("", 3), None, {"revision":4,"items":[{"id":1}]}):
            self.assertEqual(retain(dict(b, printQueue=bad), cached, stamp+2)["queueSnapshot"]["at"], stamp)
        cleared = retain(dict(b, printQueue=queue("", 4)), cached, stamp+1)
        self.assertEqual(cleared["queueSnapshot"]["queue"]["items"], [])
        self.assertFalse(retain(dict(b, physical="e"*64), cached, stamp+2))

    def test_distinguishes_observed_plan_from_legacy_and_never_projects_a_token(self):
        a, b = linked(queue("item", 100, planId="f"*64), queue("item", 100, planId="f"*64))
        for d in [a,b]:
            d["printQueue"]["items"][0].update(taskId="a"*64, ticket="private", sourceDevice="private")
        q = render(a, b)[0]["printQueue"]
        self.assertEqual(len(q["items"]), 1)
        self.assertTrue(q["readOnly"])
        self.assertNotIn("private",json.dumps(q))
        self.assertIsNone(clean_queue(dict(revision=True,items=[])))
        self.assertIsNone(clean_queue(dict(revision=3,items=[None])))
        self.assertIsNone(clean_queue(dict(revision=4,items=queue("x")["items"]*2)))


class TestTransition(TaskLab):
    async def test_missing_upload_keeps_its_verified_slice_but_another_digest_cannot_replace_it(self):
        a, b, c = await self.devices()
        obj = example_slice()
        a.history.edit_queue("test", 0, add=dict(record=None, task="Keep", plate=2, seconds=35), upload=obj)
        await a.catalog.tick()
        await c.content.tick()
        before = (await c.tasks.preview(self.key))["snapshot"]
        self.assertTrue(before)
        uid = c.tasks.board()["devices"][0]["items"][0]["taskId"]
        db = a.history.connection()
        with db:
            db.execute("DELETE FROM queued_uploads WHERE device='test'")
        a.catalog.retry_at = 0
        await a.catalog.tick()
        self.assertEqual(c.catalog.queued_asset(uid)["file"]["sha"], obj.info["sha256"])
        self.assertEqual((await c.tasks.preview(self.key))["snapshot"], before)
        source = a.history.studio_source
        def retarget(device, **kwargs):
            gen, q, pending = source(device, **kwargs)
            q["items"][0]["sha256"] = "a"*64
            return gen, q, pending
        with patch.object(a.history, "studio_source", retarget):
            self.assertIsNone((await c.tasks.preview(self.key))["snapshot"])
        self.assertFalse(c.tasks.guards)

    async def test_departed_unreported_queue_cannot_be_treated_as_a_verified_empty_queue(self):
        import studio_migration
        a, b, c = await self.devices()
        self.wire("a", "a")
        for key in "bc":
            self.wire(key, "bc")
        await c.revoke(a.me)
        test_membership.remove(c.room, a.room)
        await self.poll("bc")
        await self.converge("bc")
        preview = await c.tasks.preview(self.key)
        self.assertIsNone(preview["snapshot"])
        self.assertTrue(preview["waiting"])
        self.assertTrue(any(dict(kind="unreported") in r["pending"] for r in preview["sources"]))
        self.assertEqual(studio_migration.report(c)["devices"][0]["legacy"]["lost"], 1)
        self.assertFalse(c.tasks.guards)

    async def test_verified_empty_source_and_monitor_without_a_queue_are_distinct(self):
        import studio_migration
        a, b, c = await self.devices()
        await a.catalog.tick()
        await b.catalog.tick()
        counts = studio_migration.report(c)["devices"][0]["legacy"]
        self.assertEqual(counts, dict(empty=1, unconfigured=1, unknown=1))
        self.wire("a", "a")
        for key in "bc":
            self.wire(key, "bc")
        await c.revoke(a.me)
        test_membership.remove(c.room, a.room)
        await self.poll("bc")
        await self.converge("bc")
        preview = await c.tasks.preview(self.key)
        self.assertTrue(preview["snapshot"])
        self.assertFalse(preview["waiting"])
        self.assertFalse(c.state.attempts or c.tasks.guards)

    async def test_unmigrated_directory_survives_complete_loss_and_reboot_without_writes(self):
        a, b, c = await self.devices()
        obj = example_slice()
        for i in range(2):
            a.history.edit_queue("test", i, add=dict(record=None, task="Copy", plate=2, seconds=35), upload=obj)
        await a.catalog.tick()
        expected = (await c.tasks.preview(self.key))["sources"]
        order = [item["taskId"] for s in expected for item in s["items"]]
        self.assertEqual(len(order), 2)
        for n in (b, c):
            await n.content.tick()
            self.assertEqual(set(n.catalog.queue_sources()), {self.key})
        a.disconnect()
        b.disconnect()
        c.disconnect()
        c = test_membership.reboot(self, "c").center
        c.printers.clear()
        self.wire("c", "c")
        view, = c.catalog.dashboard([], [], "Mac")
        self.assertFalse(view["online"])
        q = view["printQueue"]
        self.assertEqual([r["taskId"] for r in q["items"]], order)
        self.assertTrue(q["snapshotAt"] and q["readOnly"] and q["provisional"])
        self.assertTrue(all(r["studioAsset"] for r in q["items"]))
        self.assertEqual(c.tasks.board()["devices"][0]["items"], q["items"])
        file, = [f for f in c.catalog.library([]) if f["sha256"] == obj.info["sha256"]]
        self.assertTrue(file["cachedOriginal"])
        self.assertEqual([use["taskId"] for use in file["uses"]], order)
        self.assertEqual([use["entry"] for use in file["uses"]], [i["id"] for i in q["items"]])
        self.assertEqual(c.catalog.asset(file["sha256"]), obj.info["filename"])
        async with self.hosts["c"].browser() as browser:
            resp = await browser.get("/manage/studio/tasks/" + order[0] + "/download")
            self.assertEqual(resp.content, obj.buf.getvalue())
        self.assertFalse(c.state.attempts or c.tasks.guards)
        self.assertFalse(c.state.plans.get(self.key, {}).get("migrated"))
        self.assertFalse(c.can_edit())
        unavailable = await c.tasks.preview(self.key)
        self.assertEqual(len(unavailable["waiting"]), 2)
        self.assertFalse(unavailable["snapshot"])
        with self.assertRaises(ValueError):
            await c.tasks.migrate(self.key, unavailable["snapshot"], order, True)
        self.assertFalse(c.tasks.guards)

    async def test_queue_and_slice_survive_revocation_without_preserving_a_live_route(self):
        from studio_directory import references
        a, b, c = await self.devices()
        obj = example_slice()
        a.history.edit_queue("test", 0, add=dict(record=None, task="protected", plate=2, seconds=35), upload=obj)
        await a.catalog.tick()
        await c.content.tick()
        before = c.tasks.board()["devices"][0]
        self.assertTrue(before["items"])
        self.assertEqual(references(c.state)[obj.info["sha256"]]["queue"], 1)
        self.wire("a", "a")
        self.wire("c", "bc")
        self.wire("b", "bc")
        self.assertEqual(c.tasks.board()["devices"][0]["items"], before["items"])
        await c.revoke(a.me)
        self.assertIsNone(c.peer(a.me))
        self.assertEqual(c.tasks.board()["devices"][0]["items"], before["items"])
        self.assertTrue(c.catalog.queued_asset(before["items"][0]["taskId"]))
        self.assertIn(obj.info["sha256"], {f["sha256"] for f in c.catalog.library([])})
        self.assertTrue(c.vault.has(obj.info["sha256"]))
        self.assertEqual(await c.content.read(obj.info["sha256"]), obj.buf.getvalue())
        # Remove its transport from the signed roster too. No path or
        # original database is available to build a new freeze response.
        test_membership.remove(c.room, a.room)
        await self.poll("bc")
        await self.converge("bc")
        preview = await c.tasks.preview(self.key)
        order = [i["taskId"] for r in preview["sources"] for i in r["items"]]
        self.assertEqual(order, [before["items"][0]["taskId"]])
        self.assertTrue(preview["snapshot"], preview)
        result = await c.tasks.migrate(self.key, preview["snapshot"], order, True)
        self.assertEqual([t["taskId"] for t in result["items"]], order)
        self.assertEqual(b.state.plans[self.key]["items"][0]["taskId"], order[0])
        self.assertEqual(await c.content.read(obj.info["sha256"]), obj.buf.getvalue())
        self.assertTrue(b.state.devices[self.key]["rotate"])
        self.assertFalse(b.state.attempts)
        self.assertEqual(references(c.state)[obj.info["sha256"]]["queue"], 1)
        await c.submit("queue", dict(physical=self.key, action="removed", revision=result["revision"],
                                     entry=result["items"][0]["id"], taskId=order[0]))
        self.assertNotIn(obj.info["sha256"], references(c.state))

    async def test_lost_source_with_an_unresolved_send_cannot_be_silently_dropped(self):
        a, b, c = await self.devices()
        obj = example_slice()
        a.history.edit_queue("test", 0, add=dict(record=None, task="review", plate=2, seconds=35), upload=obj)
        actual = a.history.studio_source
        def pending(device, **kwargs):
            gen, queue, _ = actual(device, **kwargs)
            return gen, queue, [dict(kind="sent", entry=1, sha=obj.info["sha256"])]
        with patch.object(a.history, "studio_source", pending):
            await a.catalog.tick()
        await c.content.tick()
        await c.revoke(a.me)
        test_membership.remove(c.room, a.room)
        await self.poll("bc")
        await self.converge("bc")
        preview = await c.tasks.preview(self.key)
        self.assertIsNone(preview["snapshot"])
        self.assertTrue(any(r["pending"] for r in preview["sources"]))
        with self.assertRaises(ValueError):
            await c.tasks.migrate(self.key, None, [], True)
        self.assertFalse(c.tasks.guards)
        self.assertFalse(c.state.attempts)
        self.assertTrue(c.catalog.queued_views()[self.key]["items"])

    async def test_live_and_indexed_sources_converge_on_removal_and_do_not_resurrect(self):
        a, b, c = await self.devices()
        a.history.edit_queue("test", 0, add=dict(record=None, task="One", plate=2, seconds=35), upload=example_slice())
        await a.catalog.tick()
        q = a.history.print_queues(["test"], observations=True)["test"]
        node = a.room.identity["nodeId"]
        row = dict(id="@"+node+":test", meshNode=node, physical=self.key, kind="3d", name="A1",
                   meshOnline=True, online=False, printQueue=q)
        view = c.catalog.dashboard([], [row], "Mac")[0]["printQueue"]
        self.assertTrue(len(view["items"]) == 1 and view["items"][0]["studioAsset"])
        self.assertNotIn("snapshotAt", view)
        uid = view["items"][0]["taskId"]
        self.assertTrue(c.catalog.queued_asset(uid))
        a.history.edit_queue("test", 1, entry=q["items"][0]["id"])
        a.catalog.retry_at = 0
        await a.catalog.tick()
        self.assertFalse(c.catalog.queued_asset(uid))
        for route in ([], [row]):
            view = c.catalog.dashboard([], route, "Mac")[0]["printQueue"]
            self.assertFalse(view["items"])

    async def test_queue_asset_on_viewer_with_no_print_path_survives_loss_of_both_hosts(self):
        a, b, c = await self.cut()
        a.disconnect()
        b.disconnect()
        self.wire("c", "c")
        self.assertFalse(c.printers)
        async with self.hosts["c"].browser() as browser:
            path = "/manage/studio/tasks/" + self.order[0]
            page = await browser.get(path)
            self.assertEqual(page.status_code, 200, page.text)
            self.assertEqual(page.json()["plate"], 2)
            raw = (await browser.get(path + "/download")).content
            self.assertEqual(raw, self.obj.buf.getvalue())
            self.assertEqual((await browser.get(path + "/invalid")).status_code, 404)
            self.assertEqual((await browser.get("/manage/studio/tasks/"+"f"*64)).status_code, 404)
            c.disconnect()
            self.assertNotEqual((await browser.get(path)).status_code, 200)

    async def test_read_plan_survives_migration_and_stale_host(self):
        a, b, c = await self.devices()
        raw = example_slice()
        for n in range(2):
            a.history.edit_queue("test", n, add=dict(record=None, task="Part", plate=2, seconds=35), upload=raw)
        old = a.history.print_queues(["test"], observations=True)["test"]
        row = dict(id="@"+a.room.identity["nodeId"]+":test", meshNode=a.room.identity["nodeId"],
                   physical=self.key, kind="3d", name="A1", meshOnline=True, online=True, updated=time.time(),
                   canReprint=True, state="IDLE", studioRevision=c.state.devices[self.key]["revision"],
                   printQueue=old)
        other = dict(row, id=REMOTE, meshNode=TWO, printQueue=queue(""))
        view = c.catalog.dashboard([], [other, row], "Mac")
        self.assertEqual(len(view[0]["printQueue"]["items"]), 2)
        self.assertTrue(view[0]["printQueue"]["readOnly"])
        self.assertEqual(view[0]["printQueue"], view[1]["printQueue"])
        preview = await c.tasks.preview(self.key)
        order = [item["taskId"] for s in preview["sources"] for item in s["items"]]
        self.assertEqual([item["taskId"] for item in view[0]["printQueue"]["items"]], order)
        await c.tasks.migrate(self.key, preview["snapshot"], order, True)
        view = c.catalog.dashboard([], [other, row], "Mac")
        for d in view:
            self.assertEqual([i["taskId"] for i in d["printQueue"]["items"]], order)
            self.assertTrue(d["studioPlan"])
            self.assertNotIn("provisional", d["printQueue"])
        self.assertEqual(c.catalog.dashboard([], [], "Mac")[0]["printQueue"], view[0]["printQueue"])
        self.assertEqual(a.history.studio_source("test")[1]["revision"], 2)
        self.assertFalse(c.state.attempts)


class TestIndependentRoute(Lab):
    async def test_vote_can_finish_after_overview_expires_without_marking_a_peer_live(self):
        a, b = await self.start("ab")
        pk = a.peer(b.me)
        seen, original = [], self.a.file_request
        async def expire(peer, path, limit, **kwargs):
            result = await original(peer, path, limit, **kwargs)
            if path == studio_store.RPC:
                stage = json.loads(kwargs["body"])["purpose"]
                seen.append(stage)
                if stage == "prepare":
                    self.a.reachable[pk] = time.monotonic() - 100
            return result
        self.a.file_request = expire
        await a.submit("domains", dict(revision=0, domains={a.me: "first", b.me: "second"}))
        self.assertEqual(seen, ["prepare", "accept", "commit"])
        self.assertEqual(a.state.head, b.state.head)
        self.assertFalse(self.a.connected(pk))
        self.assertFalse(a.can_edit())
        self.assertIsNone(await a.call(b.me, "probe", {}))
        self.assertIsNone(await a.call(b.me, "read", {}))
        with self.assertRaises(ValueError):
            await a.submit("domains", dict(revision=1, domains={a.me: "third", b.me: "second"}))
        self.assertEqual(seen, ["prepare", "accept", "commit"])

    async def test_continuation_is_bound_to_exact_ballot_and_stops_on_withdrawal(self):
        a, b = await self.start("ab")
        pk = a.peer(b.me)
        query = dict(position=a.journal.position(), ballot=a.journal.new_ballot())
        answer = await a.call(b.me, "prepare", query)
        self.assertEqual(answer["proof"]["voter"], b.me)
        self.a.reachable.pop(pk)
        self.assertTrue(a.vote_continuation(pk, "accept", query))
        self.assertFalse(a.vote_continuation(pk, "accept", dict(query, ballot=a.journal.new_ballot())))
        self.assertFalse(a.vote_continuation(pk, "accept", dict(query, position=[0, "b"*64])))
        self.assertFalse(a.vote_continuation(pk, "commit", query))
        until = a.vote_paths[pk][0]
        with patch("studio_center.time.monotonic", return_value=until+1):
            self.assertFalse(a.vote_continuation(pk, "accept", query))
        self.assertNotIn(pk, a.vote_paths)
        self.a.reachable[pk] = time.monotonic()
        await a.call(b.me, "prepare", dict(query, ballot=a.journal.new_ballot()))
        self.assertIn(pk, a.vote_paths)
        self.a.forget(pk)
        self.assertNotIn(pk, a.vote_paths)

    async def test_probe_uses_independent_hop_when_both_voters_share_a_broken_link(self):
        a, *others = await self.start("abcd")
        voters = set(a.state.voters)
        gateway, = (n for n in others if n.me not in voters)
        blocked = {a.peer(w) for w in voters - {a.me}}
        self.assertEqual(len(blocked), 2)
        original = self.a.file_request
        attempts = []
        async def interrupted(peer, path, limit, **kwargs):
            if path == studio_store.RPC:
                method = json.loads(kwargs["body"])["purpose"]
                attempts.append((method, peer))
                if peer in blocked:
                    await asyncio.Event().wait()
                if peer.nodes[1] != gateway.room.identity["nodeId"]:
                    await asyncio.Event().wait()
            return await original(peer, path, limit, **kwargs)
        self.a.file_request = interrupted
        await a.barrier()
        self.assertTrue(a.can_edit())
        self.assertTrue(all(self.a.connected(pk) for pk in blocked))
        self.assertEqual(set(a.state.voters), voters)
        self.assertEqual({method for method, _ in attempts}, {"probe"})
        self.assertTrue(any(peer not in blocked and peer.nodes[1] == gateway.room.identity["nodeId"]
                            for _, peer in attempts))

    async def test_fast_transport_error_allows_another_read_but_no_http_refusal_or_write_replay(self):
        a, b, _ = await self.start()
        pk = a.peer(b.me)
        original = self.a.transport.handle_async_request
        calls = []
        async def interrupt(req):
            calls.append(req.url.path)
            if req.url.host == self.b.here.ip and req.url.path.endswith(studio_store.RPC):
                raise httpx.ConnectError("lost", request=req)
            return await original(req)
        self.a.transport.handle_async_request = interrupt
        self.assertEqual((await a.call(b.me, "probe", {}))["position"], a.journal.position())
        self.assertEqual(len(calls), 2)
        self.assertEqual(a.preferred_rpc[b.me][0], self.a.rpc_relay(pk))
        a.preferred_rpc.clear()
        calls.clear()
        self.assertIsNone(await a.call(b.me, "prepare", {}))
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].endswith(studio_store.RPC))
        for status in (403, 409, 502):
            with patch.object(self.a, "file_request", side_effect=HTTPException(status)) as blocked:
                self.assertIsNone(await a.call(b.me, "probe", {}))
                blocked.assert_awaited_once()


class TestAddFromAnywhere(Lab):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mac, self.pi, self.backup = await self.start()
        self.row = hardware(ip="192.168.30.37")
        self.results = {}
        self.probes = []
        for key, center in zip("abc", (self.mac, self.pi, self.backup)):
            center.printers.clear()
            center.config.update(lan="192.168.30.0/24", interface="isolated")
            self.results[key] = dict(devices=[], scanning=False, unavailable=[])
            center.discovery.nearby.search = AsyncMock(return_value=self.results[key])
        self.hint = dict(host=self.row["host"], name="A1", serial=self.row["serial"],
                         driver="bambu", templates=["bambu-a1"], secret="private")
        self.results["b"]["devices"].append(self.hint)
        self.enterContext(patch("lan_discovery.local_interfaces",return_value=[
            ("isolated", ipaddress.ip_network("192.168.30.0/24"), "192.168.30.2")]))
        self.pin = None
        def fake(row, spec, home, lan):
            self.probes.append((row["host"], home))
            p = virtual(row)
            p.enrollment_pin = lambda: self.pin
            return p
        self.enterContext(patch("admin.adapter", fake))
        self.observe = AsyncMock(return_value=dict(identity=True, telemetry=True, mqtt=True))
        self.enterContext(patch.dict(DRIVERS, bambu=dataclasses.replace(DRIVERS["bambu"], inspect=self.observe)))
        self.ui = await self.enterAsyncContext(self.hosts["a"].browser())

    async def find(self, *, refresh=True):
        # The first response may be partial. Continue the same survey as
        # DeviceDiscovery does, without restarting it or retrying a save.
        async with asyncio.timeout(10):
            while True:
                r = await self.ui.post("/manage/discover", json=dict(refresh=refresh))
                self.assertEqual(r.status_code, 200, r.text)
                self.assertNotIn("private", r.text)
                result = r.json()
                self.assertTrue(result["studio"])
                if not result["scanning"]:
                    return result["devices"]
                refresh = False
                await asyncio.sleep(0.02)

    async def form(self):
        self.assertFalse(self.probes)
        hint, = await self.find()
        self.assertFalse(self.probes)
        v = (await self.ui.get("/manage/devices")).json()
        self.assertTrue(v["studioDiscovery"])
        return {k:self.row[k] for k in ("name","templateId","host","serial","code")} | dict(
            version=v["version"], discoveryToken=hint["discoveryToken"])

    async def test_remote_test_then_add_only_at_observer_and_publish_profile(self):
        data = await self.form()
        res = await self.ui.post("/manage/test", json=data)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.json()["identity"])
        self.assertFalse(self.pi.config["devices"])
        self.assertEqual(self.probes, [(data["host"], self.pi.home)])
        res = await self.ui.post("/manage/save", json=data)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json(), {"ok":True,"studio":True})
        self.assertFalse(self.mac.config["devices"] or self.backup.config["devices"])
        self.assertEqual(len(self.pi.config["devices"]), 1)
        self.assertEqual(self.pi.config["devices"][0]["serial"], data["serial"])
        self.assertEqual((await self.ui.post("/manage/save",json=data)).status_code,409)
        self.assertEqual(len(self.probes),2)
        await self.pi.devices.tick()
        key=fingerprint(self.row)
        self.assertIn(key,self.mac.state.devices)
        self.assertNotIn(data["code"],json.dumps(self.mac.state.devices))
        self.assertEqual(await self.find(),[])
        self.assertFalse(self.mac.state.attempts)

    async def test_empty_first_batch_does_not_restart_or_finish_an_active_search(self):
        scan = self.pi.discovery.nearby.search
        scan.side_effect = [dict(devices=[], scanning=True, unavailable=[]), self.results["b"]]
        hint, = await self.find()
        self.assertEqual(hint["serial"], self.row["serial"])
        self.assertEqual([call.args[-1] for call in scan.await_args_list], [True, False])
        self.backup.discovery.nearby.search.assert_awaited_once()
        self.assertFalse(self.probes)

    async def test_same_ip_different_lans_equal_serial_and_same_model(self):
        self.results["c"]["devices"]=[dict(self.hint,host="192.168.30.31"),
                                      dict(self.hint,serial="ANOTHER1234")]
        hints=await self.find()
        self.assertEqual(len(hints),2)
        self.assertEqual(len({h["discoveryToken"] for h in hints}),2)
        self.assertEqual({h["serial"] for h in hints},{self.row["serial"],"ANOTHER1234"})
        self.assertEqual(len(self.probes),0)

    async def test_operator_cannot_retarget_inject_edit_or_reuse_a_stale_offer(self):
        data=await self.form()
        for fields in (dict(host="192.168.30.51"),dict(serial="INTRUDER123"),dict(id="test"),
                       dict(nodeId="c"*32),dict(discoveryToken="f"*64),dict(version="other"),
                       dict(templateId="bambu-x2d"),dict(templateId=[]),dict(url="https://invalid/")):
            res=await self.ui.post("/manage/save",json=data|fields)
            self.assertEqual(res.status_code,409)
        self.mac.discovery.choices[data["discoveryToken"]].expires=0
        self.assertEqual((await self.ui.post("/manage/test",json=data)).status_code,409)
        self.assertFalse(self.probes)

    async def test_certificate_confirmation_and_membership_change_during_inspect(self):
        data=await self.form()
        self.pin="a"*64
        result=await self.ui.post("/manage/test",json=data)
        self.assertEqual(result.status_code,409)
        self.assertEqual(result.json()["certificateCandidate"],self.pin)
        self.observe.assert_not_called()
        async def interrupt(*args):
            self.pi.disconnect()
            return dict(identity=True,telemetry=True,mqtt=True)
        self.observe.side_effect=interrupt
        res=await self.ui.post("/manage/save",json=data|dict(certificate_sha256=self.pin))
        self.assertEqual(res.status_code,409)
        self.assertFalse(self.pi.config["devices"] or self.mac.config["devices"])

    async def test_slow_member_finishes_one_survey_while_other_member_returns_first(self):
        slow = asyncio.Event()
        self.results["c"]["devices"] = [dict(self.hint, serial="SECOND123")]
        async def wait_for_result(*args):
            await slow.wait()
            return self.results["b"]
        self.pi.discovery.nearby.search.side_effect = wait_for_result
        async def poll():
            return (await self.ui.post("/manage/discover", json={"refresh":False})).json()
        try:
            first = await poll()
            self.assertTrue(first["scanning"])
            self.assertEqual([d["serial"] for d in first["devices"]], ["SECOND123"])
        finally:
            slow.set()
        second = await poll()
        self.assertFalse(second["scanning"])
        self.assertEqual(len(second["devices"]), 2)
        self.assertEqual(second, await poll())
        self.pi.discovery.nearby.search.assert_awaited_once()
        self.backup.discovery.nearby.search.assert_awaited_once()

    async def test_relay_only_observer_can_save_but_intermediate_does_not_probe(self):
        self.wire("a", "ac")
        self.wire("b", "bc")
        self.wire("c", "abc")
        await self.poll("abc")
        target = self.mac.peer(self.pi.me)
        self.assertFalse(self.a.connected(target))
        self.assertTrue(self.a.replica_target(target))
        result = await self.ui.post("/manage/save", json=await self.form())
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.probes, [(self.row["host"], self.pi.home)])
        self.assertFalse(self.backup.config["devices"])

    async def test_stalled_direct_rpc_uses_verified_relay_without_withdrawing_the_feed(self):
        pk = self.mac.peer(self.pi.me)
        self.assertTrue(self.a.connected(pk))
        route = self.a.rpc_relay(pk)
        self.assertTrue(route)
        self.assertEqual(route.nodes[1], self.c.identity["nodeId"])
        original = self.a.file_request
        reads, writes, cancelled = [], [], asyncio.Event()
        async def restricted(peer, path, limit, **kwargs):
            if path == studio_store.RPC:
                packet = json.loads(kwargs["body"])
                method = packet["purpose"]
                if method == "find-devices" and packet["to"] == self.pi.me:
                    reads.append(peer)
                    if peer == pk:
                        try:
                            await asyncio.Event().wait()
                        finally:
                            cancelled.set()
                if method == "add-device":
                    writes.append(peer)
            return await original(peer, path, limit, **kwargs)
        self.a.file_request = restricted
        first = await self.ui.post("/manage/discover", json=dict(refresh=True))
        self.assertTrue(first.json()["scanning"])
        await asyncio.wait_for(cancelled.wait(), 3)
        choice, = await self.find(refresh=False)
        self.assertEqual(reads, [pk, route])
        self.assertEqual(self.a.replica_target(pk), pk)
        self.assertEqual(self.mac.preferred_rpc[self.pi.me][0], route)
        version = (await self.ui.get("/manage/devices")).json()["version"]
        data = {k:self.row[k] for k in ("name","templateId","host","serial","code")} | dict(
            version=version, discoveryToken=choice["discoveryToken"])
        result = await self.ui.post("/manage/save", json=data)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(len(writes), 1)
        self.assertEqual(self.probes, [(data["host"], self.pi.home)])
        self.assertTrue(self.a.connected(pk))
        self.assertNotIn(self.pi.room.identity["nodeId"], self.a.studio.indirect())
        self.a.studio.revoked.add(self.pi.room.identity["nodeId"])
        self.assertFalse(self.a.rpc_relay(pk))
        self.assertIsNone(await self.mac.call(self.pi.me, "probe", {}))

    async def test_missed_save_reply_is_not_retried_on_another_peer(self):
        data = await self.form()
        original = self.mac.call
        calls = []
        async def losing(who, method, body, **kw):
            result = await original(who, method, body, **kw)
            if method == "add-device":
                calls.append(who)
                return None
            return result
        self.mac.call = losing
        res = await self.ui.post("/manage/save", json=data)
        self.assertEqual(res.status_code, 409)
        self.assertIn("未能确认", res.json()["detail"])
        self.assertEqual(calls, [self.pi.me])
        self.assertEqual(len(self.pi.config["devices"]), 1)
        self.assertFalse(self.mac.config["devices"] or self.backup.config["devices"])

    async def test_lost_majority_during_inspect_does_not_commit_or_fall_back(self):
        data = await self.form()
        async def isolated(*args):
            self.wire("b", "b")
            return dict(identity=True, telemetry=True, mqtt=True)
        self.observe.side_effect = isolated
        res = await self.ui.post("/manage/save", json=data)
        self.assertEqual(res.status_code, 409)
        self.assertFalse(self.pi.config["devices"] or self.mac.config["devices"])
        self.assertEqual(len(self.probes), 1)
