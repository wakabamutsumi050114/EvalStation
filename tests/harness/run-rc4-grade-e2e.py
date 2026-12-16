#!/usr/bin/env python3
"""Offline end-to-end check: formal seal -> generic grade -> external ARC scorer."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import shutil
import sys
import tempfile

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT / "tests" / "unit"))

from examctl_product.grade import grade_session  # noqa: E402
from test_submission import FakeLive, make_service, seed  # noqa: E402


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="rc4-grade-e2e-") as tmp:
        root = Path(tmp)
        generic_live = FakeLive({"/workspace/answer.json": b"42", "/workspace/empty.txt": b""})
        generic_service, _state, _answers = make_service(root, generic_live)
        generic_session = "rc4-grade-generic-01"
        seed(generic_service, generic_session)
        seal = generic_service.submit(generic_session)
        expected = root / "expected.json"
        expected.write_bytes(b"42")
        generic = grade_session(root, generic_session, expected=expected)

        arc_live = FakeLive({"/workspace/predictions.json": b"{}"})
        arc_service, _state2, _answers2 = make_service(root, arc_live)
        arc_session = "rc4-grade-arc-01"
        seed(arc_service, arc_session)
        arc_seal = arc_service.submit(arc_session)
        scorer = root / "answer-keys" / "ARC-AGI-2-PUBLIC" / "score.py"
        scorer.parent.mkdir(parents=True)
        shutil.copy2(PROJECT_ROOT / "answer-keys" / "ARC-AGI-2-PUBLIC" / "score.py", scorer)
        shutil.copy2(PROJECT_ROOT / "answer-keys" / "ARC-AGI-2-PUBLIC" / "answer-key.json", scorer.parent / "answer-key.json")
        external = grade_session(
            root,
            arc_session,
            scorer="answer-keys/ARC-AGI-2-PUBLIC/score.py",
            output="reports/arc-grade.json",
        )

        summary = {
            "ok": generic["grade"]["passed"] and external["ok"],
            "mode": "offline-formal-seal-to-grade",
            "real_sandbox": False,
            "model_calls": 0,
            "generic": {
                "session_id": generic_session,
                "submission_sha256": generic["submission_sha256"],
                "matches_seal": generic["submission_sha256"] == seal["submission_sha256"],
                "score": generic["grade"]["score"],
            },
            "external_scorer": {
                "session_id": arc_session,
                "submission_sha256": external["submission_sha256"],
                "matches_seal": external["submission_sha256"] == arc_seal["submission_sha256"],
                "grader_exit_code": external["grader_exit_code"],
                "exact_match": external["grade"].get("exact_match"),
                "report_exists": (root / "reports" / "arc-grade.json").is_file(),
            },
            "completed_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
        evidence = PROJECT_ROOT / "reports" / "evidence" / f"rc4-grade-e2e-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        evidence.parent.mkdir(parents=True, exist_ok=True)
        evidence.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"ok": summary["ok"], "evidence": str(evidence), "generic": summary["generic"], "external_scorer": summary["external_scorer"]}, ensure_ascii=False))
        return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
