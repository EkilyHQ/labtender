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
        self.run_pip = self.enterContext(patch.object(subprocess, 'run'))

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
        self.run_pip.side_effect = [subprocess.CalledProcessError(1,'pip'), None, None]
        a,b,c = self.install('auto')
        self.assertIn('https://pypi.tuna.tsinghua.edu.cn/simple', a)
        self.assertIn('https://pypi.org/simple', b)
        self.assertNotEqual(a[a.index('--dest')+1], b[b.index('--dest')+1])
        self.assertIn(b[b.index('--dest')+1], c)

    def test_direct_and_mirror_preferences(self):
        for mode in ['github','ghfast','ghproxy','unknown']:
            self.run_pip.reset_mock()
            a,b = self.install(mode)
            self.assertIn('https://pypi.tuna.tsinghua.edu.cn/simple' if mode in ('ghfast','ghproxy')
                          else 'https://pypi.org/simple', a)

    def test_offline(self):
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
