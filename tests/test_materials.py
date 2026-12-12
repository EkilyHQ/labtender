import tempfile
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
