"""Index immutable print settings for display without touching the dispatch contract."""
import hashlib
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import jobs
import new_jobs
import reprint
from print_history import History
from slice_info import read_slices
from test_new_jobs import sliced
from test_reprint import fake_printer


def support_plate():
    xml = """<config><plate><metadata key="index" value="2"/>
      <metadata key="prediction" value="7705"/><metadata key="weight" value="44.72"/>
      <metadata key="nozzle_diameters" value="0.4,0.4"/>
      <metadata key="filament_maps" value="1 2 1"/>
      <filament id="1" type="PLA" tray_info_idx="GFA00" color="#0086D6"
         used_for_object="true" used_for_support="false" used_g="36.14" used_m="11.92"/>
      <filament id="2" type="PLA" tray_info_idx="GFA00" color="#FF9016"
         used_for_object="true" used_for_support="false" used_g="1.46" used_m="0.48"/>
      <filament id="3" type="PLA-S" tray_info_idx="GFS05" color="#FFFFFF"
         used_for_object="false" used_for_support="true" used_g="7.11" used_m="2.49"/>
      </plate></config>"""
    return sliced(True, override=dict(
        filament_type=["PLA"] * 3, nozzle_type=["hardened_steel"] * 6,
        filament_ids=["GFA00", "GFA00", "GFS05"], physical_extruder_map=["1", "0"],
        filament_colour=["#0086D6", "#FF9016", "#FFFFFF"],
        filament_diameter=["1.75"] * 3, nozzle_temperature=["180"] * 18,
        layer_height="0.12", access_code="PRIVATE_CODE", printer_sn="PRIVATE_SERIAL",
    ), extra={"Metadata/slice_info.config": xml}, header="""; total layer number: 18
; max_z_height: 3.60
; CONFIG_BLOCK_START
; physical_extruder_map = 1,0
; nozzle_type = hardened_steel,hardened_steel
; nozzle_temperature = 220,220,210
; nozzle_temperature_initial_layer = 225,225,215
; textured_plate_temp = 55,55,60
; layer_height = 0.2
; initial_layer_print_height = 0.25
; sparse_infill_density = 15%
; enable_support = 1
; wall_loops = 3
; random_key = PRIVATE_HEADER
; CONFIG_BLOCK_END
; layer_height = 1.5""")


