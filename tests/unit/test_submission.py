"""Unit tests for the sealed-submission reliability work.

Offline only: a fake sandbox backend, temporary state/answers dirs, no Docker,
no OpenSandbox server, no DSH. Run with:

    python -m unittest discover -s tests/unit -v
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from examctl.errors import (  # noqa: E402
    AlreadySubmitted,
    InvalidRequest,
    ResidueDetected,
    SandboxCallFailed,
)
from examctl.policy import DEFAULT_POLICY_PATH, ExamPolicy  # noqa: E402
from examctl.session import ExamService  # noqa: E402
from examctl.state import AuditLog, SessionStore  # noqa: E402


class FakeLive:
    """In-memory /workspace plus transient-failure injection."""

    def __init__(self, files: dict[str, bytes], fail_ops: int = 0) -> None:
        self.files = dict(files)
        self.fail_ops = fail_ops
        self.calls = {"list": 0, "get": 0}

    def _maybe_fail(self) -> None:
        if self.fail_ops > 0:
            self.fail_ops -= 1
            raise SandboxCallFailed("transient sandbox read failure (injected)")

    def list_dir(self, path: str):
        self.calls["list"] += 1
        self._maybe_fail()
        from examctl.backend import FileEntry

        prefix = path.rstrip("/")
        entries = []
        seen_dirs = set()
        for full, data in self.files.items():
            if not full.startswith(prefix + "/"):
                continue
            rest = full[len(prefix) + 1:]
            if "/" in rest:
                child = prefix + "/" + rest.split("/", 1)[0]
                if child not in seen_dirs:
                    seen_dirs.add(child)
                    entries.append(FileEntry(path=child, entry_type="Directory", size=0))
                continue
            entries.append(FileEntry(path=full, entry_type="File", size=len(data)))
        return entries

    def get_file(self, src: str) -> bytes:
        self.calls["get"] += 1
        self._maybe_fail()
        if src not in self.files:
            raise SandboxCallFailed(f"no such file in sandbox: {src}")
        return self.files[src]

    def close(self) -> None:
        return None


class FakeBackend:
    def __init__(self, live: FakeLive) -> None:
        self.live = live
        self.available = True

    def connect(self, sandbox_id: str):
        if not self.available:
            raise SandboxCallFailed("sandbox unreachable (injected)")
        return self.live

    def list_managed(self):
        return []

    def state(self, sandbox_id: str):
        raise SandboxCallFailed("sandbox not found (404, injected)")


def make_service(tmp: Path, live: FakeLive):
    policy = ExamPolicy.load(DEFAULT_POLICY_PATH)
    backend = FakeBackend(live)
    state = tmp / "state"
    answers = tmp / "answers"
    svc = ExamService(
        policy=policy,
        backend=backend,
        store=SessionStore(state),
        audit=AuditLog(state),
        project_root=tmp,
        answers_dir=answers,
    )
    return svc, state, answers


def seed(svc: ExamService, session_id: str = "exam-test-01") -> None:
    svc.store.save(
        {
            "session_id": session_id,
            "sandbox_id": "sbx-" + session_id,
            "status": "active",
            "image": "python:3.12-slim",
        }
    )


def audit_events(state: Path) -> list[dict]:
    path = state / "audit.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class SubmissionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="exam-submit-test-")
        self.tmp = Path(self._tmp.name)
        self.session = "exam-test-01"
        self.live = FakeLive({"/workspace/answer.md": b"# answer\n\n42\n"})
        self.svc, self.state, self.answers = make_service(self.tmp, self.live)
        seed(self.svc, self.session)
        self.out = self.answers / self.session

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_product_grades_service_submission(self) -> None:
        from examctl_product.grade import grade_session

        self.live.files = {"/workspace/answer.json": b"42", "/workspace/empty.txt": b""}
        expected = self.tmp / "expected.json"
        expected.write_bytes(b"42")
        seal = self.svc.submit(self.session)
        self.assertTrue(self.svc.verify_submission(self.session)["ok"])
        result = grade_session(self.tmp, self.session, expected=expected)
        self.assertEqual(result["submission_sha256"], seal["submission_sha256"])
        self.assertEqual(result["grade"]["score"], 1)

        scripts = self.tmp / "scripts"
        scripts.mkdir()
        scorer = scripts / "scorer.py"
        scorer.write_text(
            "import argparse, json, pathlib\n"
            "p = argparse.ArgumentParser()\n"
            "p.add_argument('--submission-dir', required=True)\n"
            "p.add_argument('--json-out', required=True)\n"
            "a = p.parse_args()\n"
            "answer = json.loads((pathlib.Path(a.submission_dir) / 'frozen' / 'answer.json').read_text(encoding='utf-8'))\n"
            "pathlib.Path(a.json_out).write_text(json.dumps({'ok': True, 'score': 1 if answer == 42 else 0, 'max_score': 1}), encoding='utf-8')\n",
            encoding="utf-8",
        )
        external = grade_session(
            self.tmp,
            self.session,
            scorer="scripts/scorer.py",
            output="reports/external-grade.json",
        )
        self.assertEqual(external["grader_exit_code"], 0)
        self.assertEqual(external["submission_sha256"], seal["submission_sha256"])
        self.assertEqual(external["grade"]["score"], 1)
        self.assertTrue((self.tmp / "reports" / "external-grade.json").is_file())

    def test_regrade_never_reuses_or_overwrites_old_report_on_failure(self) -> None:
        from examctl_product.errors import ProductError
        from examctl_product.grade import grade_session

        self.svc.submit(self.session)
        scorer = self.tmp / "scripts" / "retry.py"
        scorer.parent.mkdir()
        output = self.tmp / "result.json"
        old = b'{"score":1}'
        output.write_bytes(old)
        prefix = "from pathlib import Path; import sys; out = Path(sys.argv[-1]); "
        for script in (
            "sys.exit(9)", "sys.exit(0)", "out.write_text('{')",
            """out.write_text('{"score":2}'); sys.exit(9)""",
        ):
            with self.subTest(script=script):
                scorer.write_text(prefix + script, encoding="utf-8")
                with self.assertRaises(ProductError) as err:
                    grade_session(self.tmp, self.session, scorer=scorer, output=output)
                self.assertEqual(err.exception.code, "GRADER_FAILED")
                self.assertEqual(output.read_bytes(), old)

    def test_arc_negative_verdict_is_a_fresh_result(self) -> None:
        from examctl_product.grade import grade_session

        self.svc.submit(self.session)
        scorer = self.tmp / "scripts" / "verdict.py"
        scorer.parent.mkdir()
        output = self.tmp / "grade.json"
        for key in ("valid", "exact_match"):
            payload = json.dumps({key: False})
            scorer.write_text(
                f"import sys, pathlib; pathlib.Path(sys.argv[-1]).write_text({payload!r}); sys.exit(1)",
                encoding="utf-8",
            )
            result = grade_session(self.tmp, self.session, scorer=scorer, output=output)
            self.assertEqual(result["grader_exit_code"], 1)
            self.assertEqual(result["grade"], {key: False})
            self.assertEqual(json.loads(output.read_bytes()), result["grade"])

    def test_product_rejects_changed_answer_before_calling_scorer(self) -> None:
        from examctl_product.errors import ProductError
        from examctl_product.grade import grade_session

        self.svc.submit(self.session)
        (self.out / "frozen" / "answer.md").write_bytes(b"changed")
        with self.assertRaises(ProductError) as raised:
            grade_session(self.tmp, self.session, scorer="scripts/not-called.py")
        self.assertEqual(raised.exception.code, "SUBMISSION_TAMPERED")
        self.assertEqual(raised.exception.exit_code, 8)

    # ---------------------------------------------------------------- sealing
    def test_submit_freezes_single_artifact_and_emits_formal_event(self) -> None:
        result = self.svc.submit(self.session)
        self.assertTrue(result["sealed"])
        self.assertEqual(result["file_count"], 1)
        self.assertFalse(result["already_submitted"])
        self.assertEqual(result["mode"], "candidate")
        self.assertRegex(result["submission_sha256"], r"^[0-9a-f]{64}$")
        frozen = self.out / "frozen" / "answer.md"
        self.assertTrue(frozen.is_file())
        self.assertEqual(frozen.read_bytes(), b"# answer\n\n42\n")
        sub = json.loads((self.out / "submission.json").read_text(encoding="utf-8"))
        self.assertEqual(sub["kind"], "exam_submission")
        self.assertTrue(sub["authoritative"])
        self.assertEqual(sub["submission_sha256"], result["submission_sha256"])
        events = [e for e in audit_events(self.state) if e["action"] == "submit.frozen"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["submission_sha256"], result["submission_sha256"])
        rec = self.svc.store.load(self.session)
        self.assertEqual(rec["submission_sha256"], result["submission_sha256"])
        # Draft and frozen copy agree (grading reads the frozen one).
        self.assertEqual((self.out / "files" / "answer.md").read_bytes(), frozen.read_bytes())

    def test_second_submit_is_refused_and_artifact_is_unchanged(self) -> None:
        first = self.svc.submit(self.session)
        frozen = self.out / "frozen" / "answer.md"
        before = frozen.read_bytes()
        self.live.files["/workspace/answer.md"] = b"# changed after submit\n"
        with self.assertRaises(AlreadySubmitted) as ctx:
            self.svc.submit(self.session)
        self.assertEqual(ctx.exception.code, "ALREADY_SUBMITTED")
        self.assertEqual(ctx.exception.detail["submission_sha256"], first["submission_sha256"])
        self.assertEqual(frozen.read_bytes(), before)
        rejected = [e for e in audit_events(self.state) if e["action"] == "submit.duplicate_rejected"]
        self.assertEqual(len(rejected), 1)

    def test_export_after_seal_is_refused(self) -> None:
        self.svc.submit(self.session)
        with self.assertRaises(InvalidRequest) as ctx:
            self.svc.export(self.session, allow_partial=True)
        self.assertIn("sealed submission", ctx.exception.message)
        frozen = (self.out / "frozen" / "answer.md").read_bytes()
        self.assertIn(b"42", frozen)

    def test_empty_submission_needs_allow_empty(self) -> None:
        self.live.files.clear()
        self.svc.export(self.session, allow_partial=True)
        with self.assertRaises(InvalidRequest):
            self.svc.submit(
                self.session, reason="candidate page frozen; operator seal", allow_empty=False
            )
        result = self.svc.submit(
            self.session, reason="candidate page frozen; operator seal", allow_empty=True
        )
        self.assertEqual(result["file_count"], 0)
        self.assertEqual(result["mode"], "operator")

    # ------------------------------------------------------------- verification
    def test_verify_detects_tampered_frozen_file(self) -> None:
        self.svc.submit(self.session)
        (self.out / "frozen" / "answer.md").write_bytes(b"# tampered\n")
        result = self.svc.verify_submission(self.session)
        self.assertFalse(result["ok"])
        self.assertEqual(result["checked"], 1)
        self.assertEqual(len(result["mismatches"]), 1)

    def test_verify_detects_extra_and_missing_files(self) -> None:
        self.svc.submit(self.session)
        (self.out / "frozen" / "extra.md").write_bytes(b"extra")
        extra = self.svc.verify_submission(self.session)
        self.assertFalse(extra["ok"])
        self.assertEqual(extra["extra"], ["extra.md"])
        (self.out / "frozen" / "extra.md").unlink()
        (self.out / "frozen" / "answer.md").unlink()
        missing = self.svc.verify_submission(self.session)
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["missing"], ["answer.md"])

    def test_verify_detects_manifest_tamper(self) -> None:
        self.svc.submit(self.session)
        path = self.out / "submission.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["files"][0]["size"] = 1
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        result = self.svc.verify_submission(self.session)
        self.assertFalse(result["ok"])
        self.assertTrue(any("content hash" in p for p in result["problems"]))

    def test_verify_answers_switches_to_sealed_artifact(self) -> None:
        self.svc.submit(self.session)
        result = self.svc.verify_answers(self.session)
        self.assertTrue(result["sealed"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["expected"], 1)
        # Draft-side tampering must not change the verdict: grading reads frozen/.
        (self.out / "files" / "answer.md").write_bytes(b"# draft tampered\n")
        again = self.svc.verify_answers(self.session)
        self.assertTrue(again["ok"])

    def test_draft_verify_is_marked_unsealed(self) -> None:
        self.svc.export(self.session)
        result = self.svc.verify_answers(self.session)
        self.assertFalse(result["sealed"])
        self.assertTrue(result["ok"])
        self.assertIn("draft export only", result["note"])

    def test_submit_lock_refuses_concurrent_seal(self) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        lock = self.out / ".submit.lock"
        lock.write_text("other-process", encoding="ascii")
        with self.assertRaises(InvalidRequest) as ctx:
            self.svc.submit(self.session)
        self.assertIn("another submit", ctx.exception.message)
        # Someone else's lock must survive our failed attempt.
        self.assertTrue(lock.is_file())
        lock.unlink()
        self.assertTrue(self.svc.submit(self.session)["sealed"])

    def test_verify_residue_accepts_empty_sealed_submission(self) -> None:
        self.live.files.clear()
        self.svc.export(self.session, allow_partial=True)
        self.svc.submit(
            self.session, reason="lost candidate: seal an empty sheet", allow_empty=True
        )
        self.svc._docker_residue = lambda sandbox_id: {
            "available": True,
            "matches": {"containers": [], "volumes": [], "networks": []},
        }
        result = self.svc.verify_residue(self.session)
        self.assertTrue(result["ok"])
        preserved = [c for c in result["checks"] if c["name"] == "answers_preserved"][0]
        self.assertTrue(preserved["pass"])
        self.assertIn("intentional abnormal seal", str(preserved["observed"].get("note")))

    # ------------------------------------------------------------ retry / draft
    def test_export_retries_transient_sandbox_reads(self) -> None:
        self.live.fail_ops = 2
        result = self.svc.export(self.session)
        self.assertEqual(result["file_count"], 1)
        retries = [e for e in audit_events(self.state) if e["action"] == "export.retry"]
        self.assertEqual(len(retries), 2)
        self.assertEqual([e["attempt"] for e in retries], [1, 2])

    def test_submit_refreshes_an_older_draft(self) -> None:
        self.svc.export(self.session)  # draft with only answer.md
        self.live.files["/workspace/report.md"] = b"report\n"
        result = self.svc.submit(self.session)
        self.assertEqual(result["file_count"], 2)
        self.assertTrue((self.out / "frozen" / "report.md").is_file())

    def test_failed_refresh_preserves_previous_draft(self) -> None:
        self.svc.export(self.session)
        before_manifest = (self.out / "manifest.json").read_bytes()
        before_answer = (self.out / "files" / "answer.md").read_bytes()
        self.live.fail_ops = 10
        with self.assertRaises(SandboxCallFailed):
            self.svc.export(self.session, refresh=True)
        self.assertEqual((self.out / "manifest.json").read_bytes(), before_manifest)
        self.assertEqual((self.out / "files" / "answer.md").read_bytes(), before_answer)

    def test_corrupt_session_record_is_not_treated_as_missing(self) -> None:
        path = self.svc.store.path_for(self.session)
        path.write_text("{not-json", encoding="utf-8")
        with self.assertRaises(InvalidRequest):
            self.svc.store.try_load(self.session)
        with self.assertRaises(InvalidRequest):
            self.svc.create(self.session)

    def test_verify_residue_fails_when_server_list_is_unavailable(self) -> None:
        self.svc.submit(self.session)
        self.svc._docker_residue = lambda sandbox_id: {
            "available": True,
            "matches": {"containers": [], "volumes": [], "networks": []},
        }

        def broken_list():
            raise SandboxCallFailed("server list unavailable (injected)")

        self.svc.backend.list_managed = broken_list
        with self.assertRaises(ResidueDetected):
            self.svc.verify_residue(self.session)

    def test_operator_seal_uses_draft_when_sandbox_is_gone(self) -> None:
        self.svc.export(self.session)
        self.svc.backend.available = False
        result = self.svc.submit(
            self.session, reason="page frozen; sealing the exported draft", allow_empty=True
        )
        self.assertEqual(result["mode"], "operator")
        self.assertEqual(result["file_count"], 1)
        self.assertTrue((self.out / "frozen" / "answer.md").is_file())

    def test_reopen_archives_old_artifact_and_seals_new_one(self) -> None:
        first = self.svc.submit(self.session)
        self.live.files["/workspace/report.md"] = b"report\n"
        second = self.svc.submit(
            self.session, reason="candidate wrote more; re-freeze approved", reopen=True
        )
        self.assertNotEqual(first["submission_sha256"], second["submission_sha256"])
        self.assertEqual(second["file_count"], 2)
        revisions = list((self.out / "revisions").iterdir())
        self.assertEqual(len(revisions), 1)
        old = json.loads((revisions[0] / "submission.json").read_text(encoding="utf-8"))
        self.assertEqual(old["submission_sha256"], first["submission_sha256"])
        self.assertTrue((revisions[0] / "frozen" / "answer.md").is_file())
        reopened = [e for e in audit_events(self.state) if e["action"] == "submit.reopened"]
        self.assertEqual(len(reopened), 1)


if __name__ == "__main__":
    unittest.main()
