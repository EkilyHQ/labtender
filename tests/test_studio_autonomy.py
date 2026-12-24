"""No production network, print or grant. All hosts use different private homes."""
import asyncio
import copy
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import host_plugins
import studio_council as placement
import studio_members as sm
from studio_plans import Conflict
from print_history import QueueConflict
import test_compute as fx
import test_host_plugins as slicer
import test_membership as membership
from test_studio_center import Lab
from test_studio_devices import StudioLab, hardware, virtual
from test_studio_tasks import test_slice as fixture_slice
from test_studio_catalog import goods, models


class Placement(Lab):
    def test_local_cooldown_cannot_be_truncated_or_pinned_by_a_clock_adjustment(self):
        council = placement.Council(None)
        state = SimpleNamespace(placed_at=2000, voters=["a", "b", "c"])
        with patch.object(time, "time", return_value=1900) as wall:
            self.assertTrue(council.cooling(state, 10))
            wall.return_value = 9000
            self.assertTrue(council.cooling(state, 10 + placement.COOLDOWN - 1))
            wall.return_value = 1000
            self.assertFalse(council.cooling(state, 10 + placement.COOLDOWN))
            state.voters = ["a", "b", "d"]
            self.assertTrue(council.cooling(state, 11 + placement.COOLDOWN))
            council.reset()
            wall.return_value = 2000 + placement.COOLDOWN
            self.assertFalse(council.cooling(state, 1))
            state.placed_at = 0
            self.assertFalse(council.cooling(state, 2))

    async def test_correlated_voters_replaced_only_by_certified_caught_up_peer(self):
        a, b, c, d = await self.start("abcd")
        self.assertTrue(a.state.streams)
        council = a.placement
        # Label the candidates dynamically. The signing keys change every run.
        old = set(a.state.voters)
        spare, = a.state.active(a.log) - old
        x, y, z = sorted(old)
        groups = {x: "site-1", y: "Site-1", z: "site-2", spare: "site-3"}
        await a.submit("domains", dict(revision=0, domains=groups))
        clock = time.monotonic()
        council.born = clock-250
        prior, pos = a.state.slot, a.journal.position()

        def sample(now, present):
            # A stale member with complete data, but an old journal head,
            # must wait even when it would improve failure-domain coverage.
            hint = dict(version=1, storage=True, capacity=8, near=[], link=None)
            heads = {k:pos if k in present else [pos[0]-1,"0"*64] for k in groups}
            council.observe({k:(hint, .02) for k in groups if k != a.me}, heads, now)
            return council.replacement(now)

        for t in [0, 20, 40, 60, 80, 100, 120]:
            self.assertIsNone(sample(clock+t, old))
        self.assertIsNone(sample(clock+121, set(groups)))
        self.assertIsNone(sample(clock+135, set(groups)))
        self.assertIsNone(sample(clock+150, set(groups)))
        chosen = sample(clock+168, set(groups))
        self.assertEqual(len({groups[k].lower() for k in chosen}), 3)
        self.assertIn(spare, chosen)
        self.assertEqual(set(a.state.voters), old)
        # Exercise the real housekeeping sponsor. A candidate hint alone
        # has no authority, the two electorates must both sign this slot.
        founder = next(n for n in (a,b,c,d) if n.me == a.state.founder)
        with patch.object(founder.placement, "replacement", return_value=chosen):
            await founder.sync()
        await self.converge("abcd")
        for node in (a,b,c,d):
            self.assertEqual(node.state.voters, chosen)
            self.assertEqual(node.state.slot, prior+1)
            self.assertTrue(node.state.automatic)
        self.assertEqual(len({n.state.head for n in (a,b,c,d)}), 1)

    async def test_link_evidence_does_not_promote_a_minority_or_override_locations(self):
        a,b,c,d = await self.start("abcd")
        council = a.placement
        active = a.state.active(a.log)
        now = time.monotonic()
        council.born = now-500
        hint = dict(version=1, near=[], link="1"*64, storage=True, capacity=4)
        for who in (b.me, c.me):
            council.record(who,hint,.2,now)
        domains = council.domains(active, now)
        self.assertEqual(domains[b.me], domains[c.me])
        self.assertNotEqual(domains[b.me], domains[d.me])
        self.assertNotEqual(*[council.domains(active, now+placement.HINT_LIFE+1)[k] for k in (b.me,c.me)])
        self.assertEqual(placement.groups("ab", {"a":"A","b":"B"}, [("a","b")]), {"a":"a","b":"b"})
        original = a.state.voters[:]
        for k in "abcd":
            self.wire(k, k)
        await self.converge("abcd", 2)
        for node in (a,b,c,d):
            self.assertEqual(node.state.voters, original)
            self.assertFalse(node.can_edit())
        with self.assertRaises(Conflict):
            await a.submit("council", dict(voters=[a.me]))

    async def test_operator_override_and_restore(self):
        a, b, c, d = await self.start("abcd")
        slate = sorted(k for k in a.state.joined if k != a.state.voters[-1])
        async with self.hosts["a"].browser() as ui:
            path = "/manage/studio/voters"
            def scope():
                return dict(epoch=a.state.epoch, version=a.log.version)
            first = await ui.post(path, json=dict(scope(), nodes=[a.log.active[k]["node"] for k in slate]))
            self.assertEqual(first.status_code, 200)
            self.assertFalse(a.placement.status()["automatic"])
            self.assertEqual(d.state.voters, slate)
            again = await ui.post(path, json=dict(scope(), automatic=True))
            self.assertEqual(again.status_code, 200, again.text)
            self.assertTrue(d.placement.status()["automatic"])
            self.assertEqual(d.state.voters, slate)


