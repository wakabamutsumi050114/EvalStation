"""Console API handlers.

Design rule: this module contains **no exam judgement logic**. Every handler is
either
  * a straight pass-through to ``examctl.ExamService`` (the same code the CLI
    calls, so a policy/budget/destroy-gate change applies to the console
    automatically), or
  * a refusal, performed before anything is touched.

The only thing this module owns is request-shape validation (types, lengths,
path fencing for the two static file endpoints) and HTTP error mapping.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from examctl.cli import build_service, run_selftest
from examctl.errors import ExamError, InvalidRequest, PolicyViolation, SessionNotFound

from .batch import BatchError, BatchService

SESSION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,40}$")
PACKAGE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
PACKAGE_SUFFIXES = (".zip", ".tar", ".gz", ".tgz")
MAX_COMMAND_CHARS = 8192


# --------------------------------------------------------------------- errors
class ApiError(Exception):
    """An HTTP-level failure that is not an examctl error."""

    def __init__(self, status: int, code: str, message: str, detail: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = detail or {}

    def to_json(self) -> dict:
        return {"code": self.code, "message": self.message, "detail": self.detail}


# ------------------------------------------------------------------- request
@dataclass(frozen=True)
class RawResponse:
    """A non-JSON response (answer-sheet download)."""

    data: bytes
    content_type: str
    headers: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    query: dict[str, list[str]]
    body: bytes
    headers: dict[str, str]
    params: dict[str, str] = field(default_factory=dict)

    # -- body / query helpers ------------------------------------------------
    def json(self) -> dict:
        if not self.body:
            return {}
        try:
            data = json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(400, "INVALID_REQUEST", f"request body is not valid JSON: {exc}")
        if not isinstance(data, dict):
            raise ApiError(400, "INVALID_REQUEST", "request body must be a JSON object")
        return data

    def q(self, name: str, default: str | None = None) -> str | None:
        values = self.query.get(name) or []
        return values[0] if values else default


# --------------------------------------------------------------- validation
def _want_str(body: dict, key: str, *, default: str | None = None, max_len: int = 4096) -> str | None:
    if key not in body or body[key] is None:
        return default
    value = body[key]
    if not isinstance(value, str):
        raise ApiError(400, "INVALID_REQUEST", f"{key} must be a string")
    if len(value) > max_len:
        raise ApiError(400, "INVALID_REQUEST", f"{key} is longer than {max_len} characters")
    return value


def _want_bool(body: dict, key: str, *, default: bool = False) -> bool:
    value = body.get(key, default)
    if not isinstance(value, bool):
        raise ApiError(400, "INVALID_REQUEST", f"{key} must be a boolean")
    return value


def _want_int(body: dict, key: str, *, default: int | None = None, lo: int, hi: int) -> int | None:
    value = body.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(400, "INVALID_REQUEST", f"{key} must be an integer")
    if not lo <= value <= hi:
        raise ApiError(400, "INVALID_REQUEST", f"{key} must be between {lo} and {hi}")
    return value


def _safe_rel(rel: str, *, what: str = "path") -> str:
    """Reject traversal/absolute/backslash forms *before* touching the filesystem."""
    if not isinstance(rel, str) or not rel:
        raise ApiError(400, "INVALID_REQUEST", f"{what} must be a non-empty string")
    if "\x00" in rel or "\\" in rel:
        raise ApiError(400, "INVALID_REQUEST", f"{what} must not contain NUL or backslashes")
    parts = rel.split("/")
    if rel.startswith("/") or any(p in ("", ".", "..") for p in parts):
        raise ApiError(403, "POLICY_VIOLATION", f"{what} is not a clean relative path: {rel!r}")
    return rel


# ------------------------------------------------------------------ the API
class ConsoleApi:
    """One instance per console process; handlers are called from server threads."""

    def __init__(
        self,
        *,
        port: int,
        policy_path: str | None = None,
        state_dir: str | None = None,
        answers_dir: str | None = None,
        domain: str | None = None,
        protocol: str = "http",
    ) -> None:
        self.port = port
        self.service = build_service(
            policy_path=policy_path,
            state_dir=state_dir,
            answers_dir=answers_dir,
            domain=domain,
            protocol=protocol,
        )
        self.project_root = self.service.project_root
        self.batch = BatchService(self.project_root, answers_root=self.service.answers_root)

    # ------------------------------------------------------------- utilities
    def _host_root(self, kind: str) -> Path:
        configured = self.service.policy.host_roots.get(kind)
        if not configured:
            raise ApiError(403, "POLICY_VIOLATION", f"policy has no host_roots.{kind}")
        if kind == "answers":
            return self.service.answers_root
        return (self.project_root / configured).resolve()

    def _sid(self, req: Request) -> str:
        """Validate the session id from the URL *before* it reaches the store.

        The route captures one path segment and then percent-decodes it, so a
        request like /api/sessions/%2e%2e%2faudit would otherwise hand
        "../audit" to SessionStore.path_for() and let a caller read a .json file
        outside state/sessions/. The store itself does not validate ids (the CLI
        validates them via policy before every call), so the console must.
        """
        raw = req.params.get("id") or ""
        if not SESSION_ID_RE.match(raw):
            raise ApiError(
                400,
                "INVALID_REQUEST",
                "invalid session id in the URL (must match ^[a-z0-9][a-z0-9-]{2,40}$)",
                detail={"session_id": raw[:80]},
            )
        return raw

    def _answer_summary(self, session_id: str) -> dict:
        manifest_path = self._host_root("answers") / session_id / "manifest.json"
        if not manifest_path.is_file():
            return {"exported": False, "file_count": 0}
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return {"exported": True, "file_count": 0, "error": f"{type(exc).__name__}: {exc}"}
        return {
            "exported": True,
            "file_count": int(manifest.get("file_count") or 0),
            "bytes": int(manifest.get("total_bytes") or 0),
            "complete": bool(manifest.get("complete")),
            "exported_at": manifest.get("exported_at"),
        }

    def _audit_events(
        self, limit: int, session_id: str | None = None, tail_only: bool = True
    ) -> tuple[list[dict], int, int]:
        """Return (events to show, number matching the filter, number in the file)."""
        path = Path(self.service.audit.path)
        if not path.is_file():
            return [], 0, 0
        picked: list[dict] = []
        total_all = 0
        matched = 0
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict):
                    continue
                total_all += 1
                if session_id and record.get("session") != session_id:
                    continue
                matched += 1
                picked.append(record)
        if tail_only:
            picked = picked[-limit:]
        return picked, matched, total_all

    def _session_audit(self, session_id: str, limit: int = 100) -> list[dict]:
        events, _, _ = self._audit_events(limit, session_id=session_id)
        return events

    def _record_public(self, record: dict) -> dict:
        """The state record minus the per-file package manifest (bounded output)."""
        out = {k: v for k, v in record.items() if k != "package_manifest"}
        manifest = record.get("package_manifest") or {}
        out["package"] = {
            "files": len(manifest),
            "imported_at": record.get("package_imported_at"),
            "bytes": sum(int(m.get("size") or 0) for m in manifest.values()) if manifest else 0,
        }
        return out

    # ----------------------------------------------------------------- health
    def race_status(self, req: Request) -> dict:
        if not getattr(self, "races", None):
            raise ApiError(409, "RC6_REQUIRED", "Open Start-EvalStation.cmd")
        return self.races.status()

    def examiner_status(self, req: Request) -> dict:
        return {"ok": True, **self.race_status(req)["brief"]}

    def examiner_batch(self, req: Request) -> dict:
        queue = getattr(self,"races",None)
        report = queue.archived(req.params["batch"]) if queue else {}
        if not report.get("rows"):
            raise ApiError(404,"NOT_FOUND","未找到这批考试的有效记录。")
        return {"ok":True,**report}

    def examiner_history(self, req: Request) -> dict:
        queue = getattr(self,"races",None)
        return {"ok":True,"batches":queue.history() if queue else []}

    def models_control(self, req: Request) -> dict:
        from .model_control import operate
        if not getattr(self,"races",None):
            raise ApiError(409,"RC6_REQUIRED","Open Start-EvalStation.cmd")
        try:
            return operate(self.races,req.json())
        except ValueError as exc:
            raise ApiError(409,"CONFIG",str(exc)) from None
        except Exception:
            raise ApiError(409,"LOCAL_API","本地模型操作失败，未自动重试。") from None

    def race_control(self, req: Request) -> dict:
        if not getattr(self, "races", None):
            raise ApiError(409, "RC6_REQUIRED", "Open Start-EvalStation.cmd")
        try:
            return self.races.control(req.json())
        except ValueError as exc:
            raise ApiError(409, "CHECK_REQUIRED", str(exc)) from None
        except OSError:
            raise ApiError(409, "LOCAL_IO", "无法访问本地文件，请检查解压位置与权限。") from None

    def station_summary(self, req: Request) -> dict:
        from .station import snapshot
        return snapshot(self, req)

    def station_plan(self, req: Request) -> dict:
        from .station import plan
        return plan(self, req)

    def health(self, req: Request) -> dict:
        backend = self.service.backend
        policy = self.service.policy
        try:
            detail = backend.health()
            healthy = bool(detail.get("healthy"))
        except ExamError as exc:
            detail = {"reachable": False, "reason": exc.message}
            if exc.detail:
                detail["extra"] = exc.detail
            healthy = False
        return {
            "ok": True,
            "healthy": healthy,
            "server": {
                "domain": backend.domain,
                "protocol": backend.protocol,
                "api_key_configured": bool(backend.api_key),
                "detail": detail,
            },
            "console": {
                "version": self._console_version(),
                "port": self.port,
                "pid": os.getpid(),
            },
            "policy": {
                "version": policy.version,
                "image": policy.image,
                "limits": policy.limits.as_resource_dict(),
                "timeout_seconds": policy.timeout_seconds,
                "exec_timeout_seconds": policy.exec_timeout_seconds,
                "max_exec_calls": policy.max_exec_calls,
                "max_exec_seconds_total": policy.max_exec_seconds_total,
                "max_upload_bytes": policy.max_upload_bytes,
                "max_export_files": policy.max_export_files,
                "require_disk_quota": bool(policy.raw.get("require_disk_quota", True)),
                "network": {
                    "default_action": (policy.raw.get("network") or {}).get("default_action"),
                    "approved_hosts": list(policy.approved_hosts),
                },
                "workspace_root": policy.workspace_root,
                "task_dir": policy.task_dir,
            },
            "paths": {
                "project_root": str(self.project_root),
                "packages": str(self._host_root("packages")),
                "exchange": str(self._host_root("exchange")),
                "answers": str(self._host_root("answers")),
            },
        }

    @staticmethod
    def _console_version() -> str:
        from . import __version__

        return __version__

    def selftest(self, req: Request) -> dict:
        result = run_selftest(self.service)
        return {
            "ok": True,
            "all_pass": bool(result.get("ok")),
            "checks": result.get("checks") or [],
            "source": "examctl.cli.run_selftest",
            "version": result.get("version"),
        }

    # --------------------------------------------------------------- sessions
    def sessions_list(self, req: Request) -> dict:
        records = self.service.store.list()
        records.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        sessions = []
        for record in records:
            session_id = record.get("session_id")
            if not session_id:
                continue
            sessions.append(
                {
                    "session_id": session_id,
                    "status": record.get("status"),
                    "sandbox_id": record.get("sandbox_id"),
                    "image": record.get("image"),
                    "created_at": record.get("created_at"),
                    "destroyed_at": record.get("destroyed_at"),
                    "exec_calls": record.get("exec_calls"),
                    "exec_seconds": record.get("exec_seconds"),
                    "timeout_seconds": record.get("timeout_seconds"),
                    "limits": record.get("limits"),
                    "package": {
                        "files": len(record.get("package_manifest") or {}),
                        "imported_at": record.get("package_imported_at"),
                    },
                    "answer": self._answer_summary(session_id),
                }
            )
        return {"ok": True, "sessions": sessions, "count": len(sessions)}

    def _generate_session_id(self) -> str:
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        for _ in range(20):
            candidate = f"exam-{stamp}-{secrets.token_hex(2)}"
            if self.service.store.try_load(candidate) is None:
                return candidate
        raise ApiError(500, "INTERNAL", "could not generate a unique session id")

    def sessions_create(self, req: Request) -> dict:
        body = req.json()
        requested = _want_str(body, "session_id", max_len=64)
        if requested is not None and requested != "":
            if not SESSION_ID_RE.match(requested):
                raise ApiError(
                    400,
                    "INVALID_REQUEST",
                    "session id must match ^[a-z0-9][a-z0-9-]{2,40}$",
                    detail={"session_id": requested},
                )
            session_id = requested
        else:
            session_id = self._generate_session_id()
        auto_isolate = _want_bool(body, "auto_verify_isolation", default=True)

        created = self.service.create(session_id)
        isolation = None
        if auto_isolate:
            isolation = self.service.verify_isolation(session_id)
            if not isolation.get("ok"):
                # Never hand a sandbox with failed isolation to anyone: destroy it
                # right here and keep the probe evidence in the error detail.
                destroyed = True
                destroy_error = None
                try:
                    self.service.destroy(
                        session_id,
                        force_reason="isolation self-check failed; sandbox destroyed automatically",
                    )
                except ExamError as exc:
                    destroyed = False
                    destroy_error = exc.to_json()
                raise ApiError(
                    409,
                    "ISOLATION_FAILED",
                    "in-sandbox isolation self-check failed; the sandbox was destroyed",
                    detail={
                        "session_id": session_id,
                        "checks": isolation.get("checks") or [],
                        "parse_error": isolation.get("parse_error"),
                        "destroyed": destroyed,
                        "destroy_error": destroy_error,
                    },
                )
        return {
            "ok": True,
            "session_id": session_id,
            "sandbox_id": created.get("sandbox_id"),
            "create": created,
            "isolation": isolation,
        }

    def session_detail(self, req: Request) -> dict:
        session_id = self._sid(req)
        record = self.service.store.load(session_id)  # raises SESSION_NOT_FOUND
        status = None
        status_error = None
        try:
            status = self.service.status(session_id, with_metrics=True)
        except ExamError as exc:
            status_error = exc.to_json()
        return {
            "ok": True,
            "session_id": session_id,
            "record": self._record_public(record),
            "status": status,
            "status_error": status_error,
            "answer": self._answer_summary(session_id),
            "audit": self._session_audit(session_id),
        }

    def session_destroy(self, req: Request) -> dict:
        session_id = self._sid(req)
        body = req.json()
        reason = _want_str(body, "force_reason", max_len=500)
        if reason is not None and not reason.strip():
            raise ApiError(400, "INVALID_REQUEST", "force_reason must not be blank")
        result = self.service.destroy(session_id, force_reason=reason.strip() if reason else None)
        return {"ok": True, "session_id": session_id, "destroy": result}

    # --------------------------------------------------------------- commands
    def session_exec(self, req: Request) -> dict:
        session_id = self._sid(req)
        body = req.json()
        cwd = _want_str(body, "cwd", max_len=512)
        timeout = _want_int(body, "timeout", lo=1, hi=self.service.policy.exec_timeout_seconds)
        argv = body.get("argv")
        if argv is not None:
            if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
                raise ApiError(400, "INVALID_REQUEST", "argv must be a non-empty array of strings")
            if sum(len(a) for a in argv) > MAX_COMMAND_CHARS:
                raise ApiError(400, "INVALID_REQUEST", f"argv exceeds {MAX_COMMAND_CHARS} characters")
            result = self.service.exec(
                session_id, argv, cwd=cwd, timeout_seconds=timeout, shell=False
            )
        else:
            command = _want_str(body, "command", max_len=MAX_COMMAND_CHARS)
            if not command or not command.strip():
                raise ApiError(400, "INVALID_REQUEST", "give either command or argv")
            result = self.service.exec(
                session_id,
                [command],
                cwd=cwd,
                timeout_seconds=timeout,
                shell=_want_bool(body, "shell", default=True),
            )
        return {"ok": True, **result}

    # ----------------------------------------------------------------- files
    def session_files(self, req: Request) -> dict:
        session_id = self._sid(req)
        path = req.q("path") or self.service.policy.workspace_root
        self.service.policy.check_answer_path(path)  # inside workspace_root only
        result = self.service.list_dir(session_id, path)
        return {"ok": True, **result}

    def session_file_read(self, req: Request) -> dict:
        session_id = self._sid(req)
        path = req.q("path")
        if not path:
            raise ApiError(400, "INVALID_REQUEST", "path query parameter is required")
        # Fence the path *before* touching the session, so a traversal attempt is
        # always answered with POLICY_VIOLATION (not "session not active").
        self.service.policy.check_answer_path(path)
        result = self.service.cat(session_id, path)
        return {"ok": True, **result}

    def session_file_write(self, req: Request) -> dict:
        session_id = self._sid(req)
        body = req.json()
        path = _want_str(body, "path", max_len=1024)
        content = body.get("content")
        if path is None or not path:
            raise ApiError(400, "INVALID_REQUEST", "path is required")
        if not isinstance(content, str):
            raise ApiError(400, "INVALID_REQUEST", "content must be a string (use a task package for binary files)")
        # Writes are fenced to the exam workspace (the answer sheet must live
        # under workspace_root; writing /etc/... in the sandbox is not an exam
        # operation and would be invisible to export()).
        self.service.policy.check_answer_path(path)
        result = self.service.write_text(session_id, path, content)
        return {"ok": True, **result}

    def session_import(self, req: Request) -> dict:
        session_id = self._sid(req)
        body = req.json()
        name = _want_str(body, "package", max_len=200)
        if not name:
            raise ApiError(400, "INVALID_REQUEST", "package is required")
        rel = _safe_rel(name, what="package")
        package = self._host_root("packages") / rel
        # Let ExamService own the ordering: it reports SESSION_NOT_FOUND first and
        # only then "task package not found", which keeps the two endpoints
        # consistent for the same missing-session request.
        result = self.service.import_package(
            session_id, package, include_hidden=_want_bool(body, "include_hidden", default=False)
        )
        return {"ok": True, "package": rel, **result}

    # ----------------------------------------------------------------- export
    def session_export(self, req: Request) -> dict:
        session_id = self._sid(req)
        body = req.json()
        result = self.service.export(
            session_id, allow_partial=_want_bool(body, "allow_partial", default=False)
        )
        return {"ok": True, **result}

    def session_answers(self, req: Request) -> dict:
        session_id = self._sid(req)
        manifest_path = self._host_root("answers") / session_id / "manifest.json"
        if not manifest_path.is_file():
            raise ApiError(
                404,
                "SESSION_NOT_FOUND",
                f"no exported answer sheet for {session_id}",
                detail={"reason": "no exported answer sheet", "manifest": str(manifest_path)},
            )
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ApiError(500, "INTERNAL", f"answer manifest is unreadable: {exc}")
        submission = None
        sub_path = self._host_root("answers") / session_id / "submission.json"
        if sub_path.is_file():
            try:
                submission = json.loads(sub_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                submission = {"error": "submission.json is unreadable"}
        return {
            "ok": True,
            "exported": True,
            "sealed": submission is not None,
            "session_id": session_id,
            "manifest_path": str(manifest_path),
            "manifest": manifest,
            "submission": submission,
        }

    def session_answer_file(self, req: Request) -> RawResponse:
        session_id = self._sid(req)
        rel = _safe_rel(req.q("path") or "", what="path")
        answer_dir = self._host_root("answers") / session_id
        # When a submission is sealed, downloads serve the frozen artifact: that
        # is the only copy grading/re-grading is allowed to read.
        files_root = (answer_dir / ("frozen" if (answer_dir / "submission.json").is_file() else "files")).resolve()
        target = (files_root / rel).resolve()
        if target != files_root and files_root not in target.parents:
            raise ApiError(403, "POLICY_VIOLATION", "answer file path escapes the session answer directory")
        if not target.is_file():
            raise ApiError(404, "SESSION_NOT_FOUND", f"answer file not found: {rel}")
        # Never let a candidate-authored filename pick the Content-Type: an
        # uploaded .html/.svg must be a download, not something this origin
        # renders. The filename still travels in Content-Disposition.
        disposition = f"attachment; filename*=UTF-8''{quote(target.name)}"
        return RawResponse(
            data=target.read_bytes(),
            content_type="application/octet-stream",
            headers=(("Content-Disposition", disposition),),
        )

    def session_verify_answers(self, req: Request) -> dict:
        session_id = self._sid(req)
        return {"ok": True, **self.service.verify_answers(session_id)}

    def session_verify_residue(self, req: Request) -> dict:
        session_id = self._sid(req)
        return {"ok": True, **self.service.verify_residue(session_id)}

    def session_verify_isolation(self, req: Request) -> dict:
        session_id = self._sid(req)
        body = req.json()
        mock_service = _want_str(body, "mock_service", max_len=200)
        return {"ok": True, **self.service.verify_isolation(session_id, mock_service=mock_service)}

    # --------------------------------------------------------------- packages
    def packages_list(self, req: Request) -> dict:
        root = self._host_root("packages")
        exists = root.is_dir()
        entries = []
        if exists:
            for child in sorted(root.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                if child.name.startswith("."):
                    continue
                try:
                    is_dir = child.is_dir()
                    size = 0 if is_dir else child.stat().st_size
                except OSError:
                    continue
                entries.append({"name": child.name, "type": "dir" if is_dir else "file", "size": size})
        return {"ok": True, "root": str(root), "exists": exists, "entries": entries}

    def package_upload(self, req: Request) -> dict:
        name = req.params["name"]
        if not PACKAGE_NAME_RE.match(name):
            raise ApiError(
                400,
                "INVALID_REQUEST",
                "package name must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$",
            )
        if not name.lower().endswith(PACKAGE_SUFFIXES):
            raise ApiError(
                400, "INVALID_REQUEST", f"package must end with one of {', '.join(PACKAGE_SUFFIXES)}"
            )
        if not req.body:
            raise ApiError(400, "INVALID_REQUEST", "package upload is empty")
        cap = self.service.policy.max_upload_bytes
        if len(req.body) > cap:
            raise ApiError(
                413,
                "PAYLOAD_TOO_LARGE",
                f"package is {len(req.body)} bytes, above the {cap} byte cap",
            )
        root = self._host_root("packages")
        root.mkdir(parents=True, exist_ok=True)
        target = (root / name).resolve()
        if root not in target.parents and target != root:
            raise ApiError(403, "POLICY_VIOLATION", "package path escapes packages/")
        if target.exists() and req.headers.get("x-exam-overwrite") != "1":
            raise ApiError(
                409,
                "CONFLICT",
                f"packages/{name} already exists; set X-Exam-Overwrite: 1 to replace it",
            )
        tmp = target.with_name(f".upload-{secrets.token_hex(4)}-{name}")
        try:
            tmp.write_bytes(req.body)
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                tmp.unlink()
        from examctl.state import sha256_bytes

        return {
            "ok": True,
            "name": name,
            "bytes": len(req.body),
            "sha256": sha256_bytes(req.body),
        }

    def package_delete(self, req: Request) -> dict:
        name = req.params["name"]
        if not PACKAGE_NAME_RE.match(name):
            raise ApiError(400, "INVALID_REQUEST", "invalid package name")
        body = req.json()
        confirm = _want_str(body, "confirm", max_len=200)
        if confirm != name:
            raise ApiError(
                400,
                "INVALID_REQUEST",
                "body.confirm must repeat the package name exactly",
                detail={"expected": name, "got": confirm},
            )
        root = self._host_root("packages")
        target = (root / name).resolve()
        if root not in target.parents:
            raise ApiError(403, "POLICY_VIOLATION", "package path escapes packages/")
        if not target.exists():
            raise ApiError(404, "NOT_FOUND", f"packages/{name} does not exist")
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        return {"ok": True, "removed": name}

    # ----------------------------------------------------------------- prune
    def orphans_list(self, req: Request) -> dict:
        result = self.service.prune(apply=False)
        return {"ok": True, **result}

    def orphans_destroy(self, req: Request) -> dict:
        body = req.json()
        confirm = _want_str(body, "confirm", max_len=64)
        result = self.service.prune(apply=True, force_confirm=confirm)
        return {"ok": True, **result}

    # ----------------------------------------------------------------- audit
    def audit(self, req: Request) -> dict:
        raw_limit = req.q("limit") or "100"
        try:
            limit = int(raw_limit)
        except ValueError:
            raise ApiError(400, "INVALID_REQUEST", "limit must be an integer")
        if not 1 <= limit <= 500:
            raise ApiError(400, "INVALID_REQUEST", "limit must be between 1 and 500")
        session_id = req.q("session") or None
        events, matched, total_all = self._audit_events(limit, session_id=session_id)
        return {
            "ok": True,
            "events": events,
            "returned": len(events),
            # total = events matching the filter; total_all = whole file.
            "total": matched,
            "total_all": total_all,
        }


    # ----------------------------------------------------------------- batch
    def _batch_call(self, fn):
        try:
            return fn()
        except BatchError as exc:
            raise ApiError(exc.status, exc.code, exc.message, exc.detail)

    def batch_state(self, req: Request) -> dict:
        return self._batch_call(self.batch.snapshot)

    def batch_postcheck(self, req: Request) -> dict:
        return self._batch_call(self.batch.postcheck)

    def batch_job(self, req: Request) -> dict:
        job_id = req.params.get("job") or ""
        return self._batch_call(lambda: self.batch.job(job_id))

    def batch_prepare(self, req: Request) -> dict:
        body = req.json()
        return self._batch_call(lambda: self.batch.prepare(body))

    def batch_teardown(self, req: Request) -> dict:
        body = req.json()
        return self._batch_call(lambda: self.batch.teardown(body))

    def batch_preflight(self, req: Request) -> dict:
        return self._batch_call(self.batch.preflight)

    def batch_handoff(self, req: Request) -> dict:
        return self._batch_call(self.batch.handoff)


__all__ = ["ApiError", "ConsoleApi", "RawResponse", "Request"]


class LiteApi:
    """Only model management and fixed single-turn quizzes. No sandbox service."""
    models_control = ConsoleApi.models_control

    def __init__(self, root: Path):
        from .race import Race
        self.batch = BatchService(root, answers_root=root / "answers")
        self.races = Race(root, self.batch.active)
