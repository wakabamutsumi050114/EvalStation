"""Grade sealed submissions without mutating them."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from .errors import InvalidConfig, NotFound, ProductError
from .util import atomic_write_json, read_json


def grade_demo_report(report_path: Path) -> dict:
    report = read_json(report_path)
    if report.get("mode") != "simulation":
        raise InvalidConfig("selected report is not a simulation report")
    return {
        "ok": report.get("ok", False),
        "mode": "simulation",
        "source": str(report_path),
        "candidates": report.get("candidates", []),
        "model_calls": 0,
        "note": "Re-read the immutable simulation result; no model or sandbox was used.",
    }


def grade_session(
    project_root: Path,
    session_id: str,
    *,
    expected: str | Path | None = None,
    scorer: str | Path | None = None,
    output: str | Path | None = None,
) -> dict:
    from examctl.errors import ExamError
    from examctl.policy import SESSION_ID_RE
    from examctl.session import ExamService

    if not SESSION_ID_RE.fullmatch(session_id):
        raise InvalidConfig("invalid session id")
    root = Path(project_root).resolve()
    session_dir = root / "answers" / session_id
    submission_path = session_dir / "submission.json"
    if not submission_path.is_file():
        raise NotFound(
            f"no sealed submission for session {session_id}",
            detail={"session_id": session_id, "path": str(submission_path)},
            remedy="Run `examctl run`/`submit` first; grading never reads an unsealed draft.",
        )
    frozen = session_dir / "frozen"
    try:
        submission = ExamService.verify_sealed_directory(session_dir, session_id)
    except (ExamError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ProductError(
            "SUBMISSION_TAMPERED", "cannot validate sealed submission", exit_code=8,
            remedy="Retain the original submission and verify its manifest.",
        ) from exc
    if not submission["ok"]:
        raise ProductError(
            "SUBMISSION_TAMPERED",
            "sealed submission failed hash verification; grading refused",
            exit_code=8,
            detail={"session_id": session_id, "verification": submission},
            remedy="Stop and preserve the evidence. Do not regrade or overwrite the frozen artifact.",
        )

    if scorer:
        scorer_path = Path(scorer)
        if not scorer_path.is_absolute():
            scorer_path = root / scorer_path
        if not scorer_path.is_file():
            raise NotFound(f"scorer not found: {scorer_path}")
        try:
            relative_scorer = scorer_path.resolve().relative_to(root)
        except ValueError as exc:
            raise InvalidConfig(
                "scorer must stay inside the project",
                remedy="Place custom scorers under scripts/ or answer-keys/ and pass their project-relative path.",
            ) from exc
        if relative_scorer.parts[0] not in {"scripts", "answer-keys"} or scorer_path.suffix.lower() != ".py":
            raise InvalidConfig(
                "scorer must be a Python file under scripts/ or answer-keys/",
                remedy="Use an existing domain scorer or add a reviewed scorer under scripts/.",
            )
        output_path = Path(output) if output else root / "reports" / "rc4" / f"{session_id}-grade.json"
        if not output_path.is_absolute():
            output_path = root / output_path
        output_path.parent.mkdir(parents=True, exist_ok=True)
        # Only publish a report produced by this invocation. Keep a prior grade on failure.
        with tempfile.TemporaryDirectory(dir=output_path.parent, prefix=".grade-") as tmp:
            fresh = Path(tmp) / "report.json"
            try:
                completed = subprocess.run(
                    [sys.executable, str(scorer_path), "--submission-dir", str(session_dir),
                     "--json-out", str(fresh)],
                    capture_output=True, timeout=300, check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise ProductError("GRADER_FAILED", "scorer timed out", exit_code=4) from exc
            try:
                grade = read_json(fresh)
            except (OSError, InvalidConfig, UnicodeError) as exc:
                raise ProductError(
                    "GRADER_FAILED", "scorer did not produce a fresh, readable JSON report",
                    exit_code=4, detail={"returncode": completed.returncode},
                    remedy="Check the scorer and --json-out. Any prior report was preserved.",
                ) from exc
            # The bundled ARC scorers use exit 1 for a reported negative verdict.
            verdict = isinstance(grade, dict) and (
                grade.get("valid") is False or grade.get("exact_match") is False
            )
            if not isinstance(grade, dict) or not grade or not (
                completed.returncode == 0 or (completed.returncode == 1 and verdict)
            ):
                raise ProductError(
                    "GRADER_FAILED", "scorer failed or returned an unexpected report",
                    exit_code=4, detail={"returncode": completed.returncode},
                    remedy="Check the scorer exit code and report format. Any prior report was preserved.",
                )
            fresh.replace(output_path)
        return {
            "ok": True,
            "mode": "real",
            "session_id": session_id,
            "submission_sha256": submission.get("submission_sha256"),
            "grader": str(scorer_path),
            "grader_exit_code": completed.returncode,
            "grade": grade,
            "report_path": str(output_path),
            "note": "Grader exit code is preserved; inspect the score report for pass/fail semantics.",
        }

    if not expected:
        raise InvalidConfig(
            "real grading needs --expected or --scorer",
            remedy="Use an existing scorer such as answer-keys/ARC-AGI-2-PUBLIC/score.py, or provide an expected JSON file.",
        )
    expected_path = Path(expected)
    if not expected_path.is_absolute():
        expected_path = root / expected_path
    answer_path = frozen / "answer.json"
    if not answer_path.is_file():
        raise NotFound(f"frozen answer.json not found for {session_id}")
    expected_value = read_json(expected_path)
    try:
        actual_value = json.loads(answer_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProductError("GRADER_FAILED", "frozen answer.json is invalid", detail={"session_id": session_id}) from exc
    passed = actual_value == expected_value
    result = {
        "ok": True,
        "mode": "real",
        "session_id": session_id,
        "submission_sha256": submission.get("submission_sha256"),
        "grade": {"score": 1 if passed else 0, "max_score": 1, "passed": passed, "comparison": "exact JSON"},
        "note": "Generic exact-JSON grading; use a domain scorer for partial credit.",
    }
    if output:
        output_path = Path(output)
        if not output_path.is_absolute():
            output_path = root / output_path
        atomic_write_json(output_path, result)
        result["report_path"] = str(output_path)
    return result
