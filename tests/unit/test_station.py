"""Loopback contract tests. All records synthetic and confined to temporary state."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import urllib.request
from urllib.error import HTTPError
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from exam_console.api import ConsoleApi
from exam_console.server import ConsoleServer
from exam_console.batch import BatchService
from examctl_product.grade import grade_session
from examctl_product.runtime import run_plan
from test_submission import FakeLive, make_service, seed


class StationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "packages" / "demo").mkdir(parents=True)
        svc, _, _ = make_service(self.root, FakeLive({"/workspace/answer.json": b"42"}))
        self.svc = svc
        api = ConsoleApi.__new__(ConsoleApi)
        api.service = svc
        api.project_root = self.root
        api.batch = BatchService(self.root)
        self.api = api
        http = ConsoleServer(("127.0.0.1", 0), api, verbose=False)
        http.port = http.server_address[1]
        host = f"127.0.0.1:{http.port}"
        http.allowed_hosts = {host}
        self.url = "http://" + host
        http.allowed_origins = {self.url}
        self.client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        threading.Thread(target=http.serve_forever, kwargs={"poll_interval": .05}, daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)

    def call(self, route, form=None, header=True):
        req = urllib.request.Request(self.url + route, data=None if form is None else json.dumps(form).encode(),
                                     headers={"Origin":self.url, "Content-Type":"application/json"})
        if header:
            req.add_header("X-Exam-Console", "1")
        with self.client.open(req, timeout=5) as res:
            return json.load(res)

    def test_rc6_queue_http(self):
        from exam_console.race import Race
        runner = self.api.races = Race(self.root, lambda: False)
        body = dict(paper="ARC-AGI-2-PUBLIC", models=["qwen4"], minutes=90, action="check")
        self.assertFalse(self.call("/api/race")["active"])
        self.assertEqual(self.call("/api/examiner")["rows"],[])
        with self.assertRaises(HTTPError) as err:
            self.call("/api/examiner", {"action":"start"})
        self.assertEqual(err.exception.code,405)
        with patch.object(runner, "checks", return_value=[dict(passed=True)]):
            with self.assertRaises(HTTPError) as err:
                self.call("/api/race", body, False)
            self.assertEqual(err.exception.code, 403)
            token = self.call("/api/race", body)["ticket"]
            with self.assertRaises(HTTPError) as err:
                self.call("/api/race", dict(body, action="start", ticket=token, confirm="开考", minutes=60))
            self.assertEqual(err.exception.code, 409)
            runner.folder.mkdir(parents=True)
            runner.marker.touch()
            self.assertTrue(self.call("/api/race")["interrupted"])
            with self.assertRaises(HTTPError) as err:
                self.call("/api/batch/prepare", {})
            self.assertEqual(err.exception.code, 403)

    def test_read_only_historical_examiner(self):
        from exam_console.race import Race, save
        q = self.api.races = Race(self.root, lambda:False)
        batch="abcdef012345abcd"
        record=dict(id=batch,paper="ARC-AGI-2-PUBLIC",minutes=90,ended="2026-12-14T00:00:00Z",
            rows=[dict(id="es6-1111111111111111",model="step5",state="failed",errors=["PRIVATE_TEST"])])
        save(self.root/"reports/rc6/runs"/(batch+".json"),record)
        self.assertEqual(self.call("/api/examiner/history")["batches"][0]["batch"],batch)
        result=self.call("/api/examiner/"+batch)
        self.assertEqual(result["batch"],batch)
        self.assertNotIn("PRIVATE_TEST",json.dumps(result))
        self.assertIsNone(result["rows"][0]["grade"])
        with self.assertRaises(HTTPError) as e:
            self.call("/api/examiner/"+batch,{"action":"start"})
        self.assertEqual(e.exception.code,405)
        with self.assertRaises(HTTPError) as e:
            self.call("/api/examiner/1111111111111111")
        self.assertEqual(e.exception.code,404)

    def test_offline_endpoint_requires_header(self):
        from exam_console.race import Race
        self.api.races = Race(self.root, lambda:False)
        with patch("exam_console.offline.run_checks",return_value=dict(ok=True,mode="offline")) as run:
            with self.assertRaises(HTTPError) as e:
                self.call("/api/race", {"action":"offline"}, False)
            self.assertEqual(e.exception.code,403)
            run.assert_not_called()
            self.assertEqual(self.call("/api/race",{"action":"offline"})["mode"],"offline")
            run.assert_called_once_with(self.root)

    def test_resources(self):
        for path in ("/", "/station", "/practice", "/practice.js", "/station.js", "/station.css", "/glyphs.js", "/practice.css", "/mark.svg"):
            with self.client.open(self.url + path, timeout=5) as res:
                self.assertNotIn("unsafe-inline", res.headers["Content-Security-Policy"])
                self.assertGreater(len(res.read()), 100)

    def test_no_sample_data_and_real_submission(self):
        self.assertEqual(self.call("/api/station")["sessions"], [])
        seed(self.svc, "test-472")
        result = self.svc.submit("test-472")
        target = self.root / "reports/rc4/test-472-grade.json"
        expected = self.root / "expected.json"
        expected.write_text("42", encoding="utf8")
        grade_session(self.root, "test-472", expected=expected, output=target)
        self.svc.audit.event("submit.note", session_id="test-472", note="PRIVATE_PROBE")
        v = self.call("/api/station")
        self.assertEqual(v["sessions"][0]["sha"], result["submission_sha256"])
        self.assertTrue(v["scores"][0]["match"])
        self.assertEqual(v["scores"][0]["score"], 1)
        self.assertNotIn("PRIVATE_PROBE", json.dumps(v))
        self.assertTrue(self.call("/api/sessions/test-472/verify-answers", {})["sealed"])
        report = json.loads(target.read_text(encoding="utf8"))
        report["submission_sha256"] = "a"*64
        target.write_text(json.dumps(report), encoding="utf8")
        self.assertFalse(self.call("/api/station")["scores"][0]["match"])

    def test_cli_indexes_only_successful_grades(self):
        import argparse
        from examctl_product.cli import _cmd_grade
        from examctl_product.errors import ProductError
        seed(self.svc, "test-473")
        self.svc.submit("test-473")
        expected = self.root / "expected.json"
        expected.write_text("42", encoding="utf8")
        args = argparse.Namespace(project=str(self.root), demo_report=None, session="test-473",
                                  expected=str(expected), scorer=None, output=None)
        self.assertTrue(_cmd_grade(args)["station_indexed"])
        result = self.call("/api/station")["scores"][0]
        self.assertEqual(result["score"], 1)
        args.scorer = "scripts/nonexistent.py"
        with self.assertRaises(ProductError):
            _cmd_grade(args)
        self.assertEqual(self.call("/api/station")["scores"][0], result)

    def test_plan_download_never_starts_a_batch(self):
        data = dict(count=2, minutes=30, model="Synthetic", ref="TEST_API_KEY", package="demo")
        with patch.object(BatchService, "prepare", side_effect=AssertionError):
            p = self.call("/api/station/plan", data)["plan"]
            self.assertEqual(len(p["candidates"]), 2)
            preview = run_plan(self.root, p, execute=False)
            self.assertTrue(preview["dry_run"])
            self.assertFalse(preview["paid_model_calls_started"])
        for form in [dict(data, count=0), dict(data, ref="bad value"), dict(data, package="../outside")]:
            with self.assertRaises(HTTPError) as ex:
                self.call("/api/station/plan", form)
            self.assertEqual(ex.exception.code, 400)
        with self.assertRaises(HTTPError) as ex:
            self.call("/api/station/plan", data, header=False)
        self.assertEqual(ex.exception.code, 403)
