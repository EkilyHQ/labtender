"""Synthetic 3MFs, no user archive or printer required."""
import asyncio
import hashlib
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import zipfile

import bambu_slicer as bambu
import model_mesh
from shared_files import Library
from test_new_jobs import sliced

PART = """<model><resources><object id="4">
<mesh><vertices><vertex x="0" y="0" z="0"/><vertex x="0" y="1" z="1"/>
<vertex x="1" y="0" z="1"/></vertices><triangles>
<triangle v1="0" v2="1" v3="2"/></triangles></mesh>
</object></resources></model>"""
ROOT = """<model xmlns:p="urn:production"><resources>
<object id="2"><components><component objectid="4" p:path="/3D/Objects/part.model"/></components></object>
<object id="5"><mesh><vertices/><triangles/></mesh></object>
</resources><build><item objectid="2"/><item objectid="5"/></build></model>"""
PLATES = """<config><plate><metadata key="plater_id" value="1"/>
<model_instance><metadata key="object_id" value="5"/></model_instance></plate>
<plate><metadata key="plater_id" value="2"/>
<model_instance><metadata key="object_id" value="2"/></model_instance></plate></config>"""


def document(part=PART, root=ROOT, plates=PLATES, **other):
    return sliced(extra={model_mesh.MAIN: root, "3D/Objects/part.model": part,
                         model_mesh.MODEL: plates, **other})


class Model(unittest.TestCase):
    def test_per_plate_real_geometry(self):
        self.assertEqual(model_mesh.summary(document(), [1, 2, 9]), {"1": False, "2": True, "9": None})
        for raw in (document(part=None), document(part=PART.replace('v3="2"', 'v3="1"')),
                    document(root=ROOT.replace('item objectid="2"', 'item printable="0" objectid="2"')),
                    document(plates=PLATES.replace('value="2"/></model', 'value="3"/></model')),
                    sliced(extra={"Metadata/plate_1.png": b"mesh"})):
            self.assertEqual(model_mesh.summary(raw, [1, 2]), {"1": False, "2": False})
        # Do not guess a plate assignment just because a 3D part exists somewhere.
        self.assertEqual(model_mesh.summary(document(plates=None), [1, 2]), {"1": None, "2": None})
        raw = document(root=PART.replace("</model>", '<build><item objectid="4"/></build></model>'),
                       plates=None, **{"Metadata/plate_1.gcode": None})
        self.assertTrue(model_mesh.summary(raw, [2])["2"])

    def test_malformed_ambiguity_never_promises_a_mesh(self):
        for raw in (b"invalid", document(root="<!DOCTYPE model>" + ROOT),
                    document(root=ROOT.replace('/3D/Objects/part.model', 'http://example.invalid/')),
                    document(root=ROOT.replace('/3D/Objects/part.model','/3D/../x.model')),
                    document(root=ROOT.replace('objectid="4" p:path="/3D/Objects/part.model"', 'objectid="2"')),
                    document(part=PART.replace('v3="2"', 'v3="3"')),
                    document(part=PART.replace('y="1"', 'y="nan"')),
                    document(part=PART.replace('z="0"', '')),
                    document(**{"3d/3dmodel.model": PART})):
            self.assertEqual(model_mesh.summary(raw, [2]), {"2": None})

    def test_pause_and_layer_events_block_rebuild_before_cli(self):
        for entries in ({"Metadata/custom_gcode_per_layer.xml": "<config/>"},
                        {"Metadata/plate_2.gcode": b";header\nM400 U1 ; pause\n"},
                        {"Metadata/plate_2.gcode": b";" * (256 * 1024 - 4) + b"\nm400 u1\n"},
                        {"Metadata/slice_info.config": '<config><plate><metadata key="index" value="2"/>'
                         '<pause_list><pause layer="10"/></pause_list></plate></config>'}):
            with self.assertRaisesRegex(bambu.Invalid, "暂停"):
                bambu.rebuild_project(document(**entries), None, {"plate": "2"}, None)
        with self.assertRaisesRegex(bambu.Invalid, "网格"):
            bambu.rebuild_project(document(), None, {"plate": "1"}, None)

    def test_sliced_maps_and_incomplete_dual_nozzle_inputs(self):
        xml = """<config><plate><metadata key="index" value="2"/>
        <metadata key="filament_maps" value="1 1 1 1 2"/>
        <filament id="5" used_for_object="true"/></plate></config>"""
        with zipfile.ZipFile(io.BytesIO(document(**{"Metadata/slice_info.config": xml}))) as z:
            self.assertEqual(bambu.archived_materials(z, 2), ({4}, ["1", "1", "1", "1", "2"]))
        machine = dict(nozzle_diameter=["0.6", "0.6"], name="X2D")
        basic = dict(filament_id="GFA00", name="PLA Basic")
        options = dict(model="X2D", diameter="0.6", material="basic", bed="textured")
        source = dict(filament_colour=["#000011", "#112233"], nozzle_diameter=["0.4", "0.4"])
        with patch("bambu_slicer.stock", return_value=(machine, {"name": "Standard"}, basic)):
            with self.assertRaisesRegex(bambu.Invalid, "双喷嘴"):
                bambu.rebuild_settings(None, options, source, ["1"])
            resolved = bambu.rebuild_settings(None, options, source, ["1", "2"])
            self.assertEqual(resolved["filament_map"], ["1", "2"])

    def test_rebuilt_must_keep_objects_colors_profiles(self):
        obj = SimpleNamespace(buf=io.BytesIO(document()))
        expected = {"_instances": 1, "_materials": {0}, "filament_ids": ["GFA00"],
                    "filament_colour": ["#000011"], "filament_map": ["1"], "physical_extruder_map": ["1", "0"]}
        plan = {"filaments": [{"index": 0, "profile": "GFA00", "color": "000011", "tool": 1}]}
        bambu.verify_rebuild(obj, plan, 2, expected)
        for changed in ({"_materials": {0, 1}}, {"_instances": 2}, {"filament_ids": ["x"]},
                        {"filament_colour": ["#FFFFFF"]}, {"filament_map": ["2"]},
                        {"physical_extruder_map": ["0", "1"]}):
            with self.assertRaises(bambu.Invalid):
                bambu.verify_rebuild(obj, plan, 2, expected | changed)


