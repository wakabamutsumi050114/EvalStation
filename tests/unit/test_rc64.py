import unittest,json,tempfile,subprocess,shutil,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'src'))
from scripts.observe_dsh import snapshot
from exam_console.examiner import review


class Regression(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.sid='es6-'+'a'*16
        self.folder=self.root/'reports/evidence'/('arc-session-'+self.sid)/'deepseek'
        self.folder.mkdir(parents=True)
        self.row=dict(id=self.sid,model='deepseek',state='running')
        self.batch=dict(id='1'*16,minutes=15,paper='ARC-AGI-2-SMOKE-5',rows=[self.row])

    def save(self,name,**data):
        p=self.folder/name
        p.parent.mkdir(exist_ok=True,parents=True)
        p.write_text(json.dumps(data),encoding='utf8')

    def test_selector(self):
        for model,badge,level,expected in [('deepseek-flash','1214','High',True),
                ('deepseek-v4-pro','1214','High',False),('deepseek-flash','1017','High',False),
                ('deepseek-flash','1214','Low',False)]:
            self.save('selected-model.json',modelId=model,badge=badge,text=level)
            self.assertIs(snapshot(self.folder)['flash1214_high'],expected)

    def test_metrics(self):
        self.save('started.json',session_id=self.sid)
        self.save('summary.json',session_id=self.sid,ok=False,cleanup_ok=True,destroy_ok=True,residue_ok=True)
        self.save('credential-proxy.metrics.jsonl',method='POST',path='/v1/messages?private',status=404)
        d=snapshot(self.folder)
        self.assertTrue(d['route_error'] and d['finished'] and d['clean'])
        self.assertNotIn('private',str(d))
        self.assertEqual(d['messages_ok'],0)

    def test_timer(self):
        self.save('progress.json',step='answering',time='2026-12-14T13:00:05Z')
        self.save('timer.json',started='2026-12-14T13:00:00Z',deadline='2026-12-14T13:15:00Z')
        self.assertTrue(review(self.root,self.batch)['rows'][0]['deadline'])
        self.save(self.root/'answers'/self.sid/'submission.json',session_id=self.sid,
                  authoritative=True,mode='candidate',frozen_at='2026-12-14T13:12:00Z')
        item=review(self.root,self.batch)['rows'][0]
        self.assertIsNone(item['deadline'])
        self.assertEqual(item['step'],'collecting')

    def test_missing(self):
        self.row['state']='failed'
        self.save('summary.json',model_slug='deepseek',session_id=self.sid,
                  errors=['MISSING_PREDICTIONS'],prompt_sent=True,candidate_submitted=True)
        item=review(self.root,self.batch)['rows'][0]
        self.assertEqual(item['result'],'ungraded')
        self.assertIn('predictions.json',item['hint'])

    @unittest.skipUnless(shutil.which('powershell.exe'),'Windows runner')
    def test_seal(self):
        (self.root/'frozen').mkdir()
        (self.root/'submission.json').write_text('{}')
        script=(ROOT/'tests/harness/run-arc-smoke-five.ps1').read_text(encoding='utf-8-sig')
        gate=script[script.index('function Assert-Gradeable'):script.index('function Invoke-Score')]
        checks=r"""
$ErrorActionPreference='Stop'
$s=@{authoritative=$true;mode='candidate';file_count=0}
$t=(Get-Date).AddMinutes(1)
function Check-Case($expected) {
    $actual='OK'
    try {Assert-Gradeable $s $pwd.Path $t} catch {$actual=$_.Exception.Message}
    if($actual -ne $expected){throw "$expected vs $actual"}
}
Check-Case 'EMPTY_SEAL'
$s.file_count=1
Check-Case 'MISSING_PREDICTIONS'
[IO.File]::WriteAllBytes((Join-Path $pwd.Path 'frozen/predictions.json'),[byte[]]@())
Check-Case 'EMPTY_PREDICTIONS'
Set-Content -LiteralPath frozen/predictions.json -Value '{}'
Check-Case 'OK'
$s.mode='operator'
Check-Case 'NOT_CANDIDATE'
$s.mode='candidate'
$t=(Get-Date).AddMinutes(-1)
Check-Case 'LATE_SEAL'
"""
        subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',gate+checks],cwd=self.root,check=True)
