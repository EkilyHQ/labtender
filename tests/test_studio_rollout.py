"""Mixed-protocol trials on isolated ASGI transports and independent disks."""
from contextlib import ExitStack
from unittest.mock import patch

import studio_events as events
import studio_members as sm
from studio_plans import Conflict
import test_membership as membership
from test_studio_catalog import models
from test_studio_center import Lab


def legacy(center, *, streams=False):
    """Simulate a pre-stream or original full-certificate peer on the wire."""
    receive = center.receive

    async def old(who, method, body):
        if method == "offer":
            reply = await receive(who, method, body)
            reply.pop("rollout")
            if not streams:
                for key in ("supports", "placement", "frontier", "index"):
                    reply.pop(key)
            return reply
        if method in {"accept", "commit"}:
            cmd = body.get("decision", body)["value"]
            if cmd["kind"] == "streams" and (not streams or "rolling" in cmd["data"]):
                raise Conflict("unsupported certificate")
        if not streams and method in {"data-push", "data-page"}:
            raise Conflict("unsupported service")
        return await receive(who, method, body)

    return patch.object(center, "receive", old)


class Rollout(Lab):
    async def before_activation(self, keys="abcd"):
        """An existing elected workspace, before any offer has been cached."""
        membership.create(self.a)
        for k in keys[1:]:
            membership.enroll(self.a, self.hosts[k].room)
        await self.poll(keys)
        centers = [self.hosts[k].room.center for k in keys]
        a = centers[0]
        for node in centers:
            node.enable()
            await a.submit("admit", node.consent)
        for node in centers[1:]:
            await node.catch_up(a.me, a.journal.position())
        await a.submit("council", dict(voters=sorted(n.me for n in centers[:3])))
        self.assertTrue(all(n.state.head == a.state.head and not n.state.streams for n in centers))
        return centers

    async def test_full_v1_unchanged_and_replays_after_reboot(self):
        a, b, c, d = await self.before_activation()
        with legacy(b, streams=True), legacy(c, streams=True), legacy(d, streams=True):
            await a.sync()
            self.assertTrue(all(n.state.streams and not n.state.rolling_streams for n in (a, b, c, d)))
            cert = a.vault.get("log", f"{a.state.streams:020d}")["value"]["data"]
            self.assertEqual(set(cert), set(a.state.joined))
            for member, proof in cert.items():
                events.check_capability(member, a.state.joined[member], proof)
        b.disconnect()
        b = membership.reboot(self, "b").center
        self.assertEqual(b.journal.position(), a.journal.position())
        self.assertTrue(b.ready())

    async def test_unconsented_member_neither_blocks_v1_nor_receives_shared_data(self):
        a, b, c = await self.before_activation("abc")
        membership.enroll(self.a, self.d)
        await self.poll("abcd")
        with legacy(a, streams=True), legacy(c, streams=True):
            await b.sync()
        self.assertTrue(a.state.streams)
        self.assertFalse(a.state.rolling_streams)
        self.assertEqual(set(a.state.joined), {a.me, b.me, c.me})
        self.assertFalse(self.d.center.ready())
        self.d.center.enable()
        with legacy(self.d.center, streams=True):
            await self.converge("abc", 2)
        await self.d.center.sync()
        self.assertTrue(self.d.center.ready())
        self.assertEqual(a.journal.position(), self.d.center.journal.position())

    async def test_legacy_observer_cold_upgrade_repairs_data_from_survivor(self):
        a, b, c, d = await self.before_activation()
        before, voters = d.journal.position(), d.state.voters
        with legacy(d):
            await a.sync()
            self.assertTrue(a.state.rolling_streams)
            self.assertEqual(a.state.voters, voters)
            self.assertEqual(d.journal.position(), before)
            self.assertNotIn(d.me, a.placement.current)
            files = models(a.history.connection())
            await a.catalog.tick()
            await b.content.tick()
            await a.sync()
            self.assertEqual(d.journal.position(), before)
            self.assertFalse(d.state.records)
            self.assertTrue(b.state.records)
            # No reboot, upgrade or returning disk may infer an execution.
            self.assertFalse(a.state.attempts)
        d.disconnect()
        d = membership.reboot(self, "d").center
        self.wire("a", "a")
        for key in "bcd":
            self.wire(key, "bcd")
        await self.poll("bcd")
        await self.converge("bcd")
        await d.content.tick()
        self.assertEqual(d.state.records, a.state.records)
        self.assertEqual(d.journal.events.digest(), b.journal.events.digest())
        self.assertEqual(d.journal.position(), a.journal.position())
        self.assertTrue(d.state.rolling_streams)
        self.assertIn(d.me, b.placement.current)
        sha = next(iter(files))
        self.assertEqual(await d.content.read(sha), files[sha])
        b.disconnect()
        b = membership.reboot(self, "b").center
        self.assertEqual(b.journal.events.digest(), d.journal.events.digest())
        self.assertFalse(b.state.attempts)

    async def test_offline_observer_and_previous_sponsor_need_no_ack(self):
        a, b, c, d = await self.before_activation()
        prior = a.journal.position()
        self.wire("d", "d")
        for key in "abc":
            self.wire(key, "abc")
        with legacy(a, streams=True):
            await b.sync()
            self.assertTrue(b.state.rolling_streams)
            self.assertEqual(c.journal.position(), b.journal.position())
            self.assertEqual(a.journal.position(), prior)
            self.assertEqual(d.journal.position(), prior)
            cert = b.vault.get("log", f"{b.state.streams:020d}")["value"]["data"]
            self.assertEqual(set(cert["rolling"]), {b.me, c.me})
            self.assertEqual(set(b.state.voters), {a.me, b.me, c.me})
        for key in "abcd":
            self.wire(key, "abcd")
        await self.poll("abcd")
        await self.converge("abcd")
        self.assertEqual(len({n.state.head for n in (a, b, c, d)}), 1)

    async def test_no_majority_or_incompatible_voters_do_not_enable(self):
        a, b, c, d = await self.before_activation()
        before = a.journal.position()
        with legacy(b, streams=True), legacy(c):
            await a.sync()
            self.assertEqual(a.journal.position(), before)
        for key in "abcd":
            self.wire(key, "ad" if key in "ad" else "bc")
        await self.poll("ad")
        await a.sync()
        self.assertEqual(a.journal.position(), before)
        self.assertFalse(a.state.streams)
        self.assertFalse(a.can_edit())
        with self.assertRaises(Conflict):
            await a.barrier()

    async def test_declared_support_never_substitutes_for_actual_votes(self):
        a, b, c, d = await self.before_activation()
        before = a.journal.position()
        with legacy(d), ExitStack() as stack:
            for node in b, c:
                async def reject(who, method, body, receive=node.receive):
                    if method == "accept":
                        raise Conflict("no durable accept")
                    return await receive(who, method, body)
                stack.enter_context(patch.object(node, "receive", reject))
            with self.assertRaises(Conflict):
                await a.sync()
        self.assertTrue(all(node.journal.position() == before for node in (a, b, c, d)))
        self.assertFalse(a.state.streams)
        self.assertTrue(a.journal.pending())
        # A restart preserves the accepted value. Recovery still has to
        # collect real votes before any side can begin using streams.
        a.disconnect()
        a = membership.reboot(self, "a").center
        await self.poll("abcd")
        await self.converge("abcd")
        self.assertTrue(all(n.state.rolling_streams for n in (a, b, c, d)))
        self.assertFalse(a.journal.pending())

    async def test_rollback_drops_only_unsupported_roles_then_requalifies(self):
        a, b, c, d = await self.before_activation()
        await self.converge("abcd")
        self.assertFalse(a.state.rolling_streams)
        voters = set(a.state.voters)
        slate = dict(voters=sorted([a.me, b.me, d.me]), automatic=False)
        with legacy(d, streams=True):
            # A v1-only rollback can still understand this workspace.
            self.assertEqual(await a.qualified_voters([d.me]), {d.me})
            self.assertEqual(await a.qualified_voters([d.me], feature="catalog"), {d.me})
            for feature in ("retire", "recovery", "unknown"):
                self.assertEqual(await a.qualified_voters([d.me], feature=feature), set())
        with legacy(d):
            await a.sync()
            self.assertNotIn(d.me, a.placement.current)
            self.assertNotIn(d.me, a.capabilities)
            self.assertFalse(await a.qualified_voters([d.me], feature="catalog"))
            with self.assertRaises(Conflict):
                await a.submit("council", slate)
            self.assertEqual(set(a.state.voters), voters)
        await a.submit("council", slate)
        self.assertEqual(a.state.voters, sorted([a.me, b.me, d.me]))

    async def test_new_voter_must_have_the_same_business_data_and_fresh_proof(self):
        a, b, c, d = await self.before_activation()
        await self.converge("abcd")
        stale = events.rollout(d.channel.signer, d.consent, d.log.version, d.state)
        await a.submit("domains", dict(domains={k: "" for k in a.state.joined}, revision=0))
        receive = d.receive

        async def inconsistent(who, method, body):
            reply = await receive(who, method, body)
            if method == "offer":
                reply.update(distributionVersion="999.9.9", rollout=stale)
            return reply

        with patch.object(d, "receive", inconsistent):
            self.assertFalse(await a.qualified_voters([d.me], feature="retire"))
        self.assertEqual(await a.qualified_voters([d.me], feature="retire"), {d.me})
        # A newer build may only implement some protocols. Its own signature
        # must name the particular operation, independently of the app version.
        async def no_retirement(who, method, body):
            reply = await receive(who, method, body)
            if method == "offer":
                advertised = reply["rollout"]
                advertised.pop("signature")
                advertised["protocols"].pop("retire")
                reply["rollout"] = sm.signed(d.channel.signer, events.ROLLOUT, advertised)
            return reply

        with patch.object(d, "receive", no_retirement):
            self.assertFalse(await a.qualified_voters([d.me], feature="retire"))
            self.assertEqual(await a.qualified_voters([d.me], feature="recovery"), {d.me})
        with patch.object(d.journal.events, "digest", return_value="f"*64):
            self.assertFalse(await a.qualified_voters([d.me]))
        self.assertEqual(await a.qualified_voters([d.me]), {d.me})

    async def test_bad_proof_and_broken_control_page_do_not_starve_good_peer(self):
        a, b, c, d = await self.before_activation()
        receive = d.receive

        async def malformed(who, method, body):
            answer = await receive(who, method, body)
            if method == "offer":
                answer["supports"] = b.capabilities[b.me]
            return answer

        with patch.object(d, "receive", malformed):
            await a.sync()
            self.assertTrue(a.state.rolling_streams)
            self.assertNotIn(d.me, a.capabilities)
            self.assertNotIn(d.me, a.catalog_formats)
            self.assertIn(b.me, a.capabilities)

        async def damaged(who, method, body):
            if method == "page":
                return dict(rows=[{}], position=[999, "f"*64])
            answer = await receive(who, method, body)
            if method == "offer":
                answer["position"] = [999, "f"*64]
            return answer

        self.wire("a", "abd")
        self.wire("b", "abd")
        await a.submit("domains", dict(domains={k: "" for k in a.state.joined}, revision=0))
        self.assertLess(c.state.slot, a.state.slot)
        self.wire("a", "abcd")
        self.wire("b", "abcd")
        with patch.object(d, "receive", damaged):
            await c.sync()
        self.assertEqual(c.journal.position(), a.journal.position())

    async def test_certificate_bound_to_group_consent_existing_council_and_position(self):
        a, b, c, d = await self.before_activation()
        def sign(node):
            return events.rollout(node.channel.signer, node.consent, node.log.version, node.state)
        av, bv, dv = sign(a), sign(b), sign(d)
        other = events.rollout(b.channel.signer, c.consent, b.log.version, b.state)
        wrong = events.rollout(b.channel.signer, b.consent, "f"*64, b.state)

        def transition(proofs):
            cmd = a.journal.command("streams", dict(rolling=proofs))
            return a.state.transition(cmd, a.log, live=True)

        for proofs in ({a.me: av}, {a.me: av, d.me: dv}, {a.me: av, b.me: other},
                       {a.me: av, b.me: wrong}, {a.me: av, b.me: av},
                       {a.me: av, b.me: b.capabilities[b.me]}):
            with self.assertRaises(sm.INVALID):
                transition(proofs)
        before = {a.me: av, b.me: bv}
        self.assertTrue(transition(before)[0].rolling_streams)
        await a.submit("domains", dict(domains={k: "" for k in a.state.joined}, revision=0))
        with self.assertRaises(Conflict):
            transition(before)
        self.assertFalse(a.state.streams)

    async def test_post_activation_admission_waits_for_compatible_consent(self):
        a, b, c = await self.before_activation("abc")
        with legacy(c):
            await a.sync()
        self.assertTrue(a.state.rolling_streams)
        prefix = c.journal.position()
        original = c.log.version
        for key in "abcd":
            self.wire(key, "abd" if key in "abd" else "c")
        membership.enroll(self.a, self.d)
        await self.poll("abd")
        d = self.d.center
        d.enable()
        with legacy(d, streams=True):
            await a.sync()
            self.assertNotIn(d.me, a.state.joined)
            with self.assertRaises(Conflict):
                await a.submit("admit", dict(consent=d.consent, supports=d.capabilities[d.me]))
        await self.converge("abd")
        self.assertTrue(d.ready())
        self.assertEqual(a.journal.position(), d.journal.position())
        self.assertEqual(d.state.voters, sorted((a.me, b.me, c.me)))
        await a.submit("council", dict(voters=sorted([a.me, b.me, d.me]), automatic=False))
        self.assertEqual(c.journal.position(), prefix)
        self.assertNotEqual(a.log.version, original)
        c.disconnect()
        c = membership.reboot(self, "c").center
        await self.poll("abcd")
        await self.converge("abcd")
        self.assertEqual(c.log.version, a.log.version)
        self.assertEqual(c.journal.position(), a.journal.position())
        self.assertEqual(c.state.voters, a.state.voters)
        self.assertNotIn(c.me, c.state.voters)
        self.assertFalse(c.state.attempts)
