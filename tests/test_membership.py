"""Independent, disposable dashboards. No printer, broadcast or live account."""
import copy
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import HTTPException

import mesh
import studio_members as sm
from test_mesh import Host, choice


def edit(room, action, **fields):
    state = room.workspace.status()
    stamp = {k: state[k] for k in ("group", "version") if k in state}
    return room.workspace.change(dict(action=action, **(stamp | fields)))


def create(room):
    edit(room, "create", fingerprint=room.workspace.status()["local"]["fingerprint"])


def issue(sponsor, guest):
    code = guest.workspace.status()["code"]
    preview = edit(sponsor, "inspect", code=code)
    return edit(sponsor, "invite", code=code, fingerprint=preview["fingerprint"])["ticket"]


def accept(guest, ticket):
    preview = edit(guest, "preview", code=ticket)
    edit(guest, "join", code=ticket, group=preview["group"], version=preview["version"])


def enroll(sponsor, guest):
    accept(guest, issue(sponsor, guest))


def remove(actor, target):
    c = target.workspace.status()["local"]
    edit(actor, "remove", node=c["node"], fingerprint=c["fingerprint"])


class Members(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hosts = {}
        for index, key in enumerate("abcd", 1):
            machine = mesh.Machine(key, str(index), f"100.64.0.{index}", ["Mac", "Pi", "Ubuntu", "Desk"][index - 1])
            host = self.hosts[key] = Host(Path(self.enterContext(tempfile.TemporaryDirectory())), machine, key, with_identity=True)
            self.addCleanup(host.db.db.close)
            self.addAsyncCleanup(host.room.files.close)
        self.a, self.b, self.c, self.d = [h.room for h in self.hosts.values()]
        for key, host in self.hosts.items():
            self.wire(key)
            host.room.change(dict(action="enable"))

    def wire(self, key, peers="abcd"):
        host = self.hosts[key]
        ips = {h.host.ip: h for k, h in self.hosts.items() if k in peers}
        async def dispatch(scope, receive, send):
            if scope["server"][0] not in ips:
                raise httpx.ConnectError("offline")
            await ips[scope["server"][0]].inbound(scope, receive, send)
        host.room.transport = httpx.ASGITransport(app=dispatch, client=(host.host.ip, 51234))
        host.room.update(host.host, {k:h.host for k, h in self.hosts.items() if k != key and k in peers})

    async def poll(self, keys="abcd", turns=3):
        for _ in range(turns):
            for key in keys:
                room = self.hosts[key].room
                for pk in list(room.links):
                    await room.pull(pk)

    async def test_full_membership_without_creator_or_gateway(self):
        a, b, c, d = self.a, self.b, self.c, self.d
        create(a)
        enroll(a, b)
        self.wire("b", "cd")
        self.wire("c", "bd")
        enroll(b, c)
        self.assertTrue(await b.pull("c"))
        self.assertTrue(await c.pull("b"))
        # No permanent administrator. A returning member learns the
        # admission via an existing member without pairing again.
        self.wire("b")
        self.wire("c")
        await self.poll()
        self.assertTrue(a.connected("c"))
        self.assertTrue(c.connected("a"))
        self.assertEqual(a.workspace.log.version, c.workspace.log.version)
        self.assertEqual(len(a.topology()["peers"]), 2)
        self.assertTrue(all(p["automatic"] for p in a.topology()["peers"]))
        self.wire("a", "c")
        self.wire("c", "a")
        self.assertTrue(await a.pull("c"))
        self.assertTrue(await c.pull("a"))
        self.assertTrue(a.connected("c"))
        self.assertEqual(a.members(), {})
        async with self.hosts["a"].browser() as ui:
            self.assertEqual((await ui.get(self.hosts["c"].base + "/api/v1/devices/test/live")).content, b"test-camera")
        clone = mesh.Mesh(a.path, a.identity, a.persist, a.transport)
        clone.update(a.tail, {"c": c.tail})
        self.assertTrue(await clone.pull("c"))
        self.assertEqual(clone.workspace.log.version, a.workspace.log.version)
        self.assertFalse(d.workspace.log)

    async def test_discovery_never_grants_and_target_confirms(self):
        a, b = self.a, self.b
        create(a)
        b.status()
        await a.probe(b.tail)
        self.assertFalse(a.links)
        card, = a.status()["workspace"]["candidates"]
        self.assertEqual(card["name"], "Pi")
        edit(a, "invite", code=card["code"], fingerprint=card["fingerprint"])
        self.assertFalse(await a.pull("b"))
        await b.probe(a.tail)
        self.assertFalse(b.workspace.log)
        self.assertFalse(b.links)
        offer, = b.status()["workspace"]["invitations"]
        edit(b, "join", id=offer["id"], group=offer["group"], version=offer["version"])
        await self.poll()
        self.assertTrue(a.connected("b"))
        self.assertTrue(b.connected("a"))

    async def test_equal_member_removes_founder_while_another_offline(self):
        a, b, c = self.a, self.b, self.c
        create(a)
        enroll(a, b)
        enroll(a, c)
        await self.poll()
        old = a.workspace.log.rows()
        stale = a.sign("b", "GET", mesh.OVERVIEW)
        self.wire("c", "")
        remove(b, a)
        self.assertFalse(b.trusted("a"))
        self.assertFalse(b.can_snapshot("a"))
        async with self.hosts["b"].raw(a.tail.ip) as raw:
            self.assertEqual((await raw.get(mesh.PREFIX + mesh.OVERVIEW, headers=stale)).status_code, 403)
        self.wire("c")
        self.assertTrue(await c.pull("b"))
        self.assertNotIn("a", c.links)
        self.assertEqual(list(c.links), ["b"])
        self.assertFalse(await a.pull("c"))
        self.assertTrue(a.workspace.status()["revoked"])
        self.assertFalse(a.links)
        self.assertIs(c.workspace.log, c.workspace.log.merge(old))
        clone = mesh.Mesh(c.path, c.identity, c.persist)
        self.assertNotIn("a", clone.links)
        self.assertIn(a.identity["nodeId"], clone.studio.blocked())
        with self.assertRaises(HTTPException):
            edit(c, "invite", code=sm.encode_card(a.workspace.card()), fingerprint=sm.fingerprint(a.workspace.card()))
        enroll(b, self.d)
        await self.poll("bcd")
        self.assertTrue(c.connected("d"))
        self.assertNotIn("a", self.d.links)

    async def test_fallback_and_recovery(self):
        a, b, c = self.a, self.b, self.c
        create(a)
        enroll(a, b)
        enroll(b, c)
        await self.poll()
        self.wire("a", "b")
        self.wire("c", "b")
        await self.poll()
        node = c.identity["nodeId"]
        row, = [r for r in a.topology()["peers"] if r["node"] == node]
        self.assertEqual(row["via"], b.identity["nodeId"])

        def current():
            return next(m for m in a.status()["workspace"]["members"] if m["node"] == node)

        self.assertEqual(current()["via"], b.identity["nodeId"])
        self.assertEqual(sum(d["meshNode"] == node for d in a.devices(True)), 1)
        async with self.hosts["a"].browser() as ui:
            self.assertEqual((await ui.get(self.hosts["c"].base + "/api/v1/devices/test/live")).content, b"test-camera")
        self.wire("a")
        self.wire("c")
        await self.poll()
        self.assertTrue(a.connected("c"))
        self.assertNotIn(node, a.members())
        self.assertNotIn("via", current())
        self.assertEqual(current()["transport"], "tailscale")
        self.wire("a", "b")
        remove(a, c)
        self.assertNotIn(node, a.members())
        self.assertFalse(any(d["meshNode"] == node for d in a.devices(True)))

    async def test_concurrent_joins_and_revoke(self):
        a, b, c, d = self.a, self.b, self.c, self.d
        create(a)
        enroll(a, b)
        enroll(b, c)
        enroll(a, d)
        await self.poll()
        self.assertEqual(len({h.room.workspace.log.version for h in self.hosts.values()}), 1)
        self.assertTrue(all(len(h.room.links) == 3 for h in self.hosts.values()))
        remove(c, b)
        remove(d, b)
        await self.poll("acd")
        self.assertEqual(a.workspace.log.version, d.workspace.log.version)
        self.assertNotIn("b", a.links)

    async def test_invite_bound_to_identity_expiry_and_scope(self):
        a, b, c = self.a, self.b, self.c
        create(a)
        ticket = issue(a, b)
        for other, code in ((c, ticket), (b, ticket[:-6] + "foobar"), (b, ""), (b, {})):
            with self.assertRaises(HTTPException):
                edit(other, "preview", code=code)
        with patch("time.time", return_value=time.time() + 960):
            with self.assertRaises(HTTPException):
                accept(b, ticket)
        self.assertIsNone(b.workspace.log)
        create(b)
        with self.assertRaises(HTTPException):
            accept(b, ticket)
        self.assertFalse(await a.pull("b"))

    async def test_forged_changes_and_outdated_confirmation(self):
        a, b, c, d = self.a, self.b, self.c, self.d
        create(a)
        enroll(a, b)
        original = a.workspace.log
        stale = dict(group=original.group, version=original.version)
        enroll(a, c)
        with self.assertRaises(HTTPException):
            edit(a, "remove", node=b.identity["nodeId"], fingerprint=sm.fingerprint(b.workspace.card()), **stale)
        for malformed in ([], 1, [{"op": "bad"}], [{"signature": "0" * 128}]):
            b.workspace.receive("a", b.links["a"], dict(membership=malformed))
        forged = copy.deepcopy(a.workspace.log.rows())
        forged[-1]["card"]["key"] = sm.raw(d.key).hex()
        b.workspace.receive("a", b.links["a"], dict(membership=forged))
        self.assertNotIn("c", b.links)
        self.assertTrue(await b.pull("a"))
        self.assertIn("c", b.links)
        self.assertFalse(mesh.permitted("POST", "/manage/workspace"))
        async with self.hosts["b"].browser() as ui:
            response = await ui.post("/manage/workspace", json={"action": "create"}, headers={"origin": "https://other"})
            self.assertEqual(response.status_code, 403)
            response = await ui.post(self.hosts["a"].base + "/manage/workspace", json={"action": "create"})
            self.assertEqual(response.status_code, 404)
        with patch.object(a, "persist", side_effect=OSError()):
            with self.assertRaises(HTTPException):
                remove(a, b)
        self.assertIn("b", a.links)

    async def test_migrate_legacy_without_implicit_admission(self):
        a, b, c = self.a, self.b, self.c
        for src, dst in ((a, b), (b, a), (b, c), (c, b)):
            await src.probe(dst.tail)
            src.change(choice(next(row for row in src.status()["peers"] if row["id"] == dst.tail.id)))
        await self.poll()
        previous = a.links["b"]["cacheEpoch"]
        create(a)
        await self.poll()
        self.assertNotIn("group", a.links["b"])
        self.assertTrue(a.connected("b"))
        self.assertFalse(b.workspace.log)
        enroll(a, b)
        await self.poll()
        self.assertEqual(a.links["b"]["cacheEpoch"], previous)
        self.assertTrue(a.connected("b"))
        self.assertTrue(b.connected("c"))
        self.assertNotIn(c.identity["nodeId"], a.members())
        self.assertNotIn(a.identity["nodeId"], c.members())
        with self.assertRaises(HTTPException):
            a.change(choice(next(row for row in a.status()["peers"] if row["id"] == "b"), "remove"))

    async def test_present_signed_admission_without_inviter(self):
        a, b, c = self.a, self.b, self.c
        create(a)
        enroll(a, b)
        enroll(b, c)
        self.assertNotIn("c", a.links)
        self.wire("a", "c")
        self.wire("c", "a")
        self.wire("b", "")
        self.assertFalse(await c.pull("a"))  # introduction only, no action
        self.assertIn("c", a.links)
        self.assertTrue(await a.pull("c"))
        self.assertTrue(await c.pull("a"))
        self.assertEqual(a.workspace.log.version, c.workspace.log.version)
        remove(a, c)
        self.assertFalse(await c.pull("a"))
        self.assertTrue(c.workspace.status()["revoked"])

    async def test_unknown_group_cannot_push_or_self_enrol(self):
        a, b, c, d = self.a, self.b, self.c, self.d
        create(a)
        create(b)
        enroll(b, c)
        spoof = sm.invite(b.key, a.workspace.card(), b.workspace.log)
        self.assertFalse(a.workspace.learn(spoof.encode(), mesh.public(b.key)))
        self.assertFalse(d.workspace.learn(spoof.encode(), mesh.public(b.key)))
        self.assertFalse(a.links)
        self.assertIsNone(d.workspace.log)
        async with self.hosts["a"].raw(b.tail.ip) as raw:
            headers = {"x-lab-key": mesh.public(b.key), "content-type": "application/octet-stream"}
            path=mesh.PREFIX + mesh.INTRODUCE
            self.assertEqual((await raw.post(path, headers=headers, content=spoof)).status_code, 403)
            self.assertEqual((await raw.post(path, headers=headers, content=b"x" * (sm.MAX_PACKET + 1))).status_code, 413)
            self.assertEqual((await raw.post(path, headers=headers | {"origin": "http://localhost"}, content=b"bad")).status_code, 403)
        self.assertFalse(a.links)

    async def test_banned_signer_cannot_expand_a_stale_partition(self):
        a, b, c, d = self.a, self.b, self.c, self.d
        create(a)
        enroll(a, b)
        enroll(b, c)
        await self.poll()
        remove(a, b)
        enroll(b, d)
        self.assertFalse(a.workspace.learn(d.workspace.ticket(a.workspace.card()).encode(), mesh.public(d.key)))
        self.assertNotIn("d", a.links)
        # An admission unseen by the revoker must not survive reconciliation.
        self.assertTrue(await c.pull("b"))
        self.assertIn("d", c.links)
        self.assertTrue(await c.pull("a"))
        self.assertNotIn("d", c.links)
        self.assertNotIn("b", c.links)

    async def test_outbound_only_sync_and_reconnect(self):
        a, b, c = self.a, self.b, self.c
        create(a)
        enroll(a, b)
        enroll(a, c)
        # Only A can dial out. B never polls A.
        self.assertTrue(await a.pull("b"))
        self.assertIn("c", b.links)
        self.assertEqual(a.workspace.log.version, b.workspace.log.version)
        remove(a, c)
        self.assertTrue(await a.pull("b"))
        self.assertNotIn("c", b.links)
        self.assertEqual(a.workspace.log.version, b.workspace.log.version)
        self.assertFalse(await c.pull("b"))
        self.assertTrue(c.workspace.status()["revoked"])

    async def test_stale_grant_cannot_block_an_independent_decision(self):
        a, b, c, d = self.a, self.b, self.c, self.d
        create(a)
        enroll(a, b)
        enroll(a, c)
        await self.poll()
        remove(a, b)
        enroll(b, d)
        # Even a stale invitee with its own valid signatures has no
        # authority to issue a removal through a cut branch.
        compromised = d.workspace.log.decide(sm.signer(d.key), op="remove",
                                             target=c.workspace.card()["signing"])
        with self.assertRaises(ValueError):
            a.workspace.log.merge(compromised.rows())
        self.assertTrue(await c.pull("b"))
        self.assertIn("d", c.links)
        self.assertTrue(await c.pull("a"))
        self.assertNotIn("d", c.links)
        self.assertEqual(a.workspace.log.version, c.workspace.log.version)
        self.assertNotIn("d", a.links)
        self.assertNotIn("b", a.links)

    async def test_disjoint_duplicate_grants_converge(self):
        a, b, c = self.a, self.b, self.c
        create(a)
        enroll(a, b)
        issue(a, c)
        c.identity["name"] = "New name"
        issue(b, c)
        left = a.workspace.log.merge(b.workspace.log.rows())
        right = b.workspace.log.merge(a.workspace.log.rows())
        self.assertEqual(left.version, right.version)
        self.assertEqual(left.active, right.active)
        self.assertEqual(len(left.active), 3)

    async def test_member_management_is_local_and_origin_checked(self):
        from fastapi import FastAPI

        a = self.a
        body = dict(action="create", fingerprint=a.workspace.status()["local"]["fingerprint"])
        async with self.hosts["a"].browser() as ui:
            self.assertEqual((await ui.post("/manage/workspace", json=body)).status_code, 200)
            self.assertEqual((await ui.post("/manage/workspace", json=body)).status_code, 409)
            group = (await ui.get("/manage/mesh")).json()["workspace"]
            self.assertIn("version", group)
        # Even a trusted LAN management user cannot enroll or remove hosts.
        app = FastAPI()
        a.install(app)
        transport = httpx.ASGITransport(app=app, client=("192.0.2.17", 5000))
        async with httpx.AsyncClient(transport=transport, base_url="http://192.0.2.2") as ui:
            group = (await ui.get("/manage/mesh")).json()["workspace"]
            self.assertTrue(group["readOnly"])
            self.assertNotIn("code", group)
            self.assertNotIn("version", group)
            self.assertNotIn("candidates", group)
            self.assertEqual((await ui.post("/manage/workspace", json=body)).status_code, 403)
            self.assertEqual((await ui.post("/manage/mesh", json={"action": "disable"})).status_code, 403)
        self.assertTrue(a.workspace.log)

    async def test_host_management_direct_relay_and_revocation(self):
        create(self.a)
        enroll(self.a, self.b)
        enroll(self.b, self.c)
        await self.poll()
        target = self.hosts["c"]
        api = target.base + "/manage/host/" + "c"*32 + "/"
        async with self.hosts["a"].browser() as ui:
            self.assertEqual((await ui.get(api+"control")).json()["nodeId"], "c"*32)
            with patch.object(target.printer, "snapshot", return_value={}):
                self.assertEqual((await ui.get(api+"devices")).status_code, 200)
            self.assertEqual((await ui.get(api+"workspace")).status_code, 404)
            self.assertEqual((await ui.get(api.replace("host/"+"c"*32,"host/"+"b"*32)+"control")).status_code,403)
            self.wire("a","b")
            self.wire("c","b")
            await self.poll()
            self.assertEqual((await ui.get(api+"control")).json()["nodeId"], "c"*32)
            target.empty = True
            target.local.update(name="C", locationName="Lab", revision="initial")
            change = dict(nodeId="c"*32, name="Pi", locationName="Lab", revision="initial")
            response = await ui.post(api+"node", json=change)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(target.local["name"], "Pi")
            self.assertEqual((await ui.post(api+"node", json=change)).status_code, 409)
            remove(self.a, self.c)
            self.assertEqual((await ui.get(api+"control")).status_code,403)

    async def test_remote_plugins_are_bound_to_the_workspace_target(self):
        create(self.a)
        enroll(self.a, self.b)
        enroll(self.b, self.c)
        await self.poll()
        api = self.hosts["c"].base + "/manage/host/" + "c"*32 + "/plugins"
        plugin = "bed-inspector"
        async with self.hosts["a"].browser() as ui:
            async def change(action):
                return await ui.post(api, json=dict(id=plugin, action=action))
            self.assertEqual((await ui.get(api)).status_code, 200)
            self.assertEqual((await change("enable")).status_code, 200)
            self.assertTrue(self.c.plugins.preferences[plugin])
            self.assertNotIn(plugin, self.a.plugins.preferences)
            self.assertNotIn(plugin, self.b.plugins.preferences)
            self.assertFalse(mesh.agent_operation("POST", "/manage/host/" + "c"*32 + "/plugins"))
            self.c.plugins.uploading = True
            self.assertEqual((await change("disable")).status_code, 409)
            self.c.plugins.uploading = False
            self.wire("a","b")
            self.wire("c","b")
            await self.poll()
            self.assertEqual((await change("disable")).status_code, 200)
            self.assertFalse(self.c.plugins.preferences[plugin])
            self.assertEqual((await change("remove")).status_code, 200)
            self.assertNotIn(plugin, self.c.plugins.preferences)
            remove(self.a, self.c)
            self.assertEqual((await change("enable")).status_code, 403)
            self.assertNotIn(plugin, self.c.plugins.preferences)

    async def test_tail_trial_requires_fresh_connection(self):
        create(self.a)
        def request(method, port):
            return mesh.Request(dict(type="http", method=method, client=("100.64.1.2", port),
                                **{"labtender.operator":"tail:mobile", "labtender.remote":True}))
        post = request("POST", 4001)
        self.a.network_edit({"action":"pause"}, post)
        self.assertTrue(post.scope["labtender.reconnect"])
        self.assertNotIn("receipt", self.a.network_status(request("GET",4001)))
        self.assertIn("receipt", self.a.network_status(request("GET",4002)))
        self.a.finish_trial()

    async def test_network_trial_timeout_confirmation_and_restart(self):
        create(self.a)
        room = self.a
        def request(method, owner="test"):
            return mesh.Request(dict(type="http",method=method, **{"labtender.operator":owner}))
        post = request("POST")
        original = room.state.copy()
        self.assertNotIn("receipt", room.network_edit({"action":"pause"}, post))
        self.assertTrue(room.paused)
        self.assertNotIn("receipt", room.network_status(request("GET","other")))
        token = room.network_status(request("GET"))["receipt"]
        with self.assertRaises(HTTPException):
            room.network_edit({"action":"keep","receipt":token},request("POST","other"))
        room.trial_until = 0
        with self.assertRaises(HTTPException):
            room.network_edit({"action":"keep","receipt":token},post)
        room.finish_trial()
        self.assertEqual(room.state,original)
        room.network_edit({"action":"pause"},post)
        room.network_edit({"action":"keep","receipt":room.network_status(request("GET"))["receipt"]},post)
        self.assertTrue(room.paused)
        self.assertNotIn("networkTrial",room.state)
        room.change({"action":"pause"})
        room.network_edit({"action":"pause"},post)
        room.trial_timer.cancel()
        restored = mesh.Mesh(room.path, room.identity, room.persist)
        self.assertNotIn("networkTrial",restored.state)
        self.assertTrue(restored.paused)

    async def test_member_relay_still_requires_personal_confirmation(self):
        create(self.a)
        enroll(self.a, self.b)
        enroll(self.b, self.c)
        await self.poll()
        self.wire("a", "b")
        self.wire("c", "b")
        await self.poll()
        target = self.hosts["c"]
        async with self.hosts["a"].browser() as ui:
            api = target.base + "/manage/reprint/"
            prepared = await ui.post(api + "prepare", json={"device": "test", "record": 1})
            self.assertEqual(prepared.status_code, 200, prepared.text)
            token = prepared.json()["token"]
            self.assertIn(token, target.admin.state.reprints.tickets)
            bed = await ui.post(api + "bed", json={"token": token})
            body = dict(token=token, check=bed.json()["check"], slots=[0, 2], cleared=True, confirmed=True)
            for key in ("confirmed", "cleared"):
                self.assertEqual((await ui.post(api + "start", json=body | {key: False})).status_code, 400)
            target.printer.client.publish.assert_not_called()
            remove(self.a, self.c)
            self.assertNotEqual((await ui.post(api + "start", json=body)).status_code, 202)
            target.printer.client.publish.assert_not_called()

    async def test_group_scoped_auth_and_dropped_write(self):
        from test_studio_mesh import SPEED, LEVEL, running

        a, b = self.a, self.b
        create(a)
        enroll(a, b)
        await self.poll()
        # The identical pair of keys cannot carry an unscoped request.
        with patch.dict(a.links, {"b": {k:v for k, v in a.links["b"].items() if k != "group"}}):
            unsigned_scope = a.sign("b", "GET", mesh.OVERVIEW)
        target = self.hosts["b"]
        async with target.raw(a.tail.ip) as raw:
            path = mesh.PREFIX + mesh.OVERVIEW
            self.assertEqual((await raw.get(path, headers=unsigned_scope)).status_code, 403)
            signed_scope = a.sign("b", "GET", mesh.OVERVIEW)
            self.assertEqual((await raw.get(path, headers=signed_scope)).status_code, 200)
            self.assertEqual((await raw.get(path, headers=signed_scope)).status_code, 403)
        running(target.printer)
        transport = a.transport
        attempts = []
        async def drop_receipt(request):
            result = await transport.handle_async_request(request)
            if request.method == "POST" and request.url.path.endswith(SPEED):
                attempts.append(request.url.path)
                await result.aclose()
                raise httpx.ReadError("receipt lost")
            return result
        a.transport = httpx.MockTransport(drop_receipt)
        async with self.hosts["a"].browser() as ui:
            result = await ui.post(target.base + SPEED, json=LEVEL)
            self.assertIn(result.status_code, (502, 503))
        self.assertEqual(len(attempts), 1)
        target.printer.client.publish.assert_called_once()

    async def test_rekey_while_another_member_offline_drops_old_authority(self):
        a, b, c = self.a, self.b, self.c
        create(a)
        enroll(a, b)
        enroll(a, c)
        await self.poll()
        epoch = c.links["b"]["cacheEpoch"]
        prior = b.sign("c", "GET", mesh.OVERVIEW)
        remove(a, b)
        b.change({"action": "disable"})
        b.change({"action": "enable"})
        enroll(a, b)
        # C receives both decisions together. No lingering old trust.
        self.assertTrue(await c.pull("a"))
        self.assertEqual(a.workspace.log.version, c.workspace.log.version)
        self.assertNotIn(b.identity["nodeId"], b.studio.blocked())
        self.assertNotEqual(c.links["b"]["cacheEpoch"], epoch)
        self.assertEqual(c.links["b"]["key"], mesh.public(b.key))
        async with self.hosts["c"].raw(b.tail.ip) as raw:
            self.assertEqual((await raw.get(mesh.PREFIX + mesh.OVERVIEW, headers=prior)).status_code, 403)
        self.assertTrue(await c.pull("b"))
        self.assertTrue(await b.pull("c"))

    async def test_expired_invitations_can_be_reissued_by_another_member(self):
        a, b, c = self.a, self.b, self.c
        create(a)
        enroll(a, b)
        first = issue(a, c)
        await self.poll("ab")
        recipient = sm.summary(c.workspace.card())
        with patch("time.time", return_value=time.time() + 970):
            with self.assertRaises(HTTPException):
                accept(c, first)
            renewed = edit(b, "ticket", node=recipient["node"], fingerprint=recipient["fingerprint"])
            accept(c, renewed["ticket"])
        self.assertEqual(b.workspace.log.version, c.workspace.log.version)
        self.assertTrue(await c.pull("b"))

    async def test_relayed_address_is_a_hint_only_for_a_signed_member(self):
        import lan_mesh

        a, b, c = self.a, self.b, self.c
        for h in (self.hosts["a"], self.hosts["c"]):
            r = h.room
            r.direct = lan_mesh.Direct(r, {}, h.inbound)
            _, r.direct.der = lan_mesh.credentials()
            r.direct.alive = True
        create(a)
        enroll(a, b)
        # A discovery beacon on an untrusted LAN omits C's tailnet IP.
        c.status()
        public = c.workspace.hello({"x-lab-members": "2"})["candidate"]
        self.assertFalse(public["overlay"])
        issued = edit(b, "invite", code=sm.encode_card(public), fingerprint=sm.fingerprint(public))
        accept(c, issued["ticket"])
        self.wire("a", "b")
        self.wire("c", "b")
        await self.poll()
        self.assertNotIn("overlay", a.links["c"])
        self.assertIn(c.identity["nodeId"], a.members())
        alias = mesh.Machine("campus", "37", c.tail.ip, "VPN")
        a.update(a.tail, {"b": b.tail, alias.id: alias})
        a.discover_shortcuts(lambda *_: None)
        self.assertEqual(a.overlay_target("c"), c.tail.ip)
        self.assertFalse(a.connected("c"))
        self.assertNotIn("overlay", a.links["c"])
        self.assertNotIn(c.identity["nodeId"], a.shortcuts)
        a.reverse_hints.clear()
        advertised = a.studio.learned["b"][c.identity["nodeId"]].contact
        advertised["ip"] = b.tail.ip
        a.discover_shortcuts(lambda *_: None)
        self.assertIsNone(a.overlay_target("c"))
        self.assertNotIn("overlay", a.links["c"])

    async def test_local_unpair_is_not_a_veto_on_other_signed_changes(self):
        a, b, c, d = self.a, self.b, self.c, self.d
        await a.probe(c.tail)
        a.change(choice(next(r for r in a.status()["peers"] if r["id"] == "c")))
        a.change(choice(next(r for r in a.status()["peers"] if r["id"] == "c"), "remove"))
        create(a)
        with self.assertRaises(HTTPException):
            issue(a, c)
        enroll(a, b)
        enroll(a, d)
        await self.poll("abd")
        enroll(b, c)
        remove(b, d)
        await self.poll("abc")
        self.assertEqual(a.workspace.log.version, b.workspace.log.version)
        self.assertEqual(set(a.links), {"b"})
        self.assertIn("Ubuntu", a.workspace.status()["problem"])
        self.assertIn(c.identity["nodeId"], a.studio.blocked())
        self.assertNotIn(c.identity["nodeId"], a.members())
        self.assertFalse(a.workspace.introduction(mesh.public(c.key)))
        self.assertFalse(await c.pull("a"))
        clone = mesh.Mesh(a.path, a.identity, a.persist)
        self.assertEqual(set(clone.links), {"b"})
        self.assertIn(c.identity["nodeId"], clone.studio.blocked())

    async def test_browser_admission_and_removal_without_a_second_pairing(self):
        async def post(client, action, **fields):
            response = await client.post("/manage/workspace", json=dict(action=action, **fields))
            self.assertEqual(response.status_code, 200, (action, response.status_code))
            return response.json()

        async def view(client):
            return (await client.get("/manage/mesh")).json()["workspace"]

        async with self.hosts["a"].browser() as mac, self.hosts["b"].browser() as pi:
            info = await view(mac)
            await post(mac, "create", fingerprint=info["local"]["fingerprint"])
            info, guest = await view(mac), await view(pi)
            state = dict(group=info["group"], version=info["version"], code=guest["code"])
            identity = await post(mac, "inspect", **state)
            self.assertEqual(identity, guest["local"])
            receipt = await post(mac, "invite", fingerprint=identity["fingerprint"], **state)
            self.assertFalse(self.b.workspace.log)
            preview = await post(pi, "preview", code=receipt["ticket"])
            self.assertEqual(preview["group"], info["group"])
            await post(pi, "join", code=receipt["ticket"], version=preview["version"],
                       group=preview["group"])
            await self.poll("ab")
            roster = await view(pi)
            creator, = [m for m in roster["members"] if m["node"] == info["local"]["node"]]
            self.assertTrue(creator["online"])
            self.assertEqual(creator["transport"], "tailscale")
            await post(pi, "remove", group=roster["group"], version=roster["version"],
                       node=creator["node"], fingerprint=creator["fingerprint"])
            self.assertFalse(await self.a.pull("b"))
            self.assertTrue((await view(mac))["revoked"])
            self.assertEqual(len((await view(pi))["members"]), 1)

    async def test_concurrent_readmission_cannot_resurrect_unseen_descendants(self):
        a, b, c, d = self.a, self.b, self.c, self.d
        create(a)
        enroll(a, b)
        remove(a, b)
        before = a.workspace.log
        # A and a disconnected B have both checked C's original identity.
        # C accepted B's invitation and invited D without seeing A's grant.
        issue(a, c)
        enroll(b, c)
        issue(c, d)
        first = before.merge(c.workspace.log.rows()).merge(a.workspace.log.rows())
        second = a.workspace.log.merge(c.workspace.log.rows())
        self.assertEqual(first.version, second.version)
        self.assertEqual(set(first.active), set(second.active))
        self.assertEqual({row["id"] for row in first.active.values()}, {"a", "c"})
        # A new, explicit admission after reconciliation can grant access
        # to D's replacement identity. No reactivation of its discarded key.
        c.workspace.apply(second)
        d.change({"action": "disable"})
        d.change({"action": "enable"})
        enroll(c, d)
        await self.poll("acd")
        self.assertEqual(a.workspace.log.version, d.workspace.log.version)
        self.assertEqual(a.links["d"]["key"], mesh.public(d.key))
        self.assertEqual(set(a.links), {"c", "d"})

    async def test_restart_keeps_unverifiable_roster_isolated_without_overwriting_it(self):
        a, b = self.a, self.b
        create(a)
        enroll(a, b)
        good = a.path.read_bytes()
        for failure in ("signature", "key", "group", "ledger", "omission"):
            with self.subTest(failure=failure):
                state = json.loads(good)
                if failure == "signature":
                    state["membership"][-1]["signature"] = "0" * 128
                elif failure == "key":
                    state["links"]["b"]["key"] = mesh.public(self.c.key)
                elif failure == "group":
                    state["links"]["b"].pop("group")
                elif failure == "ledger":
                    state.pop("membership")
                else:
                    state["links"].clear()
                a.persist(a.path, state)
                invalid = a.path.read_bytes()
                clone = mesh.Mesh(a.path, a.identity, a.persist, a.transport)
                clone.update(a.tail, {"b": b.tail})
                self.assertTrue(clone.status()["workspaceInvalid"])
                self.assertFalse(clone.links)
                self.assertFalse(clone.available)
                self.assertFalse(clone.can_snapshot("b"))
                with self.assertRaises(HTTPException):
                    clone.change({"action": "disable"})
                self.assertEqual(a.path.read_bytes(), invalid)
        a.path.write_bytes(good)
        clone = mesh.Mesh(a.path, a.identity, a.persist, a.transport)
        clone.update(a.tail, {"b": b.tail})
        self.assertTrue(await clone.pull("b"))
