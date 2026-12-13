import unittest

from materials import COLORS, color_fields, record, combine


class CatalogTests(unittest.TestCase):
    def test_all_short_codes(self):
        self.assertEqual(len(COLORS), 342)
        for (profile, code), (number, name, colors) in COLORS.items():
            row = record("demo", dict(tray_info_idx=profile, tray_id_name=profile[2:]+"-"+code),
                         dict(status="loaded", type="test", color=None, label="1", remaining=None), 1)
            self.assertEqual(color_fields(row), dict(colorNumber=number, colorName=name, colorSource="tray_id_name"))

    def test_primary_and_fallback(self):
        def lookup(profile, code, color):
            return color_fields(dict(profile=profile, colorCode=code, color=color)).get("colorName")
        self.assertEqual(lookup("GFA00", "G2", "00AE42"), "圣诞绿")
        self.assertEqual(lookup("GFA00", "G6", "3F8E43"), "拓竹绿")
        self.assertEqual(lookup("GFA00", "M0", None), "蓝白渐变")
        self.assertEqual(lookup("GFC00", "C1", None), "透明")
        self.assertEqual(lookup("GFC00", "K0", "000000"), "黑色")
        self.assertEqual(lookup("GFS05", "C0", None), "半透明")
        self.assertEqual(lookup("GFS05", "K0", "000000"), "黑色")
        self.assertIsNone(lookup("GFC00", None, "000000"))
        self.assertEqual(lookup("GFA00", None, "00B1B7"), "松石绿")
        self.assertEqual(lookup("GFA01", None, "FFFFFF"), "象牙白")
        self.assertIsNone(lookup("GFA00", "ZZ", "FFFFFF"))
        self.assertIsNone(lookup("GFA00", None, "FF9017"))

    def test_partial_and_mismatched_reports(self):
        def observe(label):
            return record("demo", dict(tray_info_idx="GFA00", tray_id_name=label, tray_uuid="ab12345678123456"),
                          dict(status="loaded", type="PLA", color="FFFFFFFF", label="1", remaining=None), 1)
        original = observe("A00-W1")
        self.assertEqual(combine(original, observe(None))["colorCode"], "W1")
        for invalid in ("A17-Y0", "invalid"):
            self.assertFalse(color_fields(combine(original, observe(invalid))))