class LocalWrites(StudioLab):
    async def test_no_ballots_when_isolated_and_content_recovers_through_a_third_member(self):
        a, b, c = await self.devices()
        self.assertTrue(a.state.streams)
        self.enterContext(patch.dict(host_plugins.PROVIDERS, {"bambu-studio": fx.TestSlicer}))
        for k in "abc":
            self.wire(k,k)
        expected = models(a.history.connection())
        a.catalog.inventory = SimpleNamespace(response=goods)
        start = a.journal.position()
        # The very first scan is offline too. No seed may prevent copying.
        with patch.object(a.journal, "propose", new=AsyncMock(side_effect=AssertionError("ballot"))) as votes:
            await a.catalog.tick()
            sha = next(iter(expected))
            self.assertEqual(await a.content.read(sha), expected[sha])
            async with self.hosts["a"].browser() as ui:
                ident = "4"*32
                path = "/manage/studio/drafts/"+ident
                saved = await ui.post(path+slicer.STL, headers=slicer.HEAD, content=slicer.SAMPLE)
                self.assertEqual(saved.status_code, 200, saved.text)
                info = (await ui.get("/manage/studio/tasks")).json()
                self.assertTrue(info["readOnly"])
                self.assertTrue(info["localWrites"])
                self.assertEqual(info["compute"][0]["status"], "saved")
            votes.assert_not_awaited()
        number = a.catalog.page(self.key)["items"][0]["id"]
        self.assertLess(number, 2**53)
        self.assertEqual(a.journal.position(), start)
        self.assertFalse(a.state.attempts)
        a.disconnect()
        a = membership.reboot(self, "a").center
        self.addAsyncCleanup(a.room.plugins.close)
        for k in "abc":
            self.wire(k, "ab" if k in "ab" else "c")
        self.assertEqual(a.catalog.page(self.key)["items"][0]["id"], number)
        self.assertEqual(a.work.get(ident)["status"], "saved")
        await self.poll("ab")
        await self.converge("ab", 2)
        await b.content.tick()
        self.assertEqual(b.journal.events.frontier(), a.journal.events.frontier())
        self.assertEqual(b.state.records, a.state.records)
        # Remove all routes to the source. A newly restarted third node
        # must recover both the signed pages and the original bytes via b.
        self.wire("a","a")
        for k in "bc":
            self.wire(k,"bc")
        await self.poll("bc")
        await self.converge("bc",2)
        await c.content.tick()
        self.assertEqual(c.journal.position(), start)
        self.assertEqual(c.work.get(ident)["status"], "saved")
        self.assertEqual(c.catalog.page(self.key)["items"][0]["id"], number)
        self.assertEqual(c.state.records, a.state.records)
        self.assertEqual(await c.content.read(sha), expected[sha])
        self.assertEqual(await c.content.read(c.work.get(ident)["input"]["sha"]), slicer.SAMPLE)
        self.assertEqual(len(c.catalog.records("material")), 2)

    async def test_unauthorized_page_cannot_move_queue_or_skip_a_gap(self):
        a, b, c = await self.devices()
        for k in "abc":
            self.wire(k,k)
        a.catalog.inventory = SimpleNamespace(response=goods)
        await a.catalog.tick()
        a.catalog.retry_at = 0
        a.catalog.inventory = SimpleNamespace(response=lambda:dict(items=[],ribbons=[]))
        await a.catalog.tick()
        pages = a.journal.events.sorted
        self.assertTrue(pages)
        before = b.journal.position()
        with self.assertRaises(sm.INVALID):
            b.journal.events.ingest([dict(pages[0], kind="consume")])
        with self.assertRaises(sm.INVALID):
            b.journal.events.ingest([dict(pages[0], seq=2)])
        altered = copy.deepcopy(pages[0])
        altered["at"] += 1
        with self.assertRaises(sm.INVALID):
            b.journal.events.ingest([altered])
        self.assertFalse(b.state.records)
        self.assertFalse(b.state.attempts)
        b.journal.events.ingest(pages)
        b.journal.events.ingest(pages)
        self.assertEqual(len(b.journal.events.rows), len(pages))
        self.assertEqual(b.journal.position(), before)
        self.assertEqual(b.state.records, a.state.records)

    async def test_concurrent_observations_in_opposite_orders_converge(self):
        a, b, c = await self.devices()
        for k in "abc":
            self.wire(k,k)
        for n, stamp in ((a, 144), (b, 153)):
            inventory = goods()
            for v in inventory["items"]:
                v.update(physical=self.key, lastSeen=stamp, remaining=800-stamp)
            n.catalog.inventory=SimpleNamespace(response=lambda:inventory)
            await n.catalog.tick()
        left, right = a.journal.events.sorted[:], b.journal.events.sorted[:]
        b.journal.events.ingest(left)
        a.journal.events.ingest(right)
        c.journal.events.ingest(right)
        c.journal.events.ingest(left)
        self.assertEqual(a.state.records, b.state.records)
        self.assertEqual(a.state.records, c.state.records)
        self.assertEqual(len(a.catalog.records("material")), 2)
        self.assertTrue(all(x["observed"] == 153 for x in a.catalog.records("material")))
        self.assertFalse(a.state.attempts)