class Detection(unittest.IsolatedAsyncioTestCase):
    async def test_browser_reuse_one_parse_and_restart(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        raw = document()
        key = hashlib.sha256(raw).hexdigest()
        lib = Library(base, None, None, None)
        gate = asyncio.Event()

        async def delayed(sha):
            await gate.wait()
            return raw

        def item():
            return dict(sha256=key, uses=[dict(device="test", kind="staged", plates=[1, 2])])

        lib.local_model = AsyncMock(side_effect=delayed)
        first, second = item(), item()
        with patch("shared_files.model_mesh.summary", wraps=model_mesh.summary) as read:
            await lib.annotate([first])
            self.assertTrue(first["meshPending"])
            await lib.annotate([second])
            gate.set()
            await lib.scanner
            lib.local_model.assert_awaited_once_with(key)
            fresh = Library(base, None, None, None)
            await fresh.annotate([first, second])
            for row in (first, second):
                self.assertNotIn("meshPending", row)
                self.assertEqual(row["mesh"], {"1": False, "2": True})
            read.assert_called_once()

    async def test_no_download_on_listing_and_no_busy_loop_on_missing(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        lib = Library(base, None, None, None)
        lib.local_model = AsyncMock(return_value=None)
        row = dict(sha256="0" * 64, uses=[dict(device="@node:test", kind="archive", plate=1)])
        await lib.annotate([row])
        lib.local_model.assert_not_awaited()
        self.assertEqual(row["mesh"], {})
        row["cachedOriginal"] = True
        await lib.annotate([row])
        await lib.annotate([row])
        lib.local_model.assert_awaited_once()
        self.assertNotIn("meshPending", row)
        self.assertEqual(row["mesh"], {})
