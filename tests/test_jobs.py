import json
import asyncio
import gzip
import io
import struct
import unittest
import zipfile
from threading import Lock
from types import SimpleNamespace
from unittest.mock import patch, Mock
from jobs import Archive, CurrentJob, Internal, filename
from branding import encode_logo
import base64


def sample():
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        png = encode_logo(base64.b64encode(bytes(128 * 128 * 4)).decode())
        z.writestr("Metadata/plate_1.png", base64.b64decode(png.split(",")[1]))
        z.writestr(
            "Metadata/plate_1.gcode",
            b"; SECRET\nM104 S200\nM83\n; CHANGE_LAYER\n; Z_HEIGHT: 0.2\nG1 X2 Y8 E1 ; SECRET\n",
        )
        z.writestr(
            "Metadata/slice_info.config",
            '<config><plate><metadata key="weight" value="7.5"/><filament type="PLA" color="#09A3FF" used_g="7.5"/></plate></config>',
        )
    return b


class FileTests(unittest.TestCase):
    def test_preview_bed_uses_only_rectangular_project_coordinates(self):
        for area, expected in [
            (["-5x0", "250.5x0", "250.5x210", "-5x210"], [-5, 0, 250.5, 210]),
            (["0x0", "10x0", "20x30", "0x30"], None),
            (["0x0", "NaNx0", "10x30", "0x30"], None),
            (None, None),
        ]:
            buf = sample()
            with zipfile.ZipFile(buf, "a") as z:
                z.writestr("Metadata/project_settings.config", json.dumps({"printable_area": area}))
            obj = Archive(buf, "job.3mf", 1)
            self.assertEqual(obj.info.get("bedBounds"), expected)
            self.assertTrue(obj.info["paths"])

    def test_preview_filament_markers_strip_parameters_and_ignore_service_tools(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("Metadata/plate_1.gcode",
                       b"  T1 H-1 ; private\n; CHANGE_LAYER\nT255\nT1000\nT65535\nM621 S0A\nT7x\n")
        obj = Archive(buf, "job.3mf", 1)
        self.assertEqual(gzip.decompress(obj.paths()), b"F1\nL\nF0\n")

    def test_pause_layers_are_plate_specific(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for plate in (1, 2):
                z.writestr(f"Metadata/plate_{plate}.gcode", b"; CHANGE_LAYER")
            z.writestr("Metadata/slice_info.config", """
                <config><plate><metadata key="index" value="1"/></plate>
                <plate><metadata key="index" value="2"/><pause_list>
                <pause layer="28"/><pause layer="10"/><pause layer="10"/>
                <pause/><pause layer="0"/><pause layer="x"/>
                </pause_list></plate></config>""")
        self.assertEqual(Archive(buf, "job.3mf", 1).info["pauseLayers"], [])
        self.assertEqual(Archive(buf, "job.3mf", 2).info["pauseLayers"], [10, 28])

    def test_name_validation(self):
        for name in ("../x", "x\r\ncmd", "a\\b", "job#file", "", None):
            with self.assertRaises(ValueError):
                filename(name)
        self.assertEqual(filename("测试 1"), "测试 1.gcode.3mf")

    def test_archive(self):
        obj = Archive(sample(), "test.3mf", None)
        self.assertFalse(obj.info["top"])
        self.assertEqual(obj.info["grams"], 7.5)
        self.assertEqual(obj.info["filaments"][0]["color"], "#09A3FF")
        self.assertEqual(gzip.decompress(obj.paths()), b"M83\nL\nZ0.2\nG1 X2 Y8 E1\n")
        with self.assertRaises(ValueError):
            Archive(sample(), "test-deadbeef.gcode.3mf", 1)
        with self.assertRaises(ValueError):
            Archive(sample(), "test.3mf", 2)
        b = sample()
        with zipfile.ZipFile(b, "a") as z:
            z.writestr("Metadata/plate_2.gcode", "")
        with self.assertRaises(ValueError):
            Archive(b, "test.3mf", None)

    def test_x2d_frames(self):
        sock = Mock()
        frame = struct.pack("<4I", 2, 0xAA02013F, 1, 0)
        sock.recv.side_effect = [frame[:8], frame[8:], b"{}"]
        client = Internal(Mock(), sock)
        self.assertEqual(client.receive(), b"{}")
        client.request = Mock(
            side_effect=[
                [
                    (
                        {
                            "file_lists": [
                                {
                                    "name": "job.3mf",
                                    "path": "/userdata/model/history/job.3mf",
                                    "size": 4,
                                }
                            ]
                        },
                        b"",
                    )
                ],
                [({"offset": 0}, b"ab"), ({"offset": 3}, b"cd")],
            ]
        )
        with self.assertRaises(ValueError):
            client.download("job.3mf")


class JobTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.job = CurrentJob()
        self.row = dict(online=True, state="RUNNING", task="one")
        self.p = SimpleNamespace(
            data={"subtask_name": "one"},
            model="X2D",
            job_generation=1,
            lock=Lock(),
            snapshot=lambda: self.row,
        )
        self.job.observe(self.p, self.row)
        self.key = self.job.token

    async def test_shared(self):
        obj = Archive(sample(), "job.3mf", None)
        with patch("jobs.fetch", return_value=obj) as fetch:
            await asyncio.gather(
                *(self.job.load(self.p, self.key, True) for i in range(5))
            )
            fetch.assert_called_once()
            self.assertTrue(self.job.path_data)
            self.row["online"] = False
            self.job.observe(self.p, self.row)
            self.assertIsNone(self.job.archive)
            self.assertIsNone(self.job.path_data)
            with self.assertRaises(LookupError):
                await self.job.load(self.p, self.key)

    async def test_stale_worker(self):
        started = asyncio.Event()
        resume = asyncio.Event()

        async def delayed(*args):
            started.set()
            await resume.wait()
            return object()

        with patch("jobs.asyncio.to_thread", delayed):
            work = asyncio.create_task(self.job.load(self.p, self.key))
            await started.wait()
            self.p.job_generation += 1
            self.job.observe(self.p, self.row)
            resume.set()
            with self.assertRaises(LookupError):
                await work
            self.assertNotEqual(self.job.token, self.key)
            self.assertIsNone(self.job.archive)

    async def test_failure_backoff(self):
        with patch("jobs.fetch", side_effect=TimeoutError) as fetch:
            for _ in range(2):
                with self.assertRaises(ValueError):
                    await self.job.load(self.p, self.key)
            fetch.assert_called_once()

class NextPauseTests(unittest.TestCase):
    def test_remaining_time(self):
        from jobs import next_pause
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("Metadata/plate_1.gcode", b"; CHANGE_LAYER")
            z.writestr("Metadata/slice_info.config", '<config><plate><pause_list><pause layer="28" time="3"/><pause layer="8" time="x"/></pause_list></plate></config>')
        info=Archive(buf, "test.3mf", 1).info
        self.assertEqual(next_pause(info,dict(layer=8,minutes=20)),dict(layer=28,minutes=17))
        self.assertIsNone(next_pause(info,dict(layer=2,minutes=20))["minutes"])
        self.assertIsNone(next_pause(info,dict(layer=28,minutes=3)))
