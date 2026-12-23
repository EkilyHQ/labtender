"""Mixed-version dashboards use an unchanged disk config and the sender's delta order."""

import copy
import json
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import device_support
import device_templates
import mesh
import nodes
import peer_details
import recovery
import replica_data
import studio_mesh
import template_catalog
import test_mesh as fixtures
from test_mesh import A, B


class RetiredBindings(unittest.TestCase):
    def setUp(self):
        old = Path(__file__).resolve().parents[1] / "templates/registry/official.json"
        self.official = json.loads(old.read_bytes())
        self.mill = self.official["templates"]["makera-cnc"]
        self.custom = "custom-" + "a" * 32
        self.sid = "studio-" + "b" * 32

    def test_unsubscribe_preserves_opaque_retired_binding_and_another_revision(self):
        old = dict(self.mill, name="Custom", model="Workshop")
        printer = device_templates.BUILTINS["princiao-smart-2-pro"]
        slug = self.sid + ":table"
        archived = template_catalog.effective_id(slug, old)
        active = template_catalog.effective_id(slug, printer)
        disabled = dict(id="a", templateId=archived, host="192.0.2.10", enabled=True)
        photo = dict(id="b", templateId=active, host="192.0.2.10", enabled=True)
        library = dict(revision=3, templates={"table": old})
        cfg = dict(templateSubscriptions={self.sid: dict(catalog=library)},
                   devices=[disabled, photo], retainedTemplates={active: printer})
        original = copy.deepcopy(disabled)
        self.assertEqual(device_support.configured(cfg), [photo])
        cfg.update(template_catalog.preserve(cfg, {"templateSubscriptions": {}}))
        self.assertEqual(cfg["retainedTemplates"], {archived: old, active: printer})
        saved = json.loads(json.dumps(cfg))
        self.assertEqual(device_templates.prepare(saved)[active], printer)
        self.assertEqual(device_support.configured(saved), [saved["devices"][1]])
        self.assertEqual(saved["devices"][0], original)
        self.assertNotIn(archived, replica_data.template_data(saved)["pinned"])

    def test_identity_learning_only_modifies_supported_row_even_on_id_collision(self):
        old = dict(id="printer", enabled=True, templateId="makera-cnc")
        photo = dict(id="printer", enabled=True, templateId="princiao-smart-2-pro")
        saved = []
        watcher = recovery.AddressRecovery(dict(devices=[old, photo]), {}, [], None, None,
                                           lambda rows, _: saved.append(rows))
        watcher.learn({"printer": SimpleNamespace(ipp_uuid="printer-uuid")})
        self.assertIs(saved[0][0], old)
        self.assertNotIn("ipp_uuid", old)
        self.assertEqual(saved[0][1]["ipp_uuid"], "printer-uuid")

    def test_catalog_filters_legacy_readers_but_keeps_supported_definitions_and_history(self):
        library = dict(revision=9, templates={"table": self.mill, "photo": device_templates.BUILTINS["princiao-smart-2-pro"]})
        sid = self.sid
        pinned = template_catalog.effective_id(sid + ":table", self.mill)
        cfg = dict(
            templates={self.custom: self.mill},
            officialCatalog=self.official,
            templateSubscriptions={sid: dict(name="Lab", catalog=library)},
            retainedTemplates={pinned: self.mill},
            devices=[
                dict(id="one", templateId=self.custom, model="Custom", name="Spare"),
                dict(id="two", templateId=pinned, name="Workstation"),
                dict(id="three", model="Makera CNC", name="Old"),
                dict(id="four", templateId="makera-cnc", name="Retired", enabled=False),
                dict(id="cnc", templateId="bambu-a1", name="Mill"),
            ],
        )
        stored = copy.deepcopy(cfg)
        catalog = device_templates.prepare(cfg)
        self.assertEqual(cfg["devices"][:-1], stored["devices"][:-1])
        self.assertEqual([d["id"] for d in device_support.configured(cfg)], ["cnc"])
        self.assertIn(template_catalog.effective_id(sid + ":photo", library["templates"]["photo"]), catalog)
        self.assertTrue(all(d["driver"] != "udp-status" for d in catalog.values()))
        self.assertEqual(template_catalog.plan(cfg, library, sid), {})
        self.assertEqual(template_catalog.preserve(cfg, {})["retainedTemplates"], {pinned: self.mill})
        self.assertEqual(template_catalog.Updates(cfg, None, None).status()["sources"][0]["count"], 1)
        with self.assertRaises(device_templates.TemplateError):
            template_catalog.publish(cfg, [self.custom])
        defs = replica_data.template_data(cfg)
        self.assertNotIn("udp-status", json.dumps(defs))
        replica_data.check_templates(defs)
        # An archived format can be validated without registering a live reader.
        old = dict(defs, official=self.official, local={self.custom: self.mill})
        replica_data.check_templates(old)
        with self.assertRaises(ValueError):
            replica_data.check_templates(dict(old, local={self.custom: dict(self.mill, code="secret")}))
        self.assertEqual(cfg["templates"], stored["templates"])
        self.assertEqual(cfg["templateSubscriptions"], stored["templateSubscriptions"])

    def test_legacy_device_does_not_change_live_count_or_reserve_an_address(self):
        import os
        with patch.dict(os.environ, LABTENDER_DEMO="1"):
            import app
        old = dict(id="old", host="192.0.2.10", templateId="makera-cnc")
        photo = dict(id="photo", host="192.0.2.10", name="Photo", templateId="princiao-smart-2-pro")
        cfg = dict(devices=[old, photo], lan="192.0.2.0/24", interface="eth0", hosts=[])
        with patch.object(app, "adapter") as create:
            self.assertEqual(len(app.load_devices(cfg, None)), 1)
            self.assertIs(create.call_args.args[0], photo)
        sample = dict(timestamp=1, system={}, devices=[
            dict(kind="cnc", online=True, errors=["old"], state="FAILED"),
            dict(kind="photo", online=True, errors=[], state="IDLE")])
        node = nodes.describe(nodes.initialize(None, None), cfg, sample, {}, "test", {}, None,
                              demo=False, private=False, online=True)
        self.assertEqual(node["devices"], dict(configured=1, online=1, offline=0, disabled=0, issues=0))
        self.assertNotIn("enabled", old)
        self.assertEqual(cfg["devices"], [old, photo])