class ReplicaSafety(Lab):
    async def test_concurrent_reconnect_reuses_only_the_same_enrollment(self):
        a, b, c = await self.start()
        membership.enroll(a.room, self.d)
        await self.poll()
        self.d.center.enable()
        slot = a.state.slot
        await asyncio.gather(a.sync(), a.sync())
        await self.converge("abcd")
        self.assertEqual(a.state.slot, slot+1)
        self.assertEqual(a.state.joined[self.d.center.me], self.d.center.consent)
        self.assertEqual(a.state.head, self.d.center.state.head)
        with self.assertRaises(Conflict):
            await a.submit("admit", self.d.center.consent)

    async def test_last_event_missing_prevents_sequence_reuse(self):
        from studio_events import name
        a, b, c = await self.start()
        models(a.history.connection())
        await a.catalog.tick()
        last = a.journal.events.sorted[-1]
        with a.vault.atomic():
            a.vault.drop("events", name(last["by"],last["seq"]))
        a.disconnect()
        restored = membership.reboot(self, "a").center
        self.assertFalse(restored.ready())
        self.assertTrue(restored.problem)

    async def test_identical_control_logs_do_not_imply_identical_business_data(self):
        a, b, c = await self.start()
        await a.content.audit_peers({})
        self.assertEqual(a.content.manifest()[0]["copies"], 3)
        await a.content.verify_recovery()
        self.assertTrue(a.content.manifest()[0]["recovered"])
        for k in "abc":
            self.wire(k,k)
        models(a.history.connection())
        await a.catalog.tick()
        self.assertEqual(a.journal.position(), b.journal.position())
        self.assertNotEqual(a.journal.events.digest(), b.journal.events.digest())
        self.assertEqual(a.content.manifest()[0]["copies"], 1)
        self.assertFalse(a.content.manifest()[0]["recovered"])
        self.assertEqual(a.content.diagnostics()["replicas"]["complete"], 0)
        for k in "abc":
            self.wire(k,"abc")
        await self.poll("abc")
        await a.content.audit_peers({})
        self.assertEqual(a.content.manifest()[0]["copies"], 1)
        await self.converge()
        await a.content.audit_peers({})
        self.assertEqual(a.content.manifest()[0]["copies"], 3)

    async def test_only_surviving_witness_preserves_history_after_retirement(self):
        # The retired author was not a voter. One surviving voter witnessed
        # it and was then isolated while the other two decided the removal.
        sites = dict(zip("abcd", await self.start("abcd")))
        author_key, = [k for k, n in sites.items() if n.me not in n.state.voters]
        first, second, third = [k for k in sites if k != author_key]
        a,b,c,d = [sites[k] for k in (author_key, first, second, third)]
        who = a.me
        for k in sites:
            self.wire(k, author_key+first if k in (author_key,first) else second+third)
        a.last_majority = 0
        expected = models(a.history.connection())
        await a.catalog.tick()
        await b.content.tick()
        self.assertEqual(a.state.records, b.state.records)
        pages = list(a.journal.events.sorted)
        self.assertTrue(pages)
        self.assertNotEqual(c.state.records, b.state.records)
        await c.revoke(who)
        membership.remove(c.room, a.room)
        kept = first+second+third
        for k in kept:
            self.wire(k, kept)
        await self.poll(kept)
        await b.sync()
        self.assertIn(who, b.state.banned)
        self.assertIsNone(b.peer(who))
        b.disconnect()
        b = membership.reboot(self, first).center
        self.assertTrue(b.ready())
        self.assertIn(who, b.state.banned)
        self.assertEqual(a.state.records, b.state.records)
        for k in kept:
            self.wire(k, kept)
        with self.assertRaises(sm.INVALID):
            c.journal.events.ingest(pages)
        with self.assertRaises(sm.INVALID):
            c.journal.events.ingest(pages, witness=who)
        with self.assertRaises(sm.INVALID):
            await c.receive(b.me, "data-push", dict(pages=pages))
        await self.poll(kept)
        await self.converge(kept, 3)
        await c.content.tick()
        sha = next(iter(expected))
        self.assertEqual(await c.content.read(sha), expected[sha])
        self.assertEqual(b.state.records, c.state.records)
        self.assertEqual(b.state.records, d.state.records)
        await c.checkpoint()
        self.assertFalse(c.journal.events.sorted)
        self.assertEqual(c.state.records, b.state.records)
        self.assertEqual(c.state.records, d.state.records)
        await c.content.verify_recovery()
        self.assertTrue(c.content.manifest()[0]["recovered"])
        self.assertFalse(c.state.attempts)


