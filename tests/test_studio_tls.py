"""Real Paho connection, isolated test CA, loopback broker, no physical printer."""
import asyncio
import ssl
import tempfile
import unittest
from pathlib import Path

from printers import Printer
from studio_broker import Broker, fixtures
from studio_devices import fresh
from test_studio_devices import hardware


class TestTLS(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.keys = fixtures(2)
        self.ca = self.folder / "printer.cer"
        self.ca.write_text(self.keys["ca"])
        self.serial, self.second = self.keys["serials"]
        self.identity = self.keys["serials"][self.serial]
        self.row = hardware(serial=self.serial, code=self.identity["code"], ip="192.0.2.12")
        self.row.update(certificate_sha256=self.identity["pin"])
        self.broker = Broker(self.serial, self.identity)
        await self.broker.start(self.folder)
        self.addAsyncCleanup(self.broker.stop)

    async def connect(self, row):
        device = Printer(row, self.ca)
        self.addAsyncCleanup(asyncio.to_thread, device.stop)
        await asyncio.to_thread(device.client.connect, "127.0.0.1", self.broker.port, 20)
        device.client.loop_start()
        for _ in range(80):
            if device.connected and fresh(device, row):
                break
            await asyncio.sleep(.01)
        return device

    async def test_pinned_identity_fresh_telemetry(self):
        device = await self.connect(self.row)
        self.assertEqual(self.broker.accepted, 1)
        self.assertTrue(fresh(device, self.row))
        self.assertEqual(device.snapshot()["online"], True)
        self.assertFalse(self.broker.commands)
        device.state_updated -= 90
        self.assertFalse(fresh(device, self.row))

    async def test_reject_before_connect_packet(self):
        for bad in (dict(serial=self.second), dict(certificate_sha256="a"*64)):
            with self.assertRaises(ssl.SSLError):
                await self.connect(dict(self.row, **bad))
        self.assertEqual(self.broker.attempts, 0)
        self.assertFalse(self.broker.commands)

    async def test_auth_refused(self):
        device = await self.connect(dict(self.row, code="wrongkey"))
        self.assertFalse(fresh(device, self.row))
        self.assertEqual(self.broker.attempts, 1)
        self.assertFalse(self.broker.accepted)
