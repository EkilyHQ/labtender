"""Use test receipts only. The test suite never contacts Apple's notary service."""
import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from deploy.macos import mac_node as mac, notarize as signing
from release_update import asset_name


class Distribution(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / asset_name("0.26.0", mac.TARGET)
        self.source.write_bytes(b"signed bytes")
        self.dest = self.root / "export"
        self.job = str(uuid4())
        self.log = dict(status="Accepted", statusCode=0, jobId=self.job,
                        sha256=signing.sha(self.source), issues=None)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def test_final_checksums_keep_other_platforms_and_are_idempotent(self):
        other = "b"*64 + "  labtender-0.26.0.tar.gz\n"
        sums = self.root / "SHA256SUMS"
        sums.write_text(other + "a"*64 + "  " + self.source.name + "\n")
        for _ in range(2):
            signing.checksums(self.source, self.log["sha256"])
        self.assertEqual(sums.read_text(), other + self.source.with_suffix(".zip.sha256").read_text())
        self.assertIn(self.log["sha256"], sums.read_text())

    def test_receipt_is_bound_to_the_exact_job_and_pre_staple_archive(self):
        accepted = self.log
        signing.receipt(accepted, accepted["sha256"], self.job)
        for diff in (dict(status="Rejected"), dict(statusCode=4000), dict(statusCode=False),
                     dict(jobId=str(uuid4())), dict(sha256="a"*64), dict(issues=[{"severity":"error"}])):
            with self.subTest(diff=diff), self.assertRaises(ValueError):
                signing.receipt(accepted | diff, accepted["sha256"], self.job)

    def test_credential_failure_does_not_echo_apple_id_or_signed_url(self):
        failure = subprocess.CompletedProcess([], 1, "", "401 person@example.invalid https://example.invalid/signed")
        with patch.object(subprocess, "run", return_value=failure) as run:
            with self.assertRaisesRegex(RuntimeError, "401") as caught:
                signing.service("profile", "history")
            self.assertNotIn("example.invalid", str(caught.exception))
            self.assertIn("--keychain-profile", run.call_args.args[0])
            self.assertNotIn("--password", run.call_args.args[0])

    def mock_tools(self):
        self.enterContext(patch.object(mac, "unpack", side_effect=lambda p, d: d / "Labtender.app"))
        self.enterContext(patch.object(mac, "bundle_version", return_value="0.26.0"))
        self.enterContext(patch.object(mac, "verify_release"))
        self.enterContext(patch.object(signing.build, "check_native"))
        self.enterContext(patch.object(signing.build, "pack",
                                      side_effect=lambda app, dest: dest.write_bytes(b"stapled bytes")))
        self.stapler = self.enterContext(patch.object(subprocess, "run"))
        self.check = self.enterContext(patch.object(signing, "verify_stapled"))
        self.api = self.enterContext(patch.object(signing, "service"))

    def test_resume_after_timeout_keeps_upload_and_checks_repacked_bytes(self):
        self.mock_tools()
        self.api.side_effect = [dict(id=self.job), dict(id=self.job, status="In Progress"),
                                dict(id=self.job, status="Accepted"), self.log]
        with self.assertRaises(TimeoutError):
            signing.finalize(self.source, self.dest, None, "test", max_wait=0)
        self.stapler.assert_not_called()
        self.assertFalse(list(self.dest.iterdir()))
        result = signing.finalize(self.source, self.dest, None, "test")
        self.assertEqual([c.args[1] for c in self.api.call_args_list], ["submit", "info", "info", "log"])
        self.assertEqual(self.source.read_bytes(), b"signed bytes")
        self.assertEqual(result.read_bytes(), b"stapled bytes")
        self.assertEqual(result.with_suffix(".zip.sha256").read_text(),
                         f"{signing.sha(result)}  {result.name}\n")
        self.assertEqual(self.check.call_count, 1)
        self.assertEqual(self.check.call_args.args[0].parent.name, "verify")
        with self.assertRaises(ValueError):
            signing.finalize(self.source, self.dest, str(uuid4()), "test")
        self.source.write_bytes(b"substitution")
        with self.assertRaises(ValueError):
            signing.finalize(self.source, self.dest, None, "test")
        self.assertEqual(self.api.call_count, 4)

    def test_rejected_or_mismatched_notarization_cannot_export(self):
        self.mock_tools()
        for state, log in (("Invalid", self.log), ("Accepted", self.log | dict(sha256="f"*64))):
            self.api.side_effect = [dict(id=self.job, status=state), log]
            with self.assertRaises(ValueError):
                signing.finalize(self.source, self.dest, self.job, "test")
        self.stapler.assert_not_called()
        self.assertFalse(list(self.dest.iterdir()))
        self.api.side_effect = [dict(id=self.job, status="Accepted"), self.log]
        self.check.side_effect = subprocess.CalledProcessError(1, "spctl")
        with self.assertRaises(subprocess.CalledProcessError):
            signing.finalize(self.source, self.dest, self.job, "test")
        self.assertFalse(list(self.dest.iterdir()))

    def test_updated_dashboard_must_have_a_functional_updater(self):
        for status, current, supported, expected in (
            (200, "0.26.0", True, True), (200, "0.26.0", False, False),
            (200, "0.25.0", True, False), (403, "0.26.0", True, False),
        ):
            response = Mock(status=status)
            response.read.return_value = json.dumps(dict(current=current, supported=supported)).encode()
            with patch.object(mac.http.client, "HTTPConnection") as conn:
                conn.return_value.getresponse.return_value = response
                self.assertIs(mac.updater_ready("0.26.0"), expected)
                conn.return_value.close.assert_called_once()
