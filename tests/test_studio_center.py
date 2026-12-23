"""Production ASGI + Mesh protocol over four independent simulated networks."""
import json
import unittest

import studio_store as store
import test_membership as membership
from studio_plans import SCOPE, Conflict


class Lab(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = membership.Members.asyncSetUp
    wire = membership.Members.wire
    poll = membership.Members.poll

    async def asyncTearDown(self):
        for host in self.hosts.values():
            host.room.center.disconnect()

    async def converge(self, keys="abc", count=4):
        for _ in range(count):
            for key in keys:
                await self.hosts[key].room.center.sync()

    async def start(self, keys="abc"):
        membership.create(self.a)
        for key in keys[1:]:
            membership.enroll(self.a, self.hosts[key].room)
        await self.poll(keys)
        for key in keys:
            self.hosts[key].room.center.enable()
        await self.converge(keys)
        centers = [self.hosts[k].room.center for k in keys]
        self.assertEqual(len({c.state.head for c in centers}), 1)
        self.assertEqual(len(centers[0].state.voters), min(3, len(keys)))
        return centers


class TestCenter(Lab):
    async def test_enroll(self):
        a, b, c = await self.start()
        self.assertTrue(all(n.ready() for n in (a, b, c)))
        await b.barrier()
        async with self.hosts["a"].browser() as browser:
            self.assertEqual((await browser.post(store.RPC, json={})).status_code, 403)
            path = self.hosts["b"].base + store.RPC
            self.assertEqual((await browser.post(path, json={})).status_code, 404)
            health = (await browser.get("/manage/studio/health")).json()
            self.assertEqual(health["majority"], 2)
            self.assertNotIn("signature", json.dumps(health))

    async def test_join_consent_and_revocation(self):
        first = self.a.workspace.status()["local"]
        async with self.hosts["a"].browser() as browser:
            resp = await browser.post("/manage/workspace", json=dict(
                action="create", fingerprint=first["fingerprint"], share=SCOPE))
            self.assertEqual(resp.status_code, 200)
        ticket = membership.issue(self.a, self.b)
        preview = membership.edit(self.b, "preview", code=ticket)
        await self.b.center.membership(dict(action="join", code=ticket, share=SCOPE,
            version=preview["version"], group=preview["group"]))
        membership.enroll(self.a, self.c)
        await self.poll("abc")
        await self.converge()
        self.assertTrue(self.b.center.ready())
        self.assertFalse(self.c.center.ready())
        self.assertEqual(len(self.a.center.state.joined), 2)
        self.c.center.enable()
        await self.converge()
        self.assertEqual(len(self.c.center.state.voters), 3)
        card = self.a.workspace.status()["local"]
        log = self.c.workspace.log
        await self.c.center.membership(dict(action="remove", group=log.group,
            version=log.version, node=card["node"], fingerprint=card["fingerprint"]))
        await self.poll("bc")
        self.assertTrue(self.c.center.ready())
        self.assertNotIn(self.a.center.me, self.b.center.state.voters)
        self.assertFalse(self.c.center.peer(self.a.center.me))
        self.a.workspace.apply(self.c.workspace.log)
        self.assertFalse(self.a.center.ready())

    async def test_box_and_partition(self):
        a, b, c = await self.start()
        packet, nonce = a.channel.packet(b.me, "private", {"secret": "outside-message"})
        self.assertNotIn(b"outside-message", packet)
        with self.assertRaises(ValueError):
            c.channel.open(a.me, packet)
        self.assertEqual(b.channel.open(a.me, packet)[2], nonce)
        with self.assertRaises(ValueError):
            b.channel.open(a.me, packet)
        self.wire("a", "a")
        with self.assertRaises(Conflict):
            await a.barrier()
        self.wire("b", "bc")
        self.wire("c", "bc")
        await c.barrier()
