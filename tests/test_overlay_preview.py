import io
import unittest
import zlib
from PIL import Image
import camera
import mesh


class OverlayTests(unittest.IsolatedAsyncioTestCase):
    def test_compact(self):
        payload = b'{"devices":[]}'
        self.assertEqual(mesh.expand_overview(zlib.compress(payload)), payload)
        for bad in [b'bad', zlib.compress(payload)[:-1], zlib.compress(payload)+b'x',
                    zlib.compress(bytes(2*1024**2 + mesh.studio.MAX_BYTES + 1))]:
            with self.assertRaises(ValueError):
                mesh.expand_overview(bad)

    async def test_rate_and_size(self):
        buf = io.BytesIO()
        Image.new('RGB', (1536,1080)).save(buf, 'JPEG')
        async def source():
            for i in range(10):
                yield b'--frame\r\n\r\n'+buf.getvalue()+b'\r\n'
        chunk, = [c async for c in camera.limited_preview(source())]
        head, data = chunk.split(b'\r\n\r\n')
        self.assertIn(str(len(data)-2).encode(), head)
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            self.assertLessEqual(im.width,480)
            self.assertLessEqual(im.height,320)

    async def test_split_and_combined_frames(self):
        raw = b'{"devices":[]}'
        chunk = zlib.compress(raw)
        frame = len(chunk).to_bytes(4, 'big') + chunk
        class Feed:
            async def aiter_bytes(self):
                yield frame[:2]
                yield frame[2:5]
                yield frame[5:]+frame
        self.assertEqual([v async for v in mesh.status_frames(Feed())], [raw,raw])
        frame = frame[:-1]
        with self.assertRaises(ValueError):
            _ = [v async for v in mesh.status_frames(Feed())]

    async def test_delta_gap_reset_and_removal(self):
        import json
        a = dict(devices=[dict(id="a", name="printer", old=1,progress=2)], host={}, timestamp=1)
        b = dict(devices=[dict(id="a", name="printer", progress=3)], timestamp=2)
        c = dict(devices=[dict(id="b")],timestamp=3)
        packets = [dict(seq=0,full=a), mesh.status_delta(a,b,1), mesh.status_delta(b,c,2)]
        self.assertNotIn("name", str(packets[1]))
        class Feed:
            async def aiter_bytes(self):
                for p in packets:
                    body = zlib.compress(mesh.encode_status(p))
                    yield len(body).to_bytes(4,"big")+body[:3]
                    yield body[3:]
        async def read():
            return [json.loads(v) async for v in mesh.status_frames(Feed(),True)]
        self.assertEqual(await read(), [a,b,c])
        packets.pop(1)
        with self.assertRaises(ValueError):
            await read()
        packets[:] = [dict(seq=0,full=c)]
        self.assertEqual(await read(),[c])
