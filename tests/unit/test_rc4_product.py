"""RC4 product CLI, simulation, planning, and recovery tests (offline only)."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from examctl_product.cli import main  # noqa: E402
from examctl_product.config import default_plan, validate_plan  # noqa: E402
from examctl_product.demo import run_demo  # noqa: E402
from examctl_product.errors import InvalidConfig  # noqa: E402
from examctl_product.grade import grade_demo_report  # noqa: E402
from examctl_product.plan import create_plan  # noqa: E402
from examctl_product.report import build_report  # noqa: E402
from examctl_product.runtime import recover_run, run_plan, watch_run  # noqa: E402
from examctl_product.util import atomic_write_json, exclusive_lock  # noqa: E402


class DemoTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="rc4-demo-test-")
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_demo_completes_full_simulated_lifecycle(self) -> None:
        result = run_demo(self.root, output="reports/demo")
        self.assertTrue(result["ok"])
        self.assertEqual(result["mode"], "simulation")
        self.assertFalse(result["real_sandbox"])
        self.assertFalse(result["security_validation"])
        self.assertEqual(result["model_calls"], 0)
        self.assertFalse(result["api_key_used"])
        self.assertEqual(len(result["candidates"]), 2)
        normal, abnormal = result["candidates"]
        self.assertEqual(normal["grade"]["score"], 1)
        self.assertEqual(abnormal["grade"]["score"], 0)
        self.assertEqual(abnormal["seal_mode"], "operator")
        self.assertTrue(all(item["verify"]["ok"] for item in result["candidates"]))
        output = self.root / "reports" / "demo"
        self.assertTrue((output / "report.md").is_file())
        self.assertTrue((output / "report.json").is_file())
        self.assertTrue((output / "events.jsonl").is_file())
        self.assertTrue((output / "interventions.jsonl").is_file())
        self.assertFalse((output / "runtime").exists())
        self.assertTrue((output / "answers" / normal["session_id"] / "frozen" / "answer.json").is_file())

    def test_repeated_demo_is_idempotent(self) -> None:
        first = run_demo(self.root, output="reports/demo")
        second = run_demo(self.root, output="reports/demo")
        self.assertTrue(second["already_completed"])
        self.assertEqual(first["candidates"][0]["submission_sha256"], second["candidates"][0]["submission_sha256"])

    def test_demo_grade_and_report_commands(self) -> None:
        result = run_demo(self.root, output="reports/demo")
        grade = grade_demo_report(self.root / "reports" / "demo" / "report.json")
        self.assertTrue(grade["ok"])
        self.assertEqual(grade["model_calls"], 0)
        report = build_report(self.root, source="reports/demo/report.json", output="reports/acceptance.json")
        self.assertTrue(report["ok"])
        self.assertTrue((self.root / "reports" / "acceptance.md").is_file())


class PlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="rc4-plan-test-")
        self.root = Path(self._tmp.name)
        (self.root / "packages").mkdir()
        (self.root / "packages" / "demo").mkdir()
        (self.root / "config").mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_plan_generation_and_real_dry_run(self) -> None:
        result = create_plan(
            self.root,
            name="Test Exam",
            mode="real",
            candidate_count=2,
            package="packages/demo",
            duration_minutes=45,
            concurrency=2,
            credential_ref="QUEN_API_KEY",
            proctor_credential_ref="PROCTOR_API_KEY",
            model="DeepSeek-V4.1-Flash",
            output="exam-plan.json",
        )
        self.assertTrue(Path(result["plan_path"]).is_file())
        plan = validate_plan(result["plan"], project_root=self.root)
        dry = run_plan(self.root, plan, execute=False)
        self.assertTrue(dry["dry_run"])
        self.assertFalse(dry["paid_model_calls_started"])
        self.assertIn("-CandidateModel", dry["command"])

    def test_secret_literal_is_rejected(self) -> None:
        plan = default_plan(name="safe", mode="simulation", candidate_count=1)
        plan["candidates"][0]["note"] = "sk-test-RC4NOTALLOWED0123456789abcdef"
        with self.assertRaises(InvalidConfig):
            validate_plan(plan, project_root=self.root)

    def test_duplicate_session_ids_are_rejected(self) -> None:
        plan = default_plan(name="safe", mode="simulation", candidate_count=2)
        plan["candidates"][1]["id"] = plan["candidates"][0]["id"]
        with self.assertRaises(InvalidConfig):
            validate_plan(plan, project_root=self.root)


class CliTests(unittest.TestCase):
    def _invoke(self, argv: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_help_lists_unified_commands(self) -> None:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            with self.assertRaises(SystemExit) as ctx:
                main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("doctor", stdout.getvalue())
        self.assertIn("demo", stdout.getvalue())
        self.assertIn("recover", stdout.getvalue())

    def test_unknown_command_returns_structured_json(self) -> None:
        code, stdout, _stderr = self._invoke(["not-a-command"])
        self.assertEqual(code, 7)
        payload = json.loads(stdout)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "INVALID_REQUEST")

    def test_invalid_product_flag_returns_structured_json(self) -> None:
        code, stdout, _stderr = self._invoke(["plan", "--candidates", "0"])
        self.assertEqual(code, 7)
        payload = json.loads(stdout)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "INVALID_CONFIG")
        self.assertTrue(payload["error"]["remedy"])

    def test_keyboard_interrupt_returns_exit_130_json(self) -> None:
        with mock.patch("examctl_product.cli.watch_run", side_effect=KeyboardInterrupt):
            code, stdout, _stderr = self._invoke(["watch", "--run-id", "run-test"])
        self.assertEqual(code, 130)
        payload = json.loads(stdout)
        self.assertEqual(payload["error"]["code"], "INTERRUPTED")


class RecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="rc4-recover-test-")
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_exclusive_lock_blocks_duplicate_run(self) -> None:
        lock = self.root / "state" / "rc4" / "run.lock"
        with exclusive_lock(lock, owner="first"):
            with self.assertRaises(Exception) as ctx:
                with exclusive_lock(lock, owner="second"):
                    pass
            self.assertEqual(getattr(ctx.exception, "code", ""), "ALREADY_RUNNING")
        self.assertFalse(lock.exists())

    def test_recover_and_watch_once_use_journal(self) -> None:
        journal = {
            "schema": 1,
            "run_id": "run-test-01",
            "name": "test",
            "mode": "real",
            "status": "running",
            "deadline": "2099-01-01T00:00:00Z",
            "plan": {"reminders_minutes": [30, 10, 5]},
            "candidates": [{"id": "exam-test-01"}],
            "interventions": [],
        }
        path = self.root / "state" / "rc4" / "runs" / "run-test-01.json"
        atomic_write_json(path, journal)
        recovered = recover_run(self.root, run_id="run-test-01", apply=True)
        self.assertTrue(recovered["ok"])
        self.assertEqual(recovered["actions"][0]["action"], "inspect_batch_job")
        watched = watch_run(self.root, run_id="run-test-01", once=True)
        self.assertTrue(watched["ok"])
        self.assertGreaterEqual(watched["minutes_remaining"], 0)


if __name__ == "__main__":
    unittest.main()
