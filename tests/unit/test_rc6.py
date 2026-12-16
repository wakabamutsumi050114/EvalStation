"""No real examctl or model processes. Synthetic submissions in temp roots."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from exam_console import race


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.q = race.Race(self.root, lambda: False)
        self.cfg = dict(paper="ARC-AGI-2-PUBLIC", models=["step5", "deepseek"], minutes=90)
        self.enterContext(patch.object(self.q, "checks", return_value=[dict(passed=True)]))
        self.enterContext(patch.object(race, "roots", lambda r: (r,)))
        self.enterContext(patch.object(race, "answer_path", return_value=True))
        self.enterContext(patch.object(race, "pack_ok", return_value=True))
        self.thread = self.enterContext(patch.object(race.threading,"Thread"))
        # Discovery has its own tests. The queue fake accepts only ticket-bearing exam calls.
        self.enterContext(patch("exam_console.discovery.running_desktop", return_value=None))
        self.runner = self.enterContext(patch.object(race.subprocess, "run", side_effect=self.fake))
        self.flags = {}
        self.calls = []

    def fake(self, args, **kw):
        sid = args[args.index("-Ticket")+1]
        model = args[args.index("-OnlyModel")+1]
        self.calls.append(model)
        from exam_console.offline import fixture_service
        svc = fixture_service(self.root,b"{}",sid)
        sha = svc.submit(sid)["submission_sha256"]
        svc.store.save(dict(session_id=sid,status="destroyed"))
        result = dict(ok=True, model_selected=True, prompt_sent=True, on_time=True, model_slug=model, session_id=sid, candidate_submitted=True, verify_answers_ok=True, scoring_ok=True,
                      destroy_ok=True, residue_ok=True, cleanup_ok=True, submission_sha256=sha,
                      score=dict(total_tasks=120,passed_tasks=13,total_test_inputs=167,passed_test_inputs=20))
        result.update(self.flags)
        race.save(self.root/"reports/evidence"/("arc-session-"+sid)/"summary.json", dict(ok=True, results=[result]))
        return SimpleNamespace(returncode=0)

    def request(self):
        ticket = self.q.control(dict(self.cfg, action="check"))["ticket"]
        return dict(self.cfg, action="start", ticket=ticket, confirm="开考")

    def test_order_grades_restart_and_no_replay(self):
        request = self.request()
        self.q.control(request)
        with self.assertRaises(ValueError):
            self.q.control(request)
        self.q.work()
        self.assertEqual(self.calls, self.cfg["models"])
        self.assertEqual(len(list((self.root/"reports/rc6").glob("*-grade.json"))), 2)
        q2 = race.Race(self.root, lambda: False)
        self.assertFalse(q2.active())
        self.assertEqual(q2.status()["run"]["rows"][0]["grade"]["passed_tasks"], 13)
        with self.assertRaises(ValueError):
            self.q.control(request)

    def test_fail_closed(self):
        for f in ("model_selected","prompt_sent","on_time","candidate_submitted","verify_answers_ok","scoring_ok","residue_ok","destroy_ok","cleanup_ok","submission_sha256"):
            self.flags = {f:False}
            self.q.control(self.request())
            self.q.work()
            self.assertEqual(["failed","skipped"], [r["state"] for r in self.q.run["rows"]])
            self.assertFalse(list((self.root/"reports/rc6").glob("*-grade.json")))
            self.assertIsNone(self.q.status()["brief"]["rows"][0]["grade"])

    def test_brief_is_derived_and_revoked_if_seal_changed(self):
        self.q.control(self.request())
        self.q.work()
        brief = race.read(self.root/"reports/rc6/examiner-latest.json")
        self.assertEqual(brief["rows"][0]["grade"]["passed_tasks"],13)
        sid = brief["rows"][0]["id"]
        race.save(self.root/"answers"/sid/"submission.json",dict(authoritative=True,mode="operator",session_id=sid))
        status = self.q.status()
        self.assertIsNone(status["brief"]["rows"][0]["grade"])
        self.assertNotIn("grade", status["run"]["rows"][0])

    def test_launch_failure_is_not_a_score(self):
        self.q.control(self.request())
        row = self.q.run["rows"][0]
        sid = row["id"]
        row["state"] = "failed"
        race.save(self.root/"answers"/sid/"submission.json",
            dict(session_id=sid,authoritative=True,mode="operator",file_count=0))
        race.save(self.q.evidence(row)/row["model"]/"summary.json",dict(
            session_id=sid, model_slug=row["model"], prompt_sent=False, model_selected=False,
            errors=["NativeCommandError wsl.exe status --session NEVER_EXPORT"],raw="NEVER_EXPORT"))
        race.save(self.root/"state/sessions"/(sid+".json"),
            dict(session_id=sid,exec_calls=0,other="NEVER_EXPORT"))
        self.q.publish_brief()
        record = race.read(self.root/"reports/rc6/examiner"/(sid+".json"))
        self.assertNotIn("NEVER_EXPORT",str(record))
        self.assertNotIn(self.q.run["rows"][1]["id"],str(record))
        item = record["candidate"]
        self.assertEqual(item["result"],"not_started")
        self.assertEqual(item["cause"],"wsl_status")
        self.assertEqual(item["commands"],0)
        self.assertIsNone(item["grade"])

    def test_live_stage_allowlist(self):
        self.q.control(self.request())
        row = self.q.run["rows"][0]
        row["state"] = "running"
        p = self.q.evidence(row)/row["model"]/"progress.json"
        race.save(p,dict(step="answering"))
        self.assertEqual(self.q.status()["brief"]["rows"][0]["step"],"answering")
        race.save(p,dict(step="NEVER_EXPORT"))
        self.assertIsNone(self.q.status()["brief"]["rows"][0]["step"])

    def test_archives_recheck_frozen_files_without_mutating_history(self):
        self.q.control(self.request())
        self.q.work()
        first = self.q.history()[0]["batch"]
        self.q.control(self.request())
        self.q.work()
        self.assertEqual(len(self.q.history()),2)
        report = self.q.archived(first)
        self.assertEqual(report["batch"],first)
        self.assertEqual(report["rows"][0]["grade"]["passed_tasks"],13)
        sid = report["rows"][0]["id"]
        grade = self.root/"reports/rc6"/(sid+"-grade.json")
        before = grade.read_bytes()
        (self.root/"answers"/sid/"frozen/predictions.json").write_bytes(b"[]")
        self.assertIsNone(self.q.archived(first)["rows"][0]["grade"])
        self.assertEqual(grade.read_bytes(),before)
        self.assertEqual(self.q.archived("../latest"),{})
        self.assertEqual(self.q.status()["brief"]["rows"][0]["grade"]["passed_tasks"],13)

    def test_offline_cannot_start_or_replace_a_real_queue(self):
        with patch("exam_console.offline.run_checks",return_value={"mode":"offline"}) as check:
            self.assertEqual(self.q.control(dict(self.cfg,action="offline"))["mode"],"offline")
            self.runner.assert_not_called()
            self.thread.assert_not_called()
            self.assertFalse(self.q.journal.exists())
            self.q.control(self.request())
            with self.assertRaises(ValueError):
                self.q.control(dict(action="offline"))
            check.assert_called_once_with(self.root)

    def test_stop(self):
        self.q.control(self.request())
        self.q.control(dict(action="stop", id=self.q.run["id"]))
        self.q.work()
        self.runner.assert_not_called()
        self.assertFalse(self.q.active())

    def test_invalid_and_expired(self):
        for change in (dict(minutes=True),dict(minutes=106),dict(models=["step5","step5"]),
                       dict(models=["oops"]),dict(paper="../bad"),dict(confirm="")):
            with self.assertRaises(ValueError):
                self.q.control(dict(self.request(),**change))
        r = self.request()
        with patch.object(race.time,"monotonic",return_value=self.q.ticket[2]+1), self.assertRaises(ValueError):
            self.q.control(r)
        self.thread.assert_not_called()

    def test_failed_recheck(self):
        r = self.request()
        self.q.checks.return_value = [dict(passed=False)]
        self.assertIsNone(self.q.control(r)["ticket"])
        self.thread.assert_not_called()


class PackTests(unittest.TestCase):
    def test_pins(self):
        for p in race.PAPERS:
            self.assertTrue(race.pack_ok(ROOT, p))
