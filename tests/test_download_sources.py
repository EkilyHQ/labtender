import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deploy import host
import release_update as release


class Sources(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(host, 'DATA', self.root))
        self.enterContext(patch.dict(os.environ, PIP_EXTRA_INDEX_URL='untrusted'))
        self.enterContext(patch.object(host, "HOME", self.root))
        self.enterContext(patch.object(host, "compatible_wheels", side_effect=lambda _, names, env: names))
        (self.root / "deploy").mkdir()
        self.lock = self.root / "deploy/linux.lock"
        self.pin = "demo==1 --hash=sha256:" + hashlib.sha256(b"ok").hexdigest()
        self.lock.write_text(self.pin)
        self.wheel = "demo-1-py3-none-any.whl"
        self.run_pip = self.enterContext(patch.object(subprocess, 'run', side_effect=self.fake_pip))

    def fake_pip(self, cmd, **kwargs):
        if "download" in cmd:
            self.downloaded = cmd[cmd.index("-r")+1].read_text()
            (Path(cmd[cmd.index("--dest")+1]) / self.wheel).write_bytes(b"ok")

    def install(self, mode, offline=None):
        (self.root / 'software-update.json').write_text(json.dumps(dict(source=mode)))
        host.install_dependencies('python', self.root, offline)
        calls = self.run_pip.call_args_list
        for call in calls:
            self.assertIn('--require-hashes', call.args[0])
            self.assertEqual(call.kwargs['env']['PIP_CONFIG_FILE'], os.devnull)
            self.assertNotIn('PIP_EXTRA_INDEX_URL', call.kwargs['env'])
        self.assertEqual(os.environ['PIP_EXTRA_INDEX_URL'], 'untrusted')
        self.assertIn('--no-index', calls[-1].args[0])
        return [c.args[0] for c in calls]

    def test_auto_retries_in_fresh_directory(self):
        def fail_mirror(cmd, **kwargs):
            if "https://pypi.tuna.tsinghua.edu.cn/simple" in cmd:
                raise subprocess.CalledProcessError(1, "pip")
            self.fake_pip(cmd, **kwargs)
        self.run_pip.side_effect = fail_mirror
        a,b,c = self.install('auto')
        self.assertIn('https://pypi.tuna.tsinghua.edu.cn/simple', a)
        self.assertIn('https://pypi.org/simple', b)
        self.assertNotEqual(a[a.index('--dest')+1], b[b.index('--dest')+1])
        self.assertIn("--no-index", c)

    def test_direct_and_mirror_preferences(self):
        for mode in ['github','ghfast','ghproxy','unknown']:
            (self.root / ".cache/labtender/wheels" / self.wheel).unlink(missing_ok=True)
            self.run_pip.reset_mock()
            a,b = self.install(mode)
            self.assertIn('https://pypi.tuna.tsinghua.edu.cn/simple' if mode in ('ghfast','ghproxy')
                          else 'https://pypi.org/simple', a)

    def test_migrate_old_cache_and_fetch_only_missing(self):
        old = self.root / ".cache/labtender/deploy-v0311.old/verified"
        old.mkdir(parents=True)
        (old / "other-1-py3-none-any.whl").write_bytes(b"ok")
        (old / self.wheel).write_bytes(b"corrupt")
        self.lock.write_text(self.pin + "\n" + self.pin.replace("demo", "other"))
        self.assertEqual(len(self.install("auto")), 2)
        self.assertEqual(self.downloaded.strip(), self.pin)
        self.run_pip.reset_mock()
        self.assertEqual(len(self.install("auto")), 1)
        self.assertEqual((old.parents[1] / "wheels" / self.wheel).read_bytes(), b"ok")

    def test_bad_offline_cache_never_downloads(self):
        (self.root / self.wheel).write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            self.install("auto", self.root)
        self.run_pip.assert_not_called()

    def test_offline(self):
        (self.root / self.wheel).write_bytes(b"ok")
        self.assertEqual(len(self.install('auto',self.root)),1)

    def test_no_unverified_install(self):
        self.run_pip.side_effect = subprocess.TimeoutExpired('pip', 600)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.install('ghfast')
        self.assertTrue(all('download' in c.args[0] for c in self.run_pip.call_args_list))

    def test_auto_asset(self):
        with patch.object(release, '_receive', side_effect=[ValueError(),OSError(),None]) as receive:
            release.download(dict(version='1.2.3'),'linux',self.root/'test',source='auto')
        url = release.asset_url('1.2.3','linux')
        self.assertEqual([c.args[1] for c in receive.call_args_list],
                         [release.DOWNLOAD_SOURCES[k]+url for k in ('ghfast','ghproxy','github')])
