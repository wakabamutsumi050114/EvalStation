from pathlib import Path, PureWindowsPath
import sys
import tempfile
import unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from scripts import first_run as guide
from exam_console.discovery import resolve_dsh, chrome


class FirstRun(unittest.TestCase):
    def test_wsl(self):
        data='docker-desktop\r\nDebian\r\nUbuntu-24.04\r\n'.encode('utf-16-le')
        self.assertEqual(guide.choose(data),'Ubuntu-24.04')
        self.assertEqual(guide.choose(data,'Debian'),'Debian')
        self.assertIsNone(guide.choose(data,'Ubuntu'))
        self.assertIsNone(guide.choose(b'docker-desktop\n--help\n'))
        self.assertEqual(guide.drive_path(PureWindowsPath('E:/考场 66')),'/mnt/e/考场 66')

    def test_install_needs_confirmation(self):
        data=dict(distro='Ubuntu',checks=[dict(code=k,ok=True) for k in
                  ['folder','paper','wsl','docker','linuxpy','mount','port']])
        with patch.object(guide,'listening',return_value=False),patch.object(guide,'idle',return_value=True),\
             patch.object(guide,'drive_path',return_value='/mnt/c/space test'),patch.object(guide.subprocess,'run') as run:
            self.assertFalse(guide.install(data,lambda q:''))
            self.assertFalse(guide.install(dict(data,checks=[]),lambda q:'INSTALL'))
            run.assert_not_called()
            run.return_value.returncode=0
            self.assertTrue(guide.install(data,lambda q:'INSTALL'))
            cmd=run.call_args.args[0]
            self.assertEqual(cmd[-1],'/mnt/c/space test/scripts/setup-wsl.sh')
            self.assertNotIn('--install-os-packages',cmd)
            self.assertNotIn('--xfs-dataroot',cmd)

    def test_desktop(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            exe=root/'DeepSeek Harness/DeepSeek Harness.exe'
            (exe.parent/'resources').mkdir(parents=True)
            exe.touch()
            (exe.parent/'resources/app.asar').touch()
            browser=root/'Google/Chrome/Application/chrome.exe'
            browser.parent.mkdir(parents=True)
            browser.touch()
            self.assertEqual(chrome({'PROGRAMFILES':d}),browser)
            self.assertIsNone(chrome({'EVALSTATION_CHROME':'missing'}))
            self.assertEqual(resolve_dsh({'PROGRAMFILES':d})[0],exe)
            self.assertEqual(resolve_dsh({'DSH_NODE_EXECUTABLE':str(exe)})[0],exe)

    def test_install_images(self):
        self.assertEqual(guide.assets(),['opensandbox/execd:v1.1.0','opensandbox/egress:v1.1.7','python:3.12-slim'])
        source=(ROOT/'scripts/setup-wsl.sh').read_text(encoding='utf8')
        self.assertNotIn('resolve_image',source)
        self.assertNotIn('latest',source)
        self.assertNotIn('rewrote image',source)
        for part in source.split("<<'PY'\n")[1:]:
            compile(part.split('\nPY\n')[0],'<fixture>','exec')

    def test_quick_ignores_formal_dependencies(self):
        with patch.object(guide, 'probe') as probe, patch.object(guide, 'environment') as env, \
             patch.object(guide, 'listening', return_value=True):
            data = guide.detect_quick()
        probe.assert_not_called()
        env.assert_not_called()
        self.assertFalse(data['passed'])
        self.assertFalse(data['model_called'])
        self.assertEqual([x['code'] for x in data['checks']], ['folder', 'python', 'files', 'port'])

    def test_setup_failure_does_not_report_ready(self):
        with patch.object(guide,'probe',return_value=(False,b'')),patch.object(guide,'environment',return_value={
            'DSH_INSTALL_DIR':'','DSH_NODE_EXECUTABLE':'','PATH':''}),patch.object(guide,'supports_node',return_value=False):
            data=guide.detect()
            self.assertFalse(data['passed'])
            self.assertFalse(data['model_called'])
            self.assertFalse(next(x['ok'] for x in data['checks'] if x['code']=='wsl'))
