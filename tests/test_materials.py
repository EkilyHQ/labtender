import tempfile
import time
import unittest
from pathlib import Path
from materials import Reports, Inventory, ribbon_batch
from printers import normalize


def batch(model, at, level, tag="abcd123456781234", slot=0, reading=False, known=True):
    tray = dict(
        id=slot,
        tray_type="PLA",
        tray_sub_brands="PLA Basic",
        tray_color="3F8E43FF",
        remain=level,
        tray_uuid=tag,
    )
    bits = f"{1<<slot:x}"
    patch = dict(
        ams=dict(
            ams=[dict(id=0, tray=[tray])],
            tray_exist_bits=bits,
            tray_reading_bits=bits if reading else "0",
            tray_is_bbl_bits=bits if known else "0",
        )
    )
    reports = Reports()
    reports.update(model, patch, patch, normalize(patch, model)["materials"], at)
    return dict(id=model, name="Printer " + model, model=model), *reports.drain(True)


class Materials(unittest.TestCase):
    def test_current_slot_survives_local_clock_correction(self):
        inv = Inventory(None)
        now = time.time()
        inv.collect([batch("X2D", now+100, 85)])
        actual = batch("X2D", now, 60, slot=1)
        actual[0].update(online=True, updated=now)
        inv.collect([actual])
        row, = inv.response()["items"]
        self.assertTrue(row["loaded"])
        self.assertEqual((row["lastSeen"], row["remaining"], row["remainingAt"]), (now, 60, now))
        self.assertEqual(row["slot"], next(iter(actual[2])))

    def test_dual_nozzles_follow_current_unit_slot_and_selected_tool(self):
        tools = dict(state=33042, info=[
            dict(id=1, snow=3, star=1, info=1102),
            dict(id=0, snow=0xFF00, info=1534),
        ])
        data = dict(device=dict(extruder=tools), vir_slot=[dict(id="255", tray_type="PLA")],
                    ams=dict(tray_now="0", ams=[dict(id=0, tray=[
                        dict(id=0, tray_type="PLA"), dict(id=3, tray_type="PLA")])]))

        def slots(model="X2D"):
            return [(t.get("nozzle"), t["active"]) for t in normalize(data, model)["materials"]]

        self.assertEqual(slots(), [(None, False), (2, True), (1, False)])
        tools["state"] = 2
        self.assertEqual(slots(), [(None, False), (2, False), (1, True)])
        self.assertEqual(slots("A1"), [(None, True), (None, False), (None, False)])
        tools["info"][1]["info"] = 0
        self.assertEqual(slots()[-1], (None, False))
        tools["info"][0]["snow"] = 0xFEFF
        self.assertEqual(slots(), [(None, False)] * 3)
        tools["info"][0]["snow"] = 0x103
        data["ams"]["ams"][0]["id"] = 1
        self.assertEqual(slots()[1], (2, False))

    def test_live_slot_names(self):
        tray = dict(tray_type="PLA", tray_info_idx="GFA00", tray_color="8E9089FF")
        ams = dict(ams=[dict(id=0, tray=[dict(tray, id=i, tray_id_name="A00-W1") for i in range(3)])],
                   tray_reading_bits="2", tray_exist_bits="3")
        slots = normalize(dict(ams=ams, vt_tray=tray), "X2D")["materials"]
        self.assertEqual([s.get("colorName") for s in slots], ["玉石白", None, None, "灰色"])
        self.assertNotIn("tray_id_name", slots[0])
        self.assertEqual([s.get("materialName") for s in slots], ["PLA Basic", None, None, "PLA Basic"])

    def test_official_support_and_manual_tray(self):
        support = dict(tray_type="PLA-S", tray_info_idx="GFS05", tray_id_name="S05-C0",
                       tray_sub_brands="Support for PLA", tray_color="00000000")
        manual = dict(tray_type="PLA", tray_color="F98C36FF")
        a, b = normalize(dict(vir_slot=[support, manual]), "X2D")["materials"]
        self.assertEqual((a["materialName"], a["colorName"]), ("Support for PLA/PETG", "半透明"))
        self.assertEqual(a["type"], "PLA-S")
        self.assertNotIn("materialName", b)
        self.assertNotIn("colorName", b)

    def test_cached_remaining_follows_identified_spool_only(self):
        inv = Inventory(None)
        slot = "AMS Lite 1 · 1"
        inv.collect([batch("X2D", 10, 0)])
        transfer = batch("A1", 20, 100)
        inv.collect([transfer])
        key = transfer[2][slot]
        self.assertEqual(inv.cached_remaining("A1", key, slot), 0)
        self.assertIsNone(inv.cached_remaining("X2D", key, slot))
        replacement = batch("A1", 30, 100, tag="12345678")
        inv.collect([replacement])
        self.assertIsNone(inv.cached_remaining("A1", key, slot))
        self.assertIsNone(inv.cached_remaining("A1", replacement[2][slot], slot))
        untagged = batch("X2D", 40, 70, tag="")
        inv.collect([untagged])
        self.assertIsNone(inv.cached_remaining("X2D", untagged[2]["AMS 1 · 1"], "AMS 1 · 1"))

    def test_transfer_and_persistence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "inventory.json"
            inv = Inventory(path)
            inv.collect([batch("A1", 10, 100)])
            first = inv.response()["items"][0]
            self.assertIsNone(first["remaining"])
            self.assertIsNone(first["remainingAt"])
            inv.collect([batch("X2D", 20, 49, slot=2)])
            inv.collect([batch("A1", 30, 100, slot=1)])
            inv.flush()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("abcd123456781234", path.read_text())
            inv = Inventory(path)
            (item,) = inv.response()["items"]
            self.assertEqual(
                (
                    item["firstSeen"],
                    item["lastSeen"],
                    item["remainingAt"],
                    item["remaining"],
                    item["remainingSource"],
                ),
                (10, 30, 20, 49, "Printer X2D"),
            )
            self.assertEqual(item["slot"], "AMS Lite 1 · 2")
            self.assertFalse(item["loaded"])
            inv.collect([batch("X2D", 40, -1)])
            inv.collect([batch("X2D", 50, 100, known=False)])
            self.assertEqual(inv.response()["items"][0]["remainingAt"], 20)
            inv.collect([batch("X2D", 60, 0)])
            (item,) = inv.response()["items"]
            self.assertEqual((item["remainingAt"], item["remaining"]), (60, 0))

    def test_no_time_refresh_on_unrelated_messages(self):
        reports = Reports()
        p = {
            "ams": {
                "ams": [
                    {"id": 0, "tray": [{"id": 0, "tray_type": "PLA", "remain": 61}]}
                ],
                "tray_is_bbl_bits": "1",
            }
        }
        items = normalize(p, "X2D")["materials"]
        reports.update("x", p, p, items, 55)
        reports.update("x", {"ams": {"tray_now": "1"}}, p, items, 60)
        reports.update("x", {"mc_percent": 1}, p, items, 70)
        rows, slots = reports.drain(True)
        self.assertEqual(rows[0]["remainingAt"], 55)
        self.assertEqual(len(slots), 1)
        self.assertEqual(reports.drain(False), ([], {}))

    def test_same_poll_and_different_rolls(self):
        inv = Inventory(None)
        inv.collect([batch("A1", 20, 100), batch("X2D", 19, 49)])
        (item,) = inv.response()["items"]
        self.assertEqual(
            (item["remaining"], item["remainingAt"], item["lastSeen"]), (49, 19, 20)
        )
        inv.collect([batch("X2D", 21, 100, tag="bb22ff111234")])
        self.assertEqual(len(inv.rows), 2)
        inv.collect([batch("X2D", 22, 100, tag="00000000", slot=i) for i in range(2)])
        self.assertEqual(len(inv.rows), 4)
        inv.collect([batch("X2D", 30, 78, tag="abcd123456789", reading=True)])
        self.assertEqual(len(inv.rows), 4)
        self.assertFalse(inv.loaded)

    def test_placeholder_never_updates_at_collection(self):
        inv = Inventory(None)
        inv.collect([batch("X2D", 1, 49)])
        device, rows, slots = batch("A1", 2, 100)
        rows[0].update(remaining=100, remainingAt=2)
        inv.collect([(device, rows, slots)])
        (item,) = inv.response()["items"]
        self.assertEqual((item["remaining"], item["remainingAt"]), (49, 1))

    def test_ribbon_per_device_with_separate_readings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "inventory.json"
            inv = Inventory(path)
            device = dict(
                id="photo",
                model="Smart 2 Pro",
                name="Printer",
                online=True,
                ribbon=0,
                updated=10,
            )
            inv.collect([batch("A1", 10, 100), ribbon_batch(device)])
            self.assertEqual(len(inv.response()["items"]), 1)
            self.assertEqual(inv.response()["ribbons"][0]["remaining"], 0)
            inv.flush()
            inv = Inventory(path)
            for level in [None, -1, 101]:
                inv.collect([ribbon_batch(device | dict(ribbon=level, updated=12))])
                (row,) = inv.response()["ribbons"]
                self.assertFalse(row["loaded"])
                self.assertEqual(row["remainingAt"], 10)
            inv.collect([ribbon_batch(device | dict(ribbon=100, updated=15))])
            (row,) = inv.response()["ribbons"]
            self.assertTrue(row["loaded"])
            self.assertEqual(
                (row["remaining"], row["remainingAt"], row["firstSeen"]), (100, 15, 10)
            )
            inv.collect([ribbon_batch(device | dict(online=False, updated=20))])
            self.assertEqual(inv.response()["ribbons"][0]["remainingAt"], 15)

class RibbonCacheTests(unittest.TestCase):
    def test_old_record_bound_before_removal(self):
        from shared_devices import fingerprint
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "materials.json"
            device = dict(id="photo", name="Printer", model="Smart 2 Pro", online=True, updated=10, ribbon=60)
            inv = Inventory(path)
            inv.collect([ribbon_batch(device)])
            inv.flush()
            inv = Inventory(path)
            old = inv.response()["ribbons"][0]
            inv.bind_ribbons({})
            self.assertNotIn("physical", inv.response(set())["ribbons"][0])
            for field in ("ipp_uuid", "serial"):
                self.assertEqual(fingerprint({field:"ABC123456"}), fingerprint({field:"abc123456"}))
            key = fingerprint(dict(ipp_uuid="printer-uuid-1234"))
            inv.bind_ribbons({"photo":key})
            inv.flush()
            cache = Inventory(path)
            row = cache.response(set())["ribbons"][0]
            self.assertTrue(row["removed"])
            self.assertEqual((row["id"],row["remaining"],row["physical"]), (old["id"],60,key))
            self.assertFalse(cache.response({"photo"})["ribbons"][0]["removed"])
