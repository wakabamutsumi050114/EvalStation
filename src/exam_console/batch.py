"""Whole-exam (batch) orchestration for the operator console.

Design rules
------------
* **No exam rule lives here.** Prepare / teardown / preflight are the existing,
  already-tested PowerShell scripts. This module only starts them as jobs and
  reads the files they already write (``state/batch/current.json``,
  ``state/sessions/*.json``, ``reports/proctor-flags-*.jsonl``, ...).
* **No shell string interpolation.** Every job is an argv list.
* A batch is "active" iff ``state/batch/current.json`` exists. While active the
  console refuses single-session writes (server.py) and the UI asks the operator
  to close the console (``handoff``) before the exam starts.
* Job logs live under ``state/logs/console-<kind>-<stamp>.log`` and survive the
  console process (prepare keeps running if the operator closes the console).
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path

SESSION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,40}$")
STEP_RE = re.compile(r"^==\s*(.+?)\s*==\s*$")
OK_RE = re.compile(r"^ {3}OK {2}(.+?)\s*$")
WARN_RE = re.compile(r"^ {3}!! {2}(.+?)\s*$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
SEVERITY_RANK = {"info": 0, "suspect": 1, "high": 2, "blocker": 3}

MAX_SESSIONS = 5
JOB_KEEP = 20
PORT_LO = 56299
PORT_HI = 56310


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _decode_line(raw: bytes) -> str:
    """Decode one log line.

    Windows PowerShell writes redirected stdout in the OEM code page (GBK on a
    Chinese Windows), while wsl.exe children write UTF-8. Try UTF-8 first, then
    GB18030; this keeps both readable instead of showing mojibake for one of them.
    """
    for encoding in ("utf-8", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _tail_text(path: Path, n: int) -> list[str]:
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    return [_decode_line(line) for line in raw.splitlines()[-n:]]


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _strip_ansi(line: str) -> str:
    return ANSI_RE.sub("", line)


def _parse_steps(lines: list[str]) -> list[dict]:
    """Turn the human log into step chips: ``== name ==`` + ``OK`` / ``!!``."""
    steps: list[dict] = []
    for line in lines:
        match = STEP_RE.match(line)
        if match:
            steps.append({"name": match.group(1), "status": "running", "detail": ""})
            continue
        if not steps:
            continue
        match = OK_RE.match(line)
        if match:
            steps[-1]["status"] = "ok"
            steps[-1]["detail"] = match.group(1)
            continue
        match = WARN_RE.match(line)
        if match:
            steps[-1]["status"] = "warn"
            steps[-1]["detail"] = match.group(1)
    return steps


class BatchError(Exception):
    """An error the HTTP layer can translate into ``{ok:false,error:{code,...}}``."""

    def __init__(self, status: int, code: str, message: str, detail: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = detail or {}


class _Job:
    def __init__(self, job_id: str, kind: str, script: str, log_path: Path) -> None:
        self.id = job_id
        self.kind = kind
        self.script = script
        self.log_path = log_path
        self.status = "running"
        self.exit_code: int | None = None
        self.error: str | None = None
        self.started_at = _iso_now()
        self.finished_at: str | None = None
        self._proc: subprocess.Popen | None = None

    def snapshot(self, *, lines: int = 200, with_steps: bool = True) -> dict:
        text = [_strip_ansi(x) for x in _tail_text(self.log_path, lines)]
        return {
            "id": self.id,
            "kind": self.kind,
            "script": self.script,
            "status": self.status,
            "exit_code": self.exit_code,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "lines": text,
            "steps": _parse_steps(text) if with_steps else [],
        }


class BatchService:
    def __init__(self, project_root: Path, *, answers_root: Path | None = None) -> None:
        self.root = Path(project_root).resolve()
        self.answers_root = Path(answers_root).resolve() if answers_root else (self.root / "answers")
        self.batch_file = self.root / "state" / "batch" / "current.json"
        self.handoff_file = self.root / "state" / "batch" / "handoff.json"
        self.log_dir = self.root / "state" / "logs"
        self.reports = self.root / "reports"
        self.jobs: "OrderedDict[str, _Job]" = OrderedDict()
        self._jobs_lock = threading.Lock()
        self._sys_cache: tuple[float, float | None] = (0.0, None)
        self._ps: str | None = None
        self._win_root: str | None = None

    # ------------------------------------------------------------- interop
    def _powershell(self) -> str | None:
        if self._ps is None:
            candidate = shutil.which("powershell.exe")
            if not candidate:
                fallback = Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
                if fallback.is_file():
                    candidate = str(fallback)
            self._ps = candidate
        return self._ps

    def _windows_root(self) -> str | None:
        if self._win_root is None:
            try:
                out = subprocess.run(
                    ["wslpath", "-w", str(self.root)],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if out.returncode == 0 and out.stdout.strip():
                    self._win_root = out.stdout.strip()
            except (OSError, subprocess.SubprocessError):
                pass
            if not self._win_root:
                match = re.match(r"^/mnt/([a-zA-Z])/(.*)$", str(self.root))
                if match:
                    self._win_root = match.group(1).upper() + ":\\" + match.group(2).replace("/", "\\")
        return self._win_root

    def _win_path(self, path: Path) -> str:
        win_root = self._windows_root()
        if not win_root:
            raise BatchError(503, "INTEROP_UNAVAILABLE", "cannot resolve a Windows path for this project")
        rel = path.resolve().relative_to(self.root).as_posix()
        return win_root.rstrip("\\") + "\\" + rel.replace("/", "\\")

    # --------------------------------------------------------------- state
    def active(self) -> bool:
        return self.batch_file.is_file()

    def _read_batch(self) -> dict | None:
        # The script rewrites current.json on every step; retry once so a poll
        # cannot land exactly on a half-written file.
        for attempt in range(2):
            try:
                return json.loads(self.batch_file.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return None
            except (OSError, json.JSONDecodeError):
                if attempt == 0:
                    time.sleep(0.05)
        return None

    def _session_record(self, session_id: str) -> dict:
        return _read_json(self.root / "state" / "sessions" / f"{session_id}.json") or {}

    def _flags(self, session_id: str) -> dict:
        path = self.reports / f"proctor-flags-{session_id}.jsonl"
        items = []
        for line in _tail_text(path, 200):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                items.append(obj)
        if not items:
            return {"count": 0, "max_severity": None, "last": None, "recent": []}
        last = items[-1]
        max_sev = None
        for item in items:
            sev = str(item.get("severity") or "")
            if max_sev is None or SEVERITY_RANK.get(sev, -1) > SEVERITY_RANK.get(max_sev, -1):
                max_sev = sev
        recent = []
        for item in items[-3:]:
            recent.append(
                {
                    "ts": item.get("ts"),
                    "code": item.get("code"),
                    "severity": item.get("severity"),
                    "note": str(item.get("note") or "")[:200],
                }
            )
        return {
            "count": len(items),
            "max_severity": max_sev,
            "last": {
                "ts": last.get("ts"),
                "code": last.get("code"),
                "severity": last.get("severity"),
                "note": str(last.get("note") or "")[:200],
            },
            "recent": recent,
        }

    def _last_audit(self, session_id: str) -> dict | None:
        path = self.root / "state" / "audit.jsonl"
        for line in reversed(_tail_text(path, 400)):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("session") == session_id:
                return {
                    "ts": event.get("ts"),
                    "action": event.get("action"),
                    "ok": event.get("ok"),
                }
        return None

    def _tick_last(self) -> str | None:
        lines = _tail_text(self.log_dir / "proctor-tick.out.log", 5)
        for line in reversed(lines):
            if line.strip():
                return line.strip()[:200]
        return None

    def _remaining(self, record: dict) -> int | None:
        try:
            created = datetime.fromisoformat(str(record.get("created_at")).replace("Z", "+00:00"))
            timeout = int(record.get("timeout_seconds") or 0)
            return max(0, int(created.timestamp() + timeout - time.time()))
        except (TypeError, ValueError):
            return None

    # ---------------------------------------------------------- OS queries
    def _alive_pids(self) -> set[int] | None:
        try:
            out = subprocess.run(
                ["tasklist.exe", "/FO", "CSV", "/NH"],
                capture_output=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        text = out.stdout.decode("utf-8", errors="replace")
        pids: set[int] = set()
        for row in csv.reader(io.StringIO(text)):
            if len(row) >= 2:
                try:
                    pids.add(int(row[1]))
                except ValueError:
                    continue
        return pids

    def _listening_ports(self) -> set[int] | None:
        try:
            out = subprocess.run(["netstat.exe", "-ano"], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return None
        text = out.stdout.decode("utf-8", errors="replace")
        ports: set[int] = set()
        for line in text.splitlines():
            if "LISTENING" not in line:
                continue
            match = re.search(r":(\d+)\s+\S+\s+LISTENING", line)
            if match:
                ports.add(int(match.group(1)))
        return ports

    def _sysinfo(self) -> dict:
        now = time.time()
        if now - self._sys_cache[0] > 30:
            free_mb = None
            ps = self._powershell()
            if ps:
                try:
                    out = subprocess.run(
                        [
                            ps,
                            "-NoProfile",
                            "-Command",
                            "(Get-Counter '\\Memory\\Available MBytes').CounterSamples[0].CookedValue",
                        ],
                        capture_output=True,
                        timeout=8,
                    )
                    lines = out.stdout.decode("utf-8", errors="replace").strip().splitlines()
                    if lines:
                        free_mb = float(lines[-1].replace(",", "").strip())
                except (OSError, subprocess.SubprocessError, ValueError):
                    free_mb = None
            self._sys_cache = (now, free_mb)
        return {
            "free_mb": self._sys_cache[1],
            "interop": bool(self._powershell() and self._windows_root()),
        }

    # --------------------------------------------------------------- jobs
    def _script_cmd(self, script: str, args: list[str]) -> list[str]:
        ps = self._powershell()
        if not ps:
            raise BatchError(503, "INTEROP_UNAVAILABLE", "powershell.exe is not reachable from WSL")
        return [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", self._win_path(self.root / "scripts" / script)] + args

    def _start_job(self, kind: str, script: str, cmd: list[str]) -> _Job:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        job_id = f"{kind}-{stamp}-{os.urandom(2).hex()}"
        log_path = self.log_dir / f"console-{job_id}.log"
        try:
            with open(log_path, "ab") as handle:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(self.root),
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except OSError as exc:
            raise BatchError(503, "JOB_START_FAILED", f"could not start {kind}: {exc}") from exc
        job = _Job(job_id, kind, script, log_path)
        job._proc = proc
        with self._jobs_lock:
            self.jobs[job_id] = job
            while len(self.jobs) > JOB_KEEP:
                self.jobs.popitem(last=False)
        threading.Thread(target=self._watch, args=(job,), daemon=True).start()
        return job

    def _watch(self, job: _Job) -> None:
        # Do NOT block on proc.wait(): the WSL interop process can stay alive
        # while the Windows children it started (proctor/candidate/tick) are
        # still running, so the prepare job would look "running" for the whole
        # exam. The scripts print a terminal marker on success; treat that as
        # done even if the interop process has not been reaped yet.
        marker = {"prepare": "BATCH PREPARED", "teardown": "TEARDOWN DONE."}.get(job.kind)
        while True:
            code = job._proc.poll() if job._proc else -1
            if code is not None:
                job.exit_code = code
                job.finished_at = _iso_now()
                job.status = "done" if code == 0 else "failed"
                if code != 0:
                    tail = _tail_text(job.log_path, 20)
                    job.error = next(
                        (line.strip() for line in reversed(tail) if line.strip()),
                        f"exit code {code}",
                    )
                return
            if marker:
                tail = _tail_text(job.log_path, 80)
                if any(marker in line for line in tail):
                    job.exit_code = 0
                    job.finished_at = _iso_now()
                    job.status = "done"
                    return
            time.sleep(1)

    def _recent_jobs(self, limit: int) -> list[_Job]:
        with self._jobs_lock:
            jobs = list(self.jobs.values())
        return jobs[-limit:][::-1]

    def job(self, job_id: str) -> dict:
        if not re.match(r"^[a-z]+-\d{8}-\d{6}-[0-9a-f]{4}$", job_id):
            raise BatchError(400, "INVALID_REQUEST", "invalid job id")
        with self._jobs_lock:
            job = self.jobs.get(job_id)
        if job is None:
            raise BatchError(404, "JOB_NOT_FOUND", f"job {job_id} is not in this console process")
        return {"ok": True, "job": job.snapshot()}

    # ------------------------------------------------------------- actions
    @staticmethod
    def _validate_sessions(raw) -> list[str]:
        if not isinstance(raw, list) or not (1 <= len(raw) <= MAX_SESSIONS):
            raise BatchError(400, "INVALID_REQUEST", f"sessions must be a list of 1..{MAX_SESSIONS} ids")
        ids: list[str] = []
        for item in raw:
            if not isinstance(item, str) or not SESSION_ID_RE.match(item):
                raise BatchError(400, "INVALID_REQUEST", f"invalid session id: {item!r}")
            if item in ids:
                raise BatchError(400, "INVALID_REQUEST", f"duplicate session id: {item}")
            ids.append(item)
        return ids

    def _validate_package(self, raw) -> tuple[str, str]:
        name = str(raw or "packages/proctor-run-2026").strip().replace("\\", "/")
        while name.startswith("./"):
            name = name[2:]
        if name.startswith("packages/"):
            name = name[len("packages/"):]
        if not name or name.startswith("/") or ".." in name.split("/"):
            raise BatchError(400, "INVALID_REQUEST", f"invalid package path: {raw!r}")
        packages_root = (self.root / "packages").resolve()
        path = (packages_root / name).resolve()
        if not str(path).startswith(str(packages_root) + os.sep):
            raise BatchError(400, "INVALID_REQUEST", "package escapes packages/")
        if not path.exists():
            raise BatchError(404, "PACKAGE_NOT_FOUND", f"package not found: packages/{name}")
        return name, "packages\\" + name.replace("/", "\\")

    def prepare(self, body: dict) -> dict:
        if self.active():
            raise BatchError(409, "BATCH_EXISTS", "a batch is already prepared; tear it down first")
        ids = self._validate_sessions(body.get("sessions"))
        for session_id in ids:
            if (self.root / "state" / "sessions" / f"{session_id}.json").exists():
                raise BatchError(
                    409,
                    "SESSION_EXISTS",
                    f"session id {session_id!r} was already used; ids must be fresh",
                )
        _, package_arg = self._validate_package(body.get("package"))
        auto_cut = body.get("auto_cut", True)
        if not isinstance(auto_cut, bool):
            raise BatchError(400, "INVALID_REQUEST", "auto_cut must be a boolean")
        try:
            base_port = int(body.get("base_port", PORT_LO))
            proctor_port = int(body.get("proctor_port", PORT_HI))
        except (TypeError, ValueError):
            raise BatchError(400, "INVALID_REQUEST", "base_port / proctor_port must be integers")
        if base_port < 1024 or base_port > 65000:
            raise BatchError(400, "INVALID_REQUEST", "base_port out of range")
        if proctor_port in range(base_port, base_port + len(ids)):
            raise BatchError(400, "INVALID_REQUEST", "proctor_port collides with a candidate port")
        args = [
            "-Action", "prepare",
            "-Sessions", ",".join(ids),
            "-Package", package_arg,
            "-BasePort", str(base_port),
            "-ProctorPort", str(proctor_port),
        ]
        if auto_cut:
            args.append("-AutoCut")
        args.append("-KeepConsole")
        job = self._start_job("prepare", "exam-batch.ps1", self._script_cmd("exam-batch.ps1", args))
        return {"ok": True, "job_id": job.id, "job": job.snapshot()}

    def teardown(self, body: dict) -> dict:
        if not self.active():
            raise BatchError(409, "NO_BATCH", "no prepared batch to tear down")
        if body.get("confirm") != "TEARDOWN":
            raise BatchError(400, "CONFIRM_REQUIRED", 'type "TEARDOWN" to confirm')
        args = ["-Action", "teardown", "-KeepConsole"]
        job = self._start_job("teardown", "exam-batch.ps1", self._script_cmd("exam-batch.ps1", args))
        return {"ok": True, "job_id": job.id, "job": job.snapshot()}

    def preflight(self) -> dict:
        if self.active():
            raise BatchError(409, "BATCH_EXISTS", "preflight must run before a batch is prepared")
        args = ["-SkipModelCheck"]
        job = self._start_job("preflight", "preflight-exam.ps1", self._script_cmd("preflight-exam.ps1", args))
        return {"ok": True, "job_id": job.id, "job": job.snapshot()}

    def handoff(self) -> dict:
        if not self.active():
            raise BatchError(409, "NO_BATCH", "no prepared batch to start")
        marker = {"at": _iso_now(), "pid": os.getpid()}
        self.handoff_file.parent.mkdir(parents=True, exist_ok=True)
        self.handoff_file.write_text(json.dumps(marker, ensure_ascii=False), encoding="utf-8")
        timer = threading.Timer(1.2, self._stop_console)
        timer.daemon = True
        timer.start()
        return {"ok": True, "stopping": True, "at": marker["at"]}

    def _stop_console(self) -> None:
        try:
            os.kill(os.getpid(), signal.SIGTERM)
        except OSError:
            pass

    # ------------------------------------------------------------ snapshot
    def _candidate(self, entry: dict, alive: set[int] | None, ports: set[int] | None) -> dict:
        session_id = str(entry.get("id") or "")
        record = self._session_record(session_id)
        candidate_pid = int(entry.get("candidate_pid") or 0)
        browser_pid = int(entry.get("browser_pid") or 0)
        port = int(entry.get("port") or 0)
        flags = self._flags(session_id)
        return {
            "id": session_id,
            "sandbox": entry.get("sandbox"),
            "port": port,
            "candidate_pid": candidate_pid,
            "candidate_alive": None if alive is None else (candidate_pid in alive if candidate_pid else False),
            "browser_pid": browser_pid,
            "browser_alive": None if alive is None else (browser_pid in alive if browser_pid else False),
            "port_listening": None if ports is None else (port in ports if port else False),
            "status": record.get("status"),
            "created_at": record.get("created_at"),
            "timeout_seconds": record.get("timeout_seconds"),
            "remaining_seconds": self._remaining(record),
            "exec_calls": record.get("exec_calls"),
            "flags": flags,
            "last_audit": self._last_audit(session_id),
        }

    def _batch_view(self, batch: dict) -> dict:
        entries = batch.get("sessions") or []
        if isinstance(entries, dict):
            entries = [entries]
        alive = self._alive_pids()
        ports = self._listening_ports()
        candidates = [self._candidate(entry, alive, ports) for entry in entries]
        pids = set()
        for entry in entries:
            for key in ("candidate_pid", "browser_pid"):
                value = int(entry.get(key) or 0)
                if value:
                    pids.add(value)
        proctor_pid = int(batch.get("proctor_pid") or 0)
        proctor_browser_pid = int(batch.get("proctor_browser_pid") or 0)
        tick_pid = int(batch.get("tick_pid") or 0)
        if proctor_pid:
            pids.add(proctor_pid)
        if proctor_browser_pid:
            pids.add(proctor_browser_pid)
        if tick_pid:
            pids.add(tick_pid)
        monitors = []
        for pid in batch.get("monitor_pids") or []:
            try:
                value = int(pid)
            except (TypeError, ValueError):
                continue
            monitors.append({"pid": value, "alive": None if alive is None else value in alive})
        last_flag = None
        for candidate in candidates:
            last = candidate["flags"]["last"]
            if last and (last_flag is None or str(last.get("ts") or "") > str(last_flag.get("ts") or "")):
                last_flag = dict(last, session=candidate["id"])
        return {
            "started_at": batch.get("started_at"),
            "package": batch.get("package"),
            "auto_cut": batch.get("auto_cut"),
            "base_port": batch.get("base_port"),
            "proctor_port": batch.get("proctor_port"),
            "handoff_at": (_read_json(self.handoff_file) or {}).get("at"),
            "sessions": candidates,
            "proctor": {
                "pid": proctor_pid,
                "alive": None if alive is None else (proctor_pid in alive if proctor_pid else False),
                "tick_pid": tick_pid,
                "tick_alive": None if alive is None else (tick_pid in alive if tick_pid else False),
                "tick_last": self._tick_last(),
                "last_flag": last_flag,
                "monitors": monitors,
            },
        }

    def snapshot(self) -> dict:
        base: dict = {
            "ok": True,
            "active": self.active(),
            "batch": None,
            "batch_error": None,
            "sys": self._sysinfo(),
            "jobs": [job.snapshot(lines=30, with_steps=False) for job in self._recent_jobs(3)],
            "postcheck": None,
        }
        batch = self._read_batch()
        if batch is None:
            if self.active():
                base["batch_error"] = "state/batch/current.json exists but is not valid JSON"
            base["postcheck"] = self.postcheck()
            return base
        base["batch"] = self._batch_view(batch)
        return base

    # ----------------------------------------------------------- postcheck
    def postcheck(self) -> dict:
        def count_dirs(path: Path) -> int:
            try:
                return sum(1 for child in path.iterdir() if child.is_dir())
            except OSError:
                return -1

        ports = self._listening_ports()
        ports_in_use = [] if ports is None else sorted(p for p in ports if PORT_LO <= p <= PORT_HI)
        policy = _read_json(self.root / "config" / "exam-policy.json") or {}
        evidence = []
        evidence_root = self.reports / "evidence"
        try:
            dirs = sorted(
                (p for p in evidence_root.glob("batch-*") if p.is_dir()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:3]
        except OSError:
            dirs = []
        for path in dirs:
            try:
                files = sum(1 for child in path.rglob("*") if child.is_file())
            except OSError:
                files = -1
            evidence.append(
                {
                    "name": path.name,
                    "files": files,
                    "mtime": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds"),
                }
            )
        return {
            "ok": True,
            "active": self.active(),
            "answers_dirs": count_dirs(self.answers_root),
            "candidates_dirs": count_dirs(self.root / "state" / "candidates"),
            "ports_in_use": ports_in_use,
            "ports_known": ports is not None,
            "log_full_argv": bool(policy.get("log_full_argv")),
            "require_disk_quota": bool(policy.get("require_disk_quota")),
            "handoff_at": (_read_json(self.handoff_file) or {}).get("at"),
            "evidence": evidence,
        }