class BatchCutover(StudioLab):
    @staticmethod
    def panel_job(node, p, state="RUNNING", uid="LOCAL-133"):
        from print_history import identifier
        stamp = p.updated = p.state_updated = time.time()
        p.data.update(gcode_state=state, subtask_name="From panel", lan_task_id=uid,
                      layer_num=3, total_layer_num=12)
        node.history.record([dict(device=p.info["id"], printer="Printer", task="From panel",
                                  state=state, identity=identifier(p.data), seen=stamp, first=stamp,
                                  layer=3, layers=12, progress=25, errors=[])])

    async def test_panel_print_does_not_block_its_queue_or_a_different_machine(self):
        a, b, c = await self.setup_batch()
        self.panel_job(a, self.primary)
        other = b.devices.dynamic[self.key]
        self.panel_job(b, other)
        self.assertTrue(b.history.studio_source(other.info["id"])[2])
        orders = self.orders(await c.tasks.review_all())
        self.assertEqual(len(orders), 2)
        self.assertTrue(all(o["snapshot"] for o in orders))
        await c.tasks.migrate_all(orders, True)
        self.assertEqual(len(c.state.tasks), 2)
        self.assertEqual(self.primary.data["gcode_state"], "RUNNING")
        self.assertFalse(c.state.attempts)
        for p in (self.primary, other):
            p.client.publish.assert_not_called()

    async def test_monitoring_does_not_hide_stale_or_unconfirmed_sends(self):
        a, b, c = await self.setup_batch()
        p = b.devices.dynamic[self.key]
        self.panel_job(b, p, "PAUSE")
        def pending():
            return b.tasks.scan_local(self.key)[0]["pending"]
        self.assertFalse(pending())
        with patch.object(p, "state_updated", time.time()-90):
            self.assertTrue(pending())
        with patch.object(p.client, "verified", False):
            self.assertTrue(pending())
        with patch.dict(p.data, lan_task_id="different"):
            self.assertTrue(pending())
        db = b.history.connection()
        with db:
            db.execute("INSERT INTO reprint_sends VALUES (?,?)", (p.info["id"], time.time()))
        self.assertTrue(pending())
        with db:
            db.execute("DELETE FROM reprint_sends")
            db.execute("INSERT INTO dispatched_files VALUES (?,?,?,NULL,?)",
                       (p.info["id"], "5"*64, "From panel", time.time()-300))
        self.assertTrue(pending())
        review = await c.tasks.review_all()
        snapshots = {r["physical"]: r["snapshot"] for r in review["plans"]}
        self.assertFalse(snapshots[self.key])
        self.assertTrue(all(token for key, token in snapshots.items() if key != self.key))
        with self.assertRaises(Conflict):
            await c.tasks.migrate_all(self.orders(review), True)
        self.assertFalse(any(n.tasks.guards for n in (a, b, c)))
        self.assertFalse(c.state.attempts)

    async def test_run_without_identifier_needs_matching_progress(self):
        a, b, c = await self.setup_batch()
        self.panel_job(a, self.primary, uid=None)
        self.assertFalse(a.tasks.scan_local(self.key)[0]["pending"])
        with patch.dict(self.primary.data, layer_num=2):
            self.assertTrue(a.tasks.scan_local(self.key)[0]["pending"])

    async def setup_batch(self):
        a, b, c = await self.devices()
        extra = hardware("other", "ISOLATED02", "192.168.30.13")
        a.config["devices"].append(extra)
        a.printers.append(virtual(extra))
        await a.devices.tick()
        self.assertEqual(len(a.state.devices), 2)
        for n in range(2):
            a.history.edit_queue("test", n, add=dict(record=None, task="Equal", plate=2, seconds=1609),
                                 upload=fixture_slice())
        return a,b,c

    @staticmethod
    def orders(reviews):
        return [dict(physical=r["physical"], snapshot=r["snapshot"],
                     order=[i["taskId"] for s in r["sources"] for i in s["items"]]) for r in reviews["plans"]]

    async def test_bulk_migration_one_commit_and_cold_duplicate_request(self):
        a,b,c = await self.setup_batch()
        endpoint = "/manage/studio/tasks"
        async with self.hosts["c"].browser() as ui:
            review = await ui.post(endpoint, json=dict(action="preview-all"))
            self.assertEqual(review.status_code, 200, review.text)
            plans = self.orders(review.json())
            self.assertEqual(len(plans), 2)
            req = dict(action="migrate-all", plans=plans, confirmed=True)
            slot = c.state.slot
            result = await ui.post(endpoint, json=req)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(slot+1, c.state.slot)
            self.assertEqual(len(result.json()["plans"]), 2)
            self.assertEqual(len(a.state.tasks), 2)
            self.assertEqual(len({v["planId"] for v in c.state.plans.values()}), 2)
            self.assertFalse(a.state.attempts)
        for n in (a,b,c):
            await n.content.tick()
            self.assertEqual(n.state.plans, c.state.plans)
            self.assertEqual(n.tasks.diagnostics()["cutover"], 2)
        b.disconnect()
        b = membership.reboot(self, "b").center
        self.assertEqual(await b.tasks.migrate_all(plans, True), result.json())
        self.assertEqual(b.state.slot, slot+1)
        self.assertEqual(len(b.state.tasks), 2)
        with self.assertRaises(QueueConflict):
            a.history.edit_queue("test", 2, entry=1)
        for p in a.printers:
            p.client.publish.assert_not_called()

    async def test_old_unmapped_device_is_not_an_empty_declaration(self):
        a, b, c = await self.setup_batch()
        b.history.edit_queue("removed", 0, add=dict(record=None, task="Old", plate=2, seconds=1609),
                             upload=fixture_slice())
        reviews = await c.tasks.review_all()
        for review in reviews["plans"]:
            self.assertIsNone(review["snapshot"])
            self.assertIn({"kind": "unmapped"}, [item for source in review["sources"]
                                                for item in source["pending"]])
        with self.assertRaises(Conflict):
            await c.tasks.migrate_all(self.orders(reviews), True)
        for node in (a, b, c):
            self.assertFalse(node.tasks.guards)
            self.assertFalse(node.state.plans)

    async def test_interruption_after_first_fence_resumes_without_partial_plan(self):
        a, b, c = await self.setup_batch()
        orders = self.orders(await c.tasks.review_all())
        sources = c.tasks.sources

        async def interrupted(key, stamps=None, **kwargs):
            if key == orders[1]["physical"] and stamps:
                raise Conflict("interrupted")
            return await sources(key, stamps, **kwargs)

        with patch.object(c.tasks, "sources", interrupted), self.assertRaisesRegex(Conflict, "interrupted"):
            await c.tasks.migrate_all(orders, True)
        for node in (a, b, c):
            self.assertEqual(set(node.tasks.guards), {orders[0]["physical"]})
            self.assertFalse(node.state.plans)
            self.assertFalse(node.state.attempts)
        restarted = self.orders(await c.tasks.review_all())
        self.assertEqual(restarted, orders)
        await c.tasks.migrate_all(restarted, True)
        for node in (a, b, c):
            self.assertEqual(len(node.state.tasks), 2)
            self.assertEqual(node.tasks.diagnostics()["cutover"], 2)
            self.assertFalse(node.state.attempts)

    async def test_no_freeze_if_one_device_is_missing_stale_or_reordered(self):
        a,b,c = await self.setup_batch()
        self.wire("b","b")
        self.wire("c","ac")
        self.wire("a","ac")
        view = await c.tasks.review_all()
        self.assertTrue(all(not p["snapshot"] and p["waiting"] for p in view["plans"]))
        for k in "abc":
            self.wire(k,"abc")
        await self.poll("abc")
        plans = self.orders(await c.tasks.review_all())
        stale = copy.deepcopy(plans)
        next(row for row in stale if row["order"])["order"].reverse()
        for rows in (plans[:-1],stale):
            with self.assertRaises(Conflict):
                await c.tasks.migrate_all(rows,True)
        a.history.edit_queue("other", 0, add=dict(record=None, task="New", plate=2, seconds=1609),
                             upload=fixture_slice())
        with self.assertRaises(Conflict):
            await c.tasks.migrate_all(plans,True)
        for node in (a,b,c):
            self.assertFalse(node.tasks.guards)
            self.assertFalse(node.state.plans)
            self.assertFalse(node.state.attempts)