class OldMember(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.MeshTests.asyncSetUp(self)
        await fixtures.MeshTests.pair(self)
        await self.left.views.start()
        self.addAsyncCleanup(self.left.views.close)
        node = self.b.local["nodeId"]
        self.host = dict(
            schema=1, nodeId=node, name="Printer host", version="0.31.33",
            locationName="Lab", studioName="Test", updated=time.time(),
            system=dict.fromkeys(peer_details.METRICS, 8),
            hardware=dict(model=None, os="Linux", arch="arm64", cores=4),
            devices=dict(configured=3, online=3, issues=1, offline=0, disabled=0), tailscale="",
            software=dict(phase="idle", latest=None, checked=0, supported=True,
                          auto=False, failed=False), sync={}, receipt={},
        )
        self.rows = [
            dict(nodeId=node, id=key, name=label, kind=kind, errors=[], panels=[], state="RUNNING",
                 online=True, progress=value)
            for key, label, kind, value in (
                ("front", "A1", "3d", 10), ("retired", "Mill", "cnc", 31), ("last", "X2D", "3d", 50))
        ]
        self.rows[1]["errors"] = ["Old fault"]

    async def test_wire_delta_addresses_original_index_across_retired_row(self):
        room = self.left
        link = room.links[B.id]
        stream = mesh.StatusEncoder(True)
        base = None
        for seq in range(2):
            self.rows[2]["progress"] = 50 + seq
            packet = json.loads(stream.encode(dict(devices=self.rows, host=self.host)))
            if seq:
                self.assertEqual(packet["rows"], [[2, {"progress": 51}, []]])
            base = mesh.merge_status(base, packet, seq)
            self.assertTrue(await room.accept_status(B.id, B, A, link, mesh.encode_status(base), None,
                                                     preflight=True))
            self.assertEqual(len(base["devices"]), 3)
            self.assertEqual([r["progress"] for r in room.devices()], [10, 50 + seq])
            self.assertEqual([r["id"] for r in room.topology()["peers"][0]["devices"]], ["front", "last"])
            self.assertEqual(room.details[B.id]["devices"],
                             dict(configured=2, online=2, offline=0, disabled=0, issues=0))
        # An authentic empty supported list is authoritative. Do not resurrect
        # a previous printer when the host reports only a retired device.
        body = mesh.encode_status(dict(devices=[self.rows[1]], host=self.host))
        self.assertTrue(await room.accept_status(B.id, B, A, link, body, None, preflight=True))
        self.assertEqual(room.devices(dashboard=True), [])
        self.assertEqual(room.topology()["peers"][0]["devices"], [])

    async def test_old_cache_cold_start_and_relay_both_keep_printer_ids(self):
        room = self.left
        # Write an actual old-style display checkpoint rather than relying on
        # observe(), which filters retired devices in the current release.
        safe = [dict(r, online=False) for r in self.rows]
        room.views._checkpoint_devices(B.id, time.time(), safe)
        await room.views.close()
        restored = mesh.Mesh(room.path, room.identity.copy(), room.persist)
        await restored.views.start()
        self.addAsyncCleanup(restored.views.close)
        cached = restored.devices(dashboard=True)
        self.assertEqual([d["nativeName"] for d in cached], ["A1", "X2D"])
        self.assertFalse(any(d["online"] or d["canReprint"] for d in cached))
        self.assertEqual(len(restored.topology()["peers"][0]["devices"]), 2)
        remote = studio_mesh.read_member(
            dict(path=[self.host["nodeId"]], seal="f"*64, online=True, transport="lan",
                 devices=self.rows, name="Old host", detail=self.host), "a"*32, "c"*32)
        self.assertEqual([r["id"] for r in remote.rows], ["front", "last"])
        self.assertEqual(remote.detail["devices"]["configured"], 2)
        self.assertEqual(remote.detail["devices"]["issues"], 0)
        self.assertEqual(len(remote.export()["devices"]), 2)
        self.assertEqual(self.host["devices"]["configured"], 3)