class SliceInfoTest(unittest.TestCase):
    def test_support_uses_plate_and_material_profile_without_allowing_dispatch(self):
        data = support_plate()
        info = read_slices(data, [2])[2]
        self.assertEqual(info["model"], "Bambu Lab X2D")
        self.assertEqual(info["bed"], "纹理 PEI 打印板")
        self.assertEqual(info["nozzles"], [
            dict(number=i, diameter=0.4, material="硬化钢") for i in (1, 2)])
        self.assertEqual([info[k] for k in ("layerHeight", "firstLayerHeight", "layers", "height",
                                           "density", "support", "walls", "seconds", "grams")],
                         [0.2, 0.25, 18, 3.6, 15, True, 3, 7705, 44.72])
        rows = info["filaments"]
        self.assertEqual([f["nozzle"] for f in rows], [2, 1, 2])
        self.assertEqual((rows[1]["colorName"], rows[1]["colorNumber"]), ("南瓜橙", "10301"))
        third = rows[2]
        self.assertEqual([third[k] for k in ("materialName", "profile", "type", "projectType",
                                            "color", "support", "object", "grams", "meters",
                                            "nozzleTemperature", "firstNozzleTemperature", "bedTemperature")],
                         ["Support for PLA/PETG", "GFS05", "PLA-S", "PLA", "FFFFFF",
                          True, False, 7.11, 2.49, 210, 215, 60])
        self.assertNotIn("colorName", third)
        self.assertNotIn("PRIVATE", json.dumps(info))
        with self.assertRaises(ValueError):
            reprint.slice_plan(jobs.Archive(io.BytesIO(data), "test.3mf", 2))

    def test_plate_index_and_sparse_filament_ids(self):
        data = sliced(True, override=dict(nozzle_diameter=["0.2", "0.4"]),
                      header="""; nozzle_type = stainless_steel,hardened_steel
; nozzle_temperature = 215,248,220
; enable_prime_tower = 0
; sparse_infill_density = 0%""")
        views = read_slices(data, [1, 2])
        self.assertNotIn("filaments", views[1])
        self.assertNotIn("seconds", views[1])
        spec = views[2]
        self.assertEqual([n["material"] for n in spec["nozzles"]], ["硬化钢", "不锈钢"])
        self.assertEqual([n["diameter"] for n in views[1]["nozzles"]], [0.4, 0.2])
        self.assertEqual([n["diameter"] for n in spec["nozzles"]], [0.4, 0.4])
        self.assertEqual([f["nozzleTemperature"] for f in spec["filaments"]], [215, 220])
        self.assertEqual([f["nozzle"] for f in spec["filaments"]], [2, 1])
        self.assertEqual(spec["density"], 0)
        self.assertIs(spec["primeTower"], False)

    def test_avoid_inventing_unknown_mappings_and_invalid_settings(self):
        data = sliced(True, override=dict(physical_extruder_map=["1", "1"],
                      nozzle_type=["brass", "hardened_steel", "stainless_steel"],
                      nozzle_temperature=["220"] * 18, layer_height="NaN"))
        info = read_slices(data, [2])[2]
        self.assertNotIn("layerHeight", info)
        self.assertTrue(all("material" not in n and "number" not in n for n in info["nozzles"]))
        self.assertTrue(all("nozzle" not in f and "nozzleTemperature" not in f
                            for f in info["filaments"]))
        json.dumps(info, allow_nan=False)

    def test_damaged_or_partial_sources_are_isolated(self):
        self.assertEqual(read_slices(b"not a zip", [1]), {})
        for xml in ["<bad", "<!DOCTYPE foo><config/>", "x"*524289]:
            data = sliced(override={"nozzle_type":["stainless_steel"]},
                          extra={"Metadata/slice_info.config":xml})
            info = read_slices(data, [2])[2]
            self.assertNotIn("filaments", info)
            self.assertEqual(info["nozzles"][0]["material"], "不锈钢")
        info = read_slices(sliced(extra={"Metadata/project_settings.config":"{"}), [2])[2]
        self.assertEqual(info["seconds"], 1609)
        self.assertEqual(info["filaments"][0]["colorName"], "玉石白")

    def test_cache_by_content_and_plate_survives_reorder_never_retains_staged_data(self):
        folder = self.enterContext(TemporaryDirectory())
        h = History(Path(folder)/"test.db")
        self.addCleanup(lambda: h.db and h.db.close())
        data = support_plate()
        obj = jobs.Archive(io.BytesIO(data), "stored.3mf", 2)
        for i in range(2):
            h.edit_queue("p", i, add=dict(task="same", plate=2, record=None), upload=obj)
        with patch("print_history.read_slices", wraps=read_slices) as decode:
            first = h.files({})[0]
            h.edit_queue("p", 2, entry=2, position=0)
            self.assertEqual(h.files({})[0]["slices"], first["slices"])
            self.assertEqual(decode.call_count, 1)
        self.assertEqual(first["slices"][2]["filaments"][2]["profile"], "GFS05")
        h.edit_queue("p", 3, entry=2)
        h.edit_queue("p", 4, entry=1)
        self.assertEqual(h.files({}), [])
        self.assertFalse(h.slice_specs)
        doc, _ = new_jobs.inspect_file(fake_printer("X2D"), data, "uploaded.3mf")
        self.assertEqual(doc.slices[2], first["slices"][2])
        store = new_jobs.Uploads()
        store.items["key"] = doc, float("inf")
        temporary = h.files({}, store.staged_files())[0]
        self.assertEqual(temporary["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(temporary["slices"], first["slices"])
        self.assertFalse(h.slice_specs)
        self.assertEqual(h.files({}), [])
