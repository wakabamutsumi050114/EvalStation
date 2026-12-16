import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'scripts')]
from archive_evidence import archive
from validate_submission_zip import validate, REQUIRED
from examctl.osb_backend import OpenSandboxBackend
from exam_console.race import plan


class RC65(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=ROOT,prefix='exam 65 ')
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.sid='fixture-065'
        self.answer=self.root/'answers'/self.sid
        self.frozen=self.answer/'frozen'
        self.frozen.mkdir(parents=True)
        self.pack=self.frozen/'submission.zip'

    def manifest(self,**extra):
        body=b'raw\r\n\x00'
        (self.frozen/'item.bin').write_bytes(body)
        item=dict(relative_path='item.bin',size=len(body),sha256=hashlib.sha256(body).hexdigest())
        item.update(extra)
        (self.answer/'submission.json').write_text(json.dumps(dict(session_id=self.sid,files=[item])))
        return body

    def check_archive(self):
        return archive(project=self.root,session=self.sid,destination=self.root/'export')

    def test_relative(self):
        data=self.manifest()
        self.assertTrue(self.check_archive()['ok'])
        self.assertEqual((self.root/'export'/self.sid/'answers'/self.sid/'frozen/item.bin').read_bytes(),data)

    def test_bad_manifest(self):
        for change in (dict(path='b'),dict(relative_path='../other'),dict(size=1),dict(sha256='0'*64),dict(relative_path='absent')):
            self.manifest(**change)
            self.assertFalse(self.check_archive()['ok'])
        self.assertFalse((self.root/'export'/self.sid).exists())

    def make_zip(self,extra=None):
        with zipfile.ZipFile(self.pack,'w') as z:
            for name in REQUIRED:
                z.writestr(name,'{"id":"A"}' if name=='RESULTS.json' else 'test')
            if extra: z.writestr(extra,'test')

    def test_zip(self):
        self.make_zip()
        digest=hashlib.sha256(self.pack.read_bytes()).hexdigest()
        self.assertTrue(validate(self.pack,digest)['ok'])
        self.assertFalse(validate(self.pack,'0'*64)['ok'])

    def test_zip_incomplete(self):
        self.assertFalse(validate(self.pack)['ok'])
        self.pack.write_bytes(b'')
        self.assertFalse(validate(self.pack)['ok'])
        with zipfile.ZipFile(self.pack,'w') as z:z.writestr('REPORT.md','demo')
        self.assertFalse(validate(self.pack)['ok'])
        for name in ('../file','report.md','file:stream'):
            self.make_zip(name)
            self.assertFalse(validate(self.pack)['ok'])

    def test_release_excludes_logs(self):
        from build_release import included_files,build
        tmp=self.root/'tests'/'.runtime'
        tmp.mkdir(parents=True)
        (tmp/'anything.json').write_text('{}')
        (tmp.parent/'requests.jsonl').write_text('{}')
        self.assertEqual(included_files(self.root)[0],[])
        (tmp.parent/'demo.ps1').write_text('# 中文',encoding='utf-8')
        self.assertFalse(build(self.root,self.root/'fixture.zip')['ok'])

    def test_minutes(self):
        args=dict(paper='MIDNIGHT-01',models=['deepseek'])
        self.assertEqual(plan(dict(args,minutes=120))['minutes'],120)
        with self.assertRaises(ValueError):plan(dict(args,minutes=121))

    def test_local_proxy(self):
        with patch('urllib.request.build_opener') as build:
            res=build.return_value.open.return_value.__enter__.return_value
            res.status=200
            res.read.return_value=b'{}'
            backend=OpenSandboxBackend(domain='127.0.0.1:18123',api_key=None)
            backend.health()
            self.assertEqual(build.call_args.args[0].proxies,{})

    @unittest.skipUnless(shutil.which('powershell.exe'),'Windows only')
    def test_runner(self):
        ps=(ROOT/'tests/harness/run-arc-smoke-five.ps1').read_text(encoding='utf-8-sig')
        functions=ps[ps.index('function Write-Utf8NoBom'):ps.index('function Invoke-OneModel')]
        code=r"""
$ErrorActionPreference='Stop'
$ProjectDir=$pwd.Path
$utf8NoBom=New-Object Text.UTF8Encoding($false)
$PythonExe=(Get-Command python.exe).Source
$Paper='ARC-AGI-2-SMOKE-5'
$ExpectedTasks=5
$ExpectedInputs=6
$id=New-ExamSessionId 'sreb04-final2-dsflash1214' '20261214-215739-12345678'
if($id.Length -gt 41 -or $id -cnotmatch '^[a-z0-9][a-z0-9-]{2,40}$'){throw 'session length'}
$status=@{status='active';session_id=$id;expires_at=[datetimeoffset]::UtcNow.AddMinutes(135).ToString('o')}
Assert-ExamWindow $status $id 120
$status.expires_at=[datetimeoffset]::UtcNow.AddMinutes(125).ToString('o')
try {Assert-ExamWindow $status $id 120;throw 'accepted short TTL'} catch {if($_.Exception.Message -ne 'TTL_TOO_SHORT'){throw}}
$valid=Invoke-Score $id "$pwd\pass"
if(!$valid.Ok -or $valid.ExitCode -ne 1 -or !(Test-Path 'pass\score.json')){throw ('failed valid grade: '+$valid.Error)}
try {Invoke-Score $id "$pwd\pass"; throw 'accepted stale grade'} catch {if($_.Exception.Message -notlike 'SCORE_OUTPUT_INVALID*'){throw}}
$bad=Invoke-Score $id "$pwd\fail"
if($bad.Ok -or (Test-Path 'fail\score.json')){throw 'accepted nonzero error'}
"""
        for name in ('scripts','pass','fail'):(self.root/name).mkdir()
        (self.root/'scripts/score-arc-local.py').write_text(
            "import sys,pathlib\np=pathlib.Path(sys.argv[-1])\np.write_text('{\"total_tasks\":5,\"total_test_inputs\":6,\"passed_tasks\":1,\"passed_test_inputs\":1}')\nsys.exit(1 if p.parent.name=='pass' else 2)\n")
        (self.root/'check.ps1').write_text(functions+code,encoding='utf-8-sig')
        run=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-File','check.ps1'],cwd=self.root,capture_output=True,timeout=30)
        self.assertEqual(run.returncode,0,run.stderr[:500])
