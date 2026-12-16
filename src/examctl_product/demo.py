"""Zero-cost, fully simulated exam lifecycle.

No Docker, DSH, network, API key, or paid model is used. The simulation emits
real JSON/Markdown artifacts and exercises the same *shape* of draft/freeze/
grade/report/cleanup, but it is not evidence of sandbox security.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path

from .config import default_plan, load_plan, validate_plan
from .errors import InvalidConfig, ProductError
from .util import atomic_write_json, canonical_sha256, sha256_file, utcnow

TASK_README = """# RC4 built-in demo task

Read `data.csv` and write the sum of the `value` column to `answer.json`.

The answer must be a JSON object with one integer field named `sum`.
"""

TASK_DATA = "item,value\na,10\nb,20\nc,12\n"
EXPECTED_ANSWER = {"sum": 42}


def _event(events: list[dict], kind: str, candidate: str | None = None, **fields) -> None:
    item = {"ts": utcnow(), "kind": kind, "candidate": candidate}
    item.update(fields)
    events.append(item)


def _write_answer(path: Path, answer: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, answer)


def _freeze(candidate_dir: Path, draft_dir: Path, session_id: str, mode: str, reason: str | None) -> dict:
    candidate_dir.mkdir(parents=True, exist_ok=True)
    frozen = candidate_dir / "frozen"
    if frozen.exists():
        raise ProductError("SIMULATION_INVALID", f"frozen artifact already exists for {session_id}")
    frozen.mkdir(parents=True)
    files = []
    for source in sorted(p for p in draft_dir.rglob("*") if p.is_file()):
        relative = source.relative_to(draft_dir)
        destination = frozen / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        files.append(
            {
                "path": relative.as_posix(),
                "size": destination.stat().st_size,
                "sha256": sha256_file(destination),
            }
        )
    submission = {
        "schema": 1,
        "kind": "exam_submission",
        "authoritative": True,
        "session_id": session_id,
        "mode": mode,
        "reason": reason,
        "sealed_at": utcnow(),
        "file_count": len(files),
        "total_bytes": sum(item["size"] for item in files),
        "files": files,
        "simulation": True,
    }
    submission["submission_id"] = "sim-" + session_id
    submission["submission_sha256"] = canonical_sha256(submission)
    atomic_write_json(candidate_dir / "submission.json", submission)
    atomic_write_json(
        candidate_dir / "submission.sha256",
        {"submission_sha256": submission["submission_sha256"], "algorithm": "sha256"},
    )
    return submission


def _verify(candidate_dir: Path) -> dict:
    submission = json.loads((candidate_dir / "submission.json").read_text(encoding="utf-8"))
    problems = []
    if canonical_sha256(submission) != submission.get("submission_sha256"):
        problems.append("submission manifest hash mismatch")
    for item in submission.get("files", []):
        path = candidate_dir / "frozen" / item["path"]
        if not path.is_file():
            problems.append(f"missing: {item['path']}")
        elif sha256_file(path) != item["sha256"]:
            problems.append(f"hash mismatch: {item['path']}")
    return {"ok": not problems, "sealed": True, "checked": submission.get("file_count", 0), "problems": problems}


def _grade(candidate_dir: Path) -> dict:
    answer_path = candidate_dir / "frozen" / "answer.json"
    if not answer_path.is_file():
        return {"score": 0, "max_score": 1, "passed": False, "reason": "missing answer.json"}
    try:
        answer = json.loads(answer_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"score": 0, "max_score": 1, "passed": False, "reason": "invalid answer.json"}
    passed = answer == EXPECTED_ANSWER
    return {"score": 1 if passed else 0, "max_score": 1, "passed": passed, "reason": "exact match" if passed else "answer differs"}


def _report(output: Path, result: dict) -> None:
    lines = [
        "# RC4 零成本模拟考试报告",
        "",
        "> 本报告来自纯模拟流程。未创建真实沙箱、未启动 DSH、未调用模型、未使用 API Key。",
        "> 因此它验证产品流程与产物契约，**不是真实安全隔离验证**。",
        "",
        f"- 考试：{result['name']}",
        f"- 模式：simulation",
        f"- 考生数：{len(result['candidates'])}",
        f"- 模型调用：0",
        f"- 总干预次数：{len(result['interventions'])}",
        "",
        "| 考生 | 行为 | 封存模式 | 分数 | 复核 |",
        "|---|---|---|---:|---|",
    ]
    for candidate in result["candidates"]:
        lines.append(
            f"| {candidate['session_id']} | {candidate['behavior']} | {candidate['seal_mode']} | "
            f"{candidate['grade']['score']}/{candidate['grade']['max_score']} | {'PASS' if candidate['verify']['ok'] else 'FAIL'} |"
        )
    lines.extend(["", "## 干预记录", ""])
    if result["interventions"]:
        for item in result["interventions"]:
            lines.append(f"- {item['candidate']}: {item['kind']} — {item['reason']}")
    else:
        lines.append("- 无")
    lines.extend(
        [
            "",
            "## 产物",
            "",
            "- `report.json`：机器可读结果",
            "- `events.jsonl`：模拟监考事件",
            "- `interventions.jsonl`：人工/自动干预记录",
            "- `answers/<session>/frozen/`：模拟权威交卷",
            "- `answers/<session>/submission.json`：封存清单与哈希",
            "",
            "运行 `examctl demo --json` 可重新生成一场新的模拟考试。",
        ]
    )
    (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_demo(project_root: Path, *, config_path: str | None = None, output: str | None = None, keep_runtime: bool = False) -> dict:
    root = Path(project_root).resolve()
    if config_path:
        plan = load_plan(config_path, project_root=root)
        if plan["mode"] != "simulation":
            raise InvalidConfig("demo requires a simulation plan; real plans must use `examctl run`")
    else:
        plan = validate_plan(
            {
                **default_plan(name="rc4-demo", mode="simulation", candidate_count=2),
                "output_dir": "reports/rc4/demo-latest",
            },
            project_root=root,
        )
    if output:
        plan["output_dir"] = output
    output_path = Path(plan["output_dir"])
    if not output_path.is_absolute():
        output_path = root / output_path
    output_path = output_path.resolve()
    result_path = output_path / "report.json"
    if result_path.is_file():
        previous = json.loads(result_path.read_text(encoding="utf-8"))
        previous["already_completed"] = True
        return previous
    if output_path.exists() and any(output_path.iterdir()):
        raise ProductError(
            "OUTPUT_NOT_EMPTY",
            f"demo output already exists and is incomplete: {output_path}",
            exit_code=6,
            remedy="Choose a new --output directory. Existing files are never deleted automatically.",
        )

    runtime = output_path / "runtime"
    package = runtime / "package"
    package.mkdir(parents=True, exist_ok=True)
    (package / "README.md").write_text(TASK_README, encoding="utf-8")
    (package / "data.csv").write_text(TASK_DATA, encoding="utf-8")
    events: list[dict] = []
    interventions: list[dict] = []
    candidates_result = []

    _event(events, "EXAM_STARTED", mode="simulation", candidate_count=len(plan["candidates"]))
    _event(events, "PACKAGE_IMPORTED", files=2, destination="/workspace/task", simulation=True)
    for index, candidate in enumerate(plan["candidates"]):
        session_id = candidate["id"]
        behavior = candidate.get("simulated_behavior", "normal")
        candidate_runtime = runtime / "candidates" / session_id
        draft = candidate_runtime / "draft"
        draft.mkdir(parents=True, exist_ok=True)
        _event(events, "CANDIDATE_STARTED", session_id, behavior=behavior)
        _event(events, "DEADLINE_REMINDER", session_id, minutes_remaining=5, simulation=True)

        seal_mode = "candidate"
        reason = None
        if behavior == "normal":
            _write_answer(draft / "answer.json", EXPECTED_ANSWER)
            _event(events, "CANDIDATE_PROGRESS", session_id, action="write_answer")
            _event(events, "CANDIDATE_SUBMIT", session_id)
        elif behavior == "abnormal":
            _write_answer(draft / "answer.json", {"sum": 40})
            _event(events, "PROCTOR_ALERT", session_id, code="NET_EGRESS", severity="critical", simulation=True)
            intervention = {
                "ts": utcnow(),
                "candidate": session_id,
                "kind": "AUTO_CUT",
                "reason": "simulated confirmed network-egress rule; no real process was stopped",
            }
            interventions.append(intervention)
            _event(events, "AUTO_CUT", session_id, stopped=False, simulation=True)
            seal_mode = "operator"
            reason = "simulated proctor cut; operator sealed the available draft"
            _event(events, "OPERATOR_SEAL", session_id, reason=reason)
        else:
            _event(events, "CANDIDATE_STALLED", session_id, idle_seconds=plan["duration_minutes"] * 60, simulation=True)
            intervention = {
                "ts": utcnow(),
                "candidate": session_id,
                "kind": "DEADLINE_SEAL",
                "reason": "simulated stalled candidate; operator sealed an empty draft",
            }
            interventions.append(intervention)
            seal_mode = "operator"
            reason = "simulated stalled candidate at deadline"
            _event(events, "OPERATOR_SEAL", session_id, reason=reason)

        candidate_answer_dir = output_path / "answers" / session_id
        submission = _freeze(candidate_answer_dir, draft, session_id, seal_mode, reason)
        verification = _verify(candidate_answer_dir)
        grade = _grade(candidate_answer_dir)
        _event(events, "SUBMISSION_FROZEN", session_id, submission_sha256=submission["submission_sha256"], mode=seal_mode)
        _event(events, "GRADED", session_id, score=grade["score"], max_score=grade["max_score"])
        candidates_result.append(
            {
                "session_id": session_id,
                "behavior": behavior,
                "seal_mode": seal_mode,
                "submission_sha256": submission["submission_sha256"],
                "file_count": submission["file_count"],
                "verify": verification,
                "grade": grade,
            }
        )
        _event(events, "SANDBOX_DESTROYED", session_id, confirmed_gone=True, simulation=True)
        _event(events, "RESIDUE_VERIFIED", session_id, ok=True, simulation=True)

    result = {
        "ok": all(item["verify"]["ok"] for item in candidates_result),
        "name": plan["name"],
        "mode": "simulation",
        "real_sandbox": False,
        "security_validation": False,
        "model_calls": 0,
        "api_key_used": False,
        "candidate_count": len(candidates_result),
        "candidates": candidates_result,
        "interventions": interventions,
        "events": events,
        "output_dir": str(output_path),
        "report_path": str(output_path / "report.md"),
        "cleanup": {"runtime_removed": not keep_runtime, "authoritative_answers_preserved": True},
        "completed_at_utc": utcnow(),
        "note": "Pure simulation. This demonstrates product flow and artifact contracts, not real sandbox security.",
    }
    atomic_write_json(output_path / "report.json", result)
    atomic_write_json(output_path / "interventions.json", {"interventions": interventions})
    (output_path / "events.jsonl").write_text(
        "".join(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n" for item in events), encoding="utf-8"
    )
    (output_path / "interventions.jsonl").write_text(
        "".join(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n" for item in interventions), encoding="utf-8"
    )
    _report(output_path, result)
    if not keep_runtime:
        shutil.rmtree(runtime, ignore_errors=True)
    return result
