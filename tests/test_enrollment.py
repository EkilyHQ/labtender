"""The only compatibility exception is a legacy CA missing keyUsage."""

import hashlib
import ssl
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from printers import Printer


class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.device = SimpleNamespace(
            ca="printer.cer", host="192.0.2.12",
            client=SimpleNamespace(serial="EXAMPLE000012", pin=None),
        )
        self.connect = self.enterContext(patch("socket.create_connection"))
        self.context = self.enterContext(patch("ssl.create_default_context")).return_value
        self.context.verify_flags = ssl.VERIFY_X509_TRUSTED_FIRST
        self.tls = MagicMock()
        self.context.wrap_socket.return_value = self.tls
        self.tls.__enter__.return_value.getpeercert.return_value = b"leaf"

    def test_strict_success_and_existing_pin_need_no_review(self):
        self.assertIsNone(Printer.enrollment_pin(self.device))
        self.device.client.pin = "a" * 64
        self.assertIsNone(Printer.enrollment_pin(self.device))
        self.connect.assert_called_once()

    def test_legacy_still_verifies_identity(self):
        error = ssl.SSLCertVerificationError()
        error.verify_code = 92
        self.context.wrap_socket.side_effect = [error, self.tls]
        self.assertEqual(Printer.enrollment_pin(self.device), hashlib.sha256(b"leaf").hexdigest())
        self.assertEqual(self.context.verify_flags, ssl.VERIFY_X509_TRUSTED_FIRST)
        for call in self.context.wrap_socket.call_args_list:
            self.assertEqual(call.kwargs["server_hostname"], self.device.client.serial)

    def test_other_errors_never_propose_a_pin(self):
        for codes in ((62,), (20,), (92, 62), (92, 20)):
            with self.subTest(codes=codes):
                errors = []
                for code in codes:
                    error = ssl.SSLCertVerificationError()
                    error.verify_code = code
                    errors.append(error)
                self.context.wrap_socket.side_effect = errors
                with self.assertRaises(ssl.SSLCertVerificationError) as caught:
                    Printer.enrollment_pin(self.device)
                self.assertEqual(caught.exception.verify_code, codes[-1])
