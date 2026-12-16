"""Real-exam run journal, deadline watch, recovery, and stop orchestration.

Candidate/sandbox lifecycle work is delegated to the existing exam-batch and
examctl scripts. This module adds the missing product contract: one lock, one
journal, explicit execute gates, deadline reminders, and recovery guidance.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import time
from pathlib import Path

from .config import validate_plan
from .demo import run_demo
from .errors import ConfirmationRequired, InvalidConfig, NotFound, ProductError
from .hostops import run_script
from .resources import assess
from .util import atomic_write_json, exclusive_lock, parse_time, read_json, utcnow

RUN_ROOT = Path("state") / "rc4"
RUN_LOCK = RUN_ROOT / "run.lock"


def _run_dir(root: Path) -> Path:
    return root / RUN_ROOT / "runs"


def _journal_path(root: Path, run_id: str) -> Path:
    return _run_dir(root) / f"{run_id}.json"


def _load_journal(root: Path, run_id: str | None = None) -> dict:
    directory = _run_dir(root)
    if run_id:
        path = directory / f"{run_id}.json"
        if not path.is_file():
            raise NotFound(f"run not found: {run_id}", remedy="Run `examctl status` to list known runs.")
        return read_json(path)
    paths = sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not paths:
        raise NotFound("no RC4 run journal found", remedy="Run `examctl demo` or `examctl run --config <plan>` first.")
    return read_json(paths[0])


def _save_journal(root: Path, journal: dict) -> None:
    journal["updated_at"] = utcnow()
    atomic_write_json(_journal_path(root, journal["run_id"]), journal)


def _batch_command(plan: dict, *, no_browser: bool, start_ai_proctor: bool) -> list[str]:
    sessions = ",".join(item["id"] for item in plan["candidates"])
    args = [
        "-Action",
        "prepare",
        "-Sessions",
        sessions,
        "-Package",
        plan["package"],
        "-BasePort",
        str(plan["base_port"]),
        "-CandidateCredentialRef",
        plan["candidates"][0]["credential_ref"],
        "-ProctorCredentialRef",
        plan["proctor"].get("credential_ref") or "PROCTOR_API_KEY",
        "-Json",
    ]
    if plan["candidates"][0].get("model"):
        args.extend(["-CandidateModel", plan["candidates"][0]["model"]])
    if plan["proctor"].get("auto_cut"):
        args.append("-AutoCut")
    if not plan["proctor"].get("enabled"):
        args.append("-NoProctor")
    if no_browser:
        args.append("-NoBrowser")
    if not start_ai_proctor:
        args.append("-SkipPrompt")
    return args


def run_plan(
    project_root: Path,
    plan: dict,
    *,
    execute: bool = False,
    no_browser: bool = False,
    start_ai_proctor: bool = False,
) -> dict:
    root = Path(project_root).resolve()
    plan = validate_plan(plan, project_root=root)
    if plan["mode"] == "real":
        refs = {item.get("credential_ref") for item in plan["candidates"]}
        models = {item.get("model") for item in plan["candidates"]}
        if len(refs) != 1 or len(models) != 1:
            raise InvalidConfig(
                "one RC4 batch currently supports one credential ref and one model; split heterogeneous candidates into separate plans",
                remedy="Generate one plan per provider/model group. Per-candidate ids, ports, and behavior remain configurable.",
            )
    if plan["mode"] == "simulation":
        return run_demo(root, output=plan["output_dir"])
    if not execute:
        return {
            "ok": True,
            "dry_run": True,
            "name": plan["name"],
            "mode": "real",
            "command": ["powershell", "-File", "scripts/exam-batch.ps1", *_batch_command(plan, no_browser=no_browser, start_ai_proctor=start_ai_proctor)],
            "resource_assessment": assess(plan),
            "paid_model_calls_started": False,
            "note": "Dry-run only. Pass --execute to create real sandboxes and candidate DSH sessions.",
        }

    lock_path = root / RUN_LOCK
    with exclusive_lock(lock_path, owner=f"run:{plan['name']}"):
        run_id = f"{plan['name']}-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"
        journal = {
            "schema": 1,
            "run_id": run_id,
            "name": plan["name"],
            "mode": "real",
            "status": "preparing",
            "created_at": utcnow(),
            "started_at": utcnow(),
            "deadline": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=plan["duration_minutes"])).isoformat(),
            "duration_minutes": plan["duration_minutes"],
            "plan": plan,
            "candidates": [],
            "interventions": [],
            "steps": [],
            "paid_model_calls_started": bool(start_ai_proctor),
        }
        _save_journal(root, journal)
        completed = run_script(root, "exam-batch.ps1", *_batch_command(plan, no_browser=no_browser, start_ai_proctor=start_ai_proctor), timeout=1200)
        journal["steps"].append(
            {
                "name": "batch_prepare",
                "returncode": completed.returncode,
                "stdout_tail": completed.stdout[-2000:],
                "stderr_tail": completed.stderr[-2000:],
            }
        )
        batch_job_path = root / "state" / "batch" / "job.json"
        if batch_job_path.is_file():
            journal["batch_job"] = read_json(batch_job_path)
            journal["candidates"] = journal["batch_job"].get("sessions", [])
        if completed.returncode != 0:
            journal["status"] = "failed"
            _save_journal(root, journal)
            raise ProductError(
                "RUN_PREPARE_FAILED",
                "real exam preparation failed; inspect the run journal and batch job",
                exit_code=4,
                detail={"run_id": run_id, "journal": str(_journal_path(root, run_id)), "returncode": completed.returncode},
                remedy="Run `examctl recover --run-id " + run_id + "` before retrying. Do not reuse session ids blindly.",
            )
        journal["status"] = "running"
        _save_journal(root, journal)
        return {
            "ok": True,
            "run_id": run_id,
            "status": journal["status"],
            "deadline": journal["deadline"],
            "candidates": journal["candidates"],
            "journal": str(_journal_path(root, run_id)),
            "paid_model_calls_started": bool(start_ai_proctor),
            "next": [f"examctl watch --run-id {run_id}", f"examctl status --run-id {run_id}"],
        }


def status_run(project_root: Path, *, run_id: str | None = None) -> dict:
    root = Path(project_root).resolve()
    journal = _load_journal(root, run_id)
    batch_path = root / "state" / "batch" / "job.json"
    if batch_path.is_file():
        batch = read_json(batch_path)
        journal["batch_job"] = batch
        journal["candidates"] = batch.get("sessions", journal.get("candidates", []))
    for candidate in journal.get("candidates", []):
        session_id = candidate.get("id") or candidate.get("session_id")
        submission = root / "answers" / str(session_id) / "submission.json"
        candidate["submission_present"] = submission.is_file()
        session_record = root / "state" / "sessions" / f"{session_id}.json"
        if session_record.is_file():
            with contextlib.suppress(Exception):
                record = read_json(session_record)
                candidate["session_status"] = record.get("status")
                candidate["sandbox_id"] = record.get("sandbox_id")
    return journal


def _append_intervention(root: Path, journal: dict, candidate: str, kind: str, reason: str) -> None:
    item = {"ts": utcnow(), "candidate": candidate, "kind": kind, "reason": reason}
    journal.setdefault("interventions", []).append(item)
    _save_journal(root, journal)
    path = _run_dir(root) / f"{journal['run_id']}.interventions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n")


def watch_run(project_root: Path, *, run_id: str, interval_seconds: int = 20, once: bool = False) -> dict:
    root = Path(project_root).resolve()
    journal = _load_journal(root, run_id)
    if journal.get("mode") != "real":
        raise InvalidConfig("watch is only available for real runs")
    lock_path = root / RUN_ROOT / f"watch-{run_id}.lock"
    reminders = set()
    with exclusive_lock(lock_path, owner=f"watch:{run_id}"):
        while True:
            journal = _load_journal(root, run_id)
            now = dt.datetime.now(dt.timezone.utc)
            deadline = parse_time(journal["deadline"])
            minutes_left = max(0.0, (deadline - now).total_seconds() / 60.0)
            for candidate in journal.get("candidates", []):
                session_id = candidate.get("id") or candidate.get("session_id")
                submission = root / "answers" / str(session_id) / "submission.json"
                if submission.is_file():
                    continue
                for threshold in sorted(journal.get("plan", {}).get("reminders_minutes", [30, 10, 5]), reverse=True):
                    key = f"{session_id}:{threshold}"
                    if minutes_left <= threshold and key not in reminders:
                        reminders.add(key)
                        _append_intervention(root, journal, session_id, "DEADLINE_REMINDER", f"{threshold} minute(s) remaining; no sealed submission")
            if once:
                return {"ok": True, "run_id": run_id, "minutes_remaining": round(minutes_left, 2), "interventions": journal.get("interventions", [])}
            if now >= deadline:
                _append_intervention(root, journal, "*", "DEADLINE_REACHED", "deadline reached; unsubmitted work will be sealed by teardown")
                stop = stop_run(root, run_id=run_id, execute=True, reason="RC4 deadline reached")
                return {"ok": stop["ok"], "run_id": run_id, "deadline_action": stop, "interventions": journal.get("interventions", [])}
            time.sleep(max(1, interval_seconds))


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def recover_run(project_root: Path, *, run_id: str | None = None, clear_stale_lock: bool = False, apply: bool = False) -> dict:
    root = Path(project_root).resolve()
    journal = _load_journal(root, run_id)
    actions = []
    lock_path = root / RUN_LOCK
    if lock_path.is_file():
        try:
            lock = json.loads(lock_path.read_text(encoding="utf-8"))
            alive = _pid_alive(int(lock.get("pid", 0)))
        except Exception:
            lock = {}
            alive = True
        if alive:
            actions.append({"action": "wait", "reason": "run lock owner may still be active", "lock": str(lock_path)})
        elif clear_stale_lock:
            lock_path.unlink(missing_ok=True)
            actions.append({"action": "stale_lock_removed", "lock": str(lock_path)})
        else:
            actions.append({"action": "clear_stale_lock", "reason": "lock owner is not alive", "lock": str(lock_path)})
    for candidate in journal.get("candidates", []):
        session_id = candidate.get("id") or candidate.get("session_id")
        record_path = root / "state" / "sessions" / f"{session_id}.json"
        submission_path = root / "answers" / session_id / "submission.json"
        if submission_path.is_file():
            actions.append({"action": "grade", "session_id": session_id, "reason": "sealed submission exists"})
        elif record_path.is_file():
            actions.append({"action": "seal_then_destroy", "session_id": session_id, "reason": "session exists without sealed submission"})
        else:
            actions.append({"action": "inspect_batch_job", "session_id": session_id, "reason": "neither session record nor sealed submission exists"})
    if apply:
        journal["recovery"] = {"at": utcnow(), "actions": actions}
        if journal.get("status") == "preparing":
            journal["status"] = "recoverable"
        _save_journal(root, journal)
    return {
        "ok": True,
        "run_id": journal["run_id"],
        "applied": apply,
        "actions": actions,
        "journal": str(_journal_path(root, journal["run_id"])),
        "note": "Recovery reconciles evidence and records guidance; it never recreates a sandbox or repeats a paid model call automatically.",
    }


def stop_run(project_root: Path, *, run_id: str | None = None, execute: bool = False, reason: str | None = None) -> dict:
    root = Path(project_root).resolve()
    journal = _load_journal(root, run_id)
    if not execute:
        return {
            "ok": True,
            "dry_run": True,
            "run_id": journal["run_id"],
            "command": ["powershell", "-File", "scripts/exam-batch.ps1", "-Action", "teardown", "-Json"],
            "note": "Dry-run only. Pass --execute to seal, verify, destroy, archive, and clean the real batch.",
        }
    if not reason:
        raise ConfirmationRequired("stop --execute requires --reason so the intervention is audited", remedy="Pass --reason with the operational reason.")
    lock_path = root / RUN_LOCK
    with exclusive_lock(lock_path, owner=f"stop:{journal['run_id']}"):
        completed = run_script(root, "exam-batch.ps1", "-Action", "teardown", "-Json", timeout=1800)
        journal["stop"] = {
            "at": utcnow(),
            "reason": reason,
            "returncode": completed.returncode,
            "stdout_tail": completed.stdout[-2000:],
            "stderr_tail": completed.stderr[-2000:],
        }
        journal["status"] = "stopped" if completed.returncode == 0 else "stop_failed"
        _save_journal(root, journal)
        if completed.returncode != 0:
            raise ProductError(
                "STOP_FAILED",
                "teardown failed; answers were preserved where verification failed",
                exit_code=4,
                detail={"run_id": journal["run_id"], "returncode": completed.returncode},
                remedy="Inspect state/batch/job.json and the run journal. Fix the failed step, then rerun `examctl recover`.",
            )
        return {"ok": True, "run_id": journal["run_id"], "status": "stopped", "journal": str(_journal_path(root, journal["run_id"]))}


def stop_services(project_root: Path, *, execute: bool = False) -> dict:
    root = Path(project_root).resolve()
    if not execute:
        return {
            "ok": True,
            "dry_run": True,
            "commands": [
                ["powershell", "-File", "scripts/run-console.ps1", "-Stop"],
                ["bash", "scripts/stop-server.sh"],
            ],
            "note": "Dry-run only. Pass --execute to stop the operator console and OpenSandbox server.",
        }
    results = []
    console = run_script(root, "run-console.ps1", "-Stop", timeout=60)
    results.append({"service": "console", "returncode": console.returncode})
    server_script = root / "scripts" / "stop-server.sh"
    if server_script.is_file():
        server = run_script(root, "stop-server.sh", timeout=60)
        results.append({"service": "server", "returncode": server.returncode})
    else:
        results.append({"service": "server", "returncode": 0, "skipped": "stop-server.sh not present"})
    return {"ok": all(item["returncode"] == 0 for item in results), "services": results}
