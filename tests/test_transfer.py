"""No printer, camera, network, or wall-clock delays are needed to exercise these deadlines."""

from contextlib import nullcontext
import ftplib
import io
import ssl
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import jobs
from test_reprint import archive, fake_printer


class TransferLimits(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.enterContext(patch.object(jobs, "time", SimpleNamespace(monotonic=lambda: self.now)))
        self.enterContext(patch("jobs.ssl.create_default_context"))
        self.printer = fake_printer()
        self.printer.ca = "mock"
        self.printer.client.chain = [b"dummy"]
        self.printer.code = "mock"
        self.obj = archive()

    def card(self, up, down):
        data = bytearray()
        commands = []

        def transfer(cmd):
            commands.append(cmd)
            if cmd.startswith("STOR /"):
                return nullcontext(SimpleNamespace(sendall=data.extend))
            return nullcontext(SimpleNamespace(recv=io.BytesIO(data).read))

        def complete():
            self.now += up if len(commands) == 1 else down

        session = self.enterContext(patch("jobs.external_session"))
        session.return_value.__enter__.return_value = SimpleNamespace(transfercmd=transfer, voidresp=complete)
        return data, commands

    def test_card_roundtrip_can_pass_60_seconds_before_original_approval_expires(self):
        data, commands = self.card(36, 31)
        name = jobs.upload_copy(self.printer, self.obj, deadline=self.now + 90)
        self.assertEqual(self.now, 1067)
        self.assertEqual(data, self.obj.buf.getvalue())
        self.assertEqual(commands, ["STOR /" + name, "RETR /" + name])

    def test_preview_limit_is_still_60_seconds(self):
        conn = jobs.Connection(self.printer)
        self.now += 60
        with self.assertRaises(jobs.TransferDeadline):
            conn.check()

    def test_no_renewal_at_readback_even_if_final_response_is_late(self):
        _, commands = self.card(35, 31)
        with self.assertRaises(jobs.TransferError) as caught:
            jobs.upload_copy(self.printer, self.obj, deadline=self.now + 66)
        self.assertEqual(len(commands), 2)
        self.assertEqual((caught.exception.stage, caught.exception.reason), ("readback", "expired"))

    def test_expired_confirmation_prevents_write(self):
        _, commands = self.card(1, 1)
        with self.assertRaises(jobs.TransferError) as caught:
            jobs.upload_copy(self.printer, self.obj, deadline=self.now)
        self.assertFalse(commands)
        self.assertEqual((caught.exception.stage, caught.exception.reason), ("upload", "expired"))

    def test_readback_failures_are_sanitized(self):
        self.card(1, 1)
        for exc, reason in [(TimeoutError, "timeout"), (ssl.SSLError, "tls"),
                            (ftplib.error_perm, "refused"), (OSError, "failed")]:
            with (self.subTest(reason=reason), patch("jobs.external", side_effect=exc("PRIVATE")),
                  self.assertRaises(jobs.TransferError) as caught):
                jobs.upload_copy(self.printer, self.obj, deadline=self.now + 90)
            self.assertEqual((caught.exception.stage, caught.exception.reason), ("readback", reason))
            self.assertNotIn("PRIVATE", str(caught.exception))

    def test_internal_storage_has_same_deadline_and_verifies_each_byte(self):
        def upload(name, data):
            self.now += 37

        def download(name):
            self.now += 31
            return io.BytesIO(self.obj.buf.getvalue())

        client = Mock()
        client.upload.side_effect = upload
        client.download.side_effect = download
        with (patch.object(jobs.Connection, "open", return_value=nullcontext(None)),
              patch("jobs.Internal", return_value=client)):
            name = jobs.upload_internal(self.printer, self.obj, deadline=self.now + 90)
            client.download.assert_called_once_with(name)
            with self.assertRaises(jobs.TransferError) as caught:
                jobs.upload_internal(self.printer, self.obj, deadline=self.now + 67)
            self.assertEqual((caught.exception.stage, caught.exception.reason), ("readback", "expired"))
            client.download.side_effect = None
            client.download.return_value = io.BytesIO(self.obj.buf.getvalue()[:-1] + b"!")
            with self.assertRaises(jobs.TransferError) as caught:
                jobs.upload_internal(self.printer, self.obj, deadline=self.now + 90)
            self.assertEqual((caught.exception.stage, caught.exception.reason), ("verify", "mismatch"))
