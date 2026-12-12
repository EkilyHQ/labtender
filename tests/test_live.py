import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from camera import Camera, jpeg_frames
from stream import video_frames
import io


class LiveTests(unittest.IsolatedAsyncioTestCase):
    def test_split_jpeg(self):
        frame = b"\xff\xd8\xffhello\xff\xd9"
        sock = Mock()
        sock.recv.side_effect = [b"header" + frame[:2], frame[2:] + frame, b""]
        source = jpeg_frames(sock)
        self.assertEqual(next(source), (frame, True))
        self.assertEqual(next(source), (frame, True))
        with self.assertRaises(OSError):
            next(source)

    def test_h264_delta_and_fragmentation(self):
        def response(data=b""):
            return (
                b"RTSP/1.0 200 OK\r\nContent-Length: "
                + str(len(data)).encode()
                + b"\r\n\r\n"
                + data
            )

        def packet(nal, marker=True):
            body = bytes([128, 224 if marker else 96]) + bytes(10) + nal
            return b"$\x00" + len(body).to_bytes(2, "big") + body

        sock = Mock()
        sock.makefile.return_value = io.BytesIO(
            response(b"m=video H264\r\na=control:track0\r\n")
            + response() * 2
            + packet(b"\x41drop")
            + packet(b"\x7c\x85ab", False)
            + packet(b"\x7c\x45cd")
            + packet(b"\x41delta")
        )
        source = video_frames(sock, SimpleNamespace(host="example.invalid"))
        prefix = b"\x00\x00\x00\x01"
        self.assertEqual(next(source), (prefix + b"\x65abcd", True))
        self.assertEqual(next(source), (prefix + b"\x41delta", False))
        source.close()

    async def test_shared_and_stopped(self):
        camera = Camera(SimpleNamespace(model="A1"))
        one, two = [camera.live(lambda: True) for _ in range(2)]

        def frames():
            import time

            while True:
                time.sleep(0.02)
                yield b"test", True

        with patch("camera.frames", return_value=frames()) as open_stream:
            a, b = await asyncio.gather(anext(one), anext(two))
            open_stream.assert_called_once()
            self.assertEqual(a, b)
            self.assertIn(b"Content-Length: 4", a)
            await one.aclose()
            self.assertIsNotNone(camera.worker)
            await two.aclose()
            self.assertIsNone(camera.worker)
            self.assertFalse(camera.viewers)
            self.assertIsNone(camera.frame)
