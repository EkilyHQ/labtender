"""Small printable-motion examples. No toolpath leaves the test process."""
import hashlib
import io
import math
import unittest
import zipfile
from unittest.mock import patch

from slice_stats import analyze, estimate

START = b"""; BambuStudio 02.08
; filament_density: 1,2
; filament_diameter: 2,2
; change_filament_gcode = ; FLUSH_START\\nG1 E1000 F5\\n; FLUSH_END
M83
T0
G1 E100 F60
; CHANGE_LAYER
; FEATURE: Outer wall
G1 X0 Y0 F600
"""

FLUSH = b"""; FLUSH_START
G1 E10 F60
G1 E-3
G1 E4
; FLUSH_END
"""

TOWER = b"""; FEATURE: Prime tower
; WIPE_TOWER_START
G1 X3 Y4 E10 F600
G1 E-2 F1300
G1 E2 F600
T1
M621 S1A
""" + FLUSH + b"""; FLUSH_START
G1 E2 F120
; FLUSH_END
G1 E80 F90
G1 X3 Y14 E5 F300
; WIPE_TOWER_END
; FEATURE: Sparse infill
G1 X30 Y1 E200
"""


def stats(body):
    return estimate(io.BytesIO(START + body))


def archive():
    buf = io.BytesIO()
    # Identical test uploads must hash alike even across a ZIP timestamp boundary.
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("Metadata/plate_1.gcode"), START + TOWER)
        z.writestr(zipfile.ZipInfo("Metadata/plate_2.gcode"), START + b"G1 X3 Y6 E5")
        z.writestr(zipfile.ZipInfo("Metadata/slice_info.config"), """<config>
        <plate><metadata key="index" value="1"/><metadata key="weight" value="5"/>
          <metadata key="prediction" value="50"/>
          <filament id="1" tray_info_idx="GFA00" type="PLA" color="#00B1B7" used_g="3"/>
          <filament id="2" tray_info_idx="GFA00" type="PLA" color="#123456" used_g="2"/>
        </plate>
        <plate><metadata key="index" value="2"/><metadata key="weight" value="7"/>
          <metadata key="prediction" value="120"/>
          <filament id="1" type="PLA" color="#123456" used_g="7"/>
        </plate></config>""")
    return buf.getvalue()


class ToolpathTest(unittest.TestCase):
    def test_flush_inside_tower_never_charged_twice(self):
        r = stats(TOWER)
        self.assertEqual(r["changes"], 1)
        self.assertAlmostEqual(r["flush"]["grams"], 13 * 2 * math.pi / 1000)
        self.assertEqual(r["flush"]["seconds"], 12)
        self.assertAlmostEqual(r["tower"]["grams"], 20 * math.pi / 1000)
        self.assertAlmostEqual(r["tower"]["seconds"], 2.5)

    def test_virtual_initial_tool_and_zero_volume_nozzle_change(self):
        r = estimate(io.BytesIO(START.replace(b"T0", b";VT1 H-1") + b"""
; FEATURE: Prime tower
G1 X3 Y4 E10
T0 H-1
;VG1 E99 F10
; VFLUSH_START
;VG1 E0 F523
SYNC T0
; VFLUSH_END
; MACHINE_END_GCODE_START
T1
"""))
        self.assertEqual(r["changes"], 1)
        self.assertEqual(r["flush"], dict(grams=0, seconds=0))
        self.assertAlmostEqual(r["tower"]["grams"], 20 * math.pi / 1000)
        self.assertAlmostEqual(r["tower"]["seconds"], .5)

    def test_virtual_command_shadow_does_not_duplicate_explicit_move(self):
        r = stats(b"""T1 H-1
; VFLUSH_START
;VG1 E20 F120
G1 E20 F120
;VG1 E4 F60
; VFLUSH_END
T65279
T65535
""")
        self.assertEqual(r["changes"], 1)
        self.assertAlmostEqual(r["flush"]["grams"], 24 * math.pi * 2 / 1000)
        self.assertEqual(r["flush"]["seconds"], 14)
        self.assertEqual(r["tower"]["grams"], 0)

    def test_absolute_extrusion_reset_relative_motion_and_arc(self):
        r = stats(b"""M82
G92 E100
; TYPE:Wipe tower
G2 X10 Y0 I5 J0 E110 F600
G91
G1 X3 Y4 E111
; FEATURE: Inner wall
G1 X10 Y0 E200
""")
        self.assertAlmostEqual(r["tower"]["seconds"], math.pi / 2 + .5)
        self.assertAlmostEqual(r["tower"]["grams"], 11 * math.pi / 1000)

    def test_untagged_infill_setup_and_wipe_are_unclassified(self):
        r = stats(b"""; WIPE_START
G1 X1 Y2 E-5
; WIPE_END
; FEATURE: Support
G1 X20 Y20 E100
; FLUSH_START
G1 X1 Y3 E140
G1 E5 F60
; FLUSH_END
""")
        self.assertEqual(r["tower"], dict(grams=0, seconds=0))
        self.assertAlmostEqual(r["flush"]["grams"], 5 * math.pi / 1000)

    def test_not_all_unknowns_are_zero(self):
        self.assertIsNone(stats(b"T1\n")["flush"]["grams"])
        self.assertIsNone(estimate(io.BytesIO(b"; CHANGE_LAYER\nG1 X1 Y2 E3"))["tower"]["grams"])
        no_tool = START.replace(b"T0", b"")
        self.assertIsNone(estimate(io.BytesIO(no_tool))["flush"]["grams"])
        no_density = START.replace(b"filament_density:", b"unavailable:")
        self.assertIsNone(estimate(io.BytesIO(no_density + FLUSH))["flush"]["grams"])
        self.assertIsNone(stats(b"; FEATURE: Prime tower\nG1 X1 E1 F0")["tower"]["seconds"])
        for truncated in (b"; FLUSH_START\nG1 E23", b"; FLUSH_END", b"; WIPE_TOWER_START",
                          b"; FLUSH_START\n; FLUSH_END", b";" * 65537):
            with self.assertRaises(ValueError):
                stats(truncated)

    def test_archive_hash_plate_and_palette(self):
        content = archive()
        sha = hashlib.sha256(content).hexdigest()
        a, b = [analyze(content, sha, n) for n in (1, 2)]
        self.assertEqual(a["changes"], 1)
        self.assertEqual(b["changes"], 0)
        self.assertEqual(a["colors"][0], dict(rgb="00B1B7", name="松石绿", grams=3))
        self.assertEqual(b["colors"][0], dict(rgb="123456", name=None, grams=7))
        with self.assertRaises(ValueError):
            analyze(content, "0" * 64, 1)
        with patch("slice_stats._MAX_PATH", 4), self.assertRaises(ValueError):
            analyze(content, sha, 1)

class TaggedParts(unittest.TestCase):
    def test_model_support_and_flush_are_separate(self):
        r=estimate(io.BytesIO(START+b"G1 X1 E12\n; FEATURE: Support interface\nG1 X2 E4\n"+FLUSH))
        self.assertAlmostEqual(r['model'],12*math.pi/1000)
        self.assertAlmostEqual(r['support'],4*math.pi/1000)
        self.assertAlmostEqual(r['flush']['grams'],11*math.pi/1000)
