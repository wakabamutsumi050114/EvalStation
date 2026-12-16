"""Exam session orchestration: the only supported way to touch a sandbox.

Every method follows the same shape: validate against the policy, do the work
through the backend, record it, and never touch the host filesystem except for
the whitelisted artefacts (state/, answers/).
"""

from __future__ import annotations

import io
import json
import os
import shutil
import tarfile
import tempfile
import time
import uuid
import zipfile
from pathlib import Path

from . import netverify, probes
from .backend import CreateSpec, FileEntry
from .errors import (
    AlreadySubmitted,
    BudgetExceeded,
    ExamError,
    InvalidRequest,
    PolicyViolation,
    ResidueDetected,
    SandboxCallFailed,
    SessionNotFound,
    SubmissionTampered,
)
from .policy import ExamPolicy
from .state import AuditLog, SessionStore, sha256_bytes, sha256_file, utcnow

IMAGE_BANNED_SUFFIX = ":latest"


def _is_hidden(rel: str) -> bool:
    return any(part.startswith(".") and part not in (".", "..") for part in rel.split("/"))


class ExamService:
    def __init__(
        self,
        policy: ExamPolicy,
        backend,
        store: SessionStore,
        audit: AuditLog,
        *,
        project_root: Path,
        answers_dir: Path | str | None = None,
    ) -> None:
        self.policy = policy
        self.backend = backend
        self.store = store
        self.audit = audit
        self.project_root = Path(project_root).resolve()
        # Answer sheets normally live in <project>/answers. A test runtime can
        # point this elsewhere (EXAM_ANSWERS_DIR / --answers-dir) so a smoke run
        # never mixes its exports with the real exam's answer directory.
        self.answers_root = (
            Path(answers_dir).resolve() if answers_dir else (self.project_root / "answers")
        )

    def _answer_dir_label(self, session_id: str) -> str:
        path = self.answers_root / session_id
        try:
            return str(path.relative_to(self.project_root))
        except ValueError:
            return str(path)

    # ------------------------------------------------------------- utilities
    def _record(self, session_id: str, *, require_active: bool = True) -> dict:
        rec = self.store.load(session_id)
        if require_active and rec.get("status") != "active":
            raise InvalidRequest(
                f"session {session_id!r} is not active (status={rec.get('status')!r})"
            )
        return rec

    def _live(self, rec: dict):
        return self.backend.connect(rec["sandbox_id"])

    def _ensure_workspace(self, sandbox_id: str) -> None:
        """Create the workspace directories before any candidate command runs.

        execd rejects a working directory that does not exist, and lifecycle
        pre_start hooks are not supported by the Docker provider, so this runs as
        a single bootstrap command with no working directory set.
        """
        live = self.backend.connect(sandbox_id)
        try:
            result = live.exec(
                [
                    "mkdir",
                    "-p",
                    "--",
                    self.policy.workspace_root,
                    self.policy.task_dir,
                ],
                cwd=None,
                timeout_seconds=60,
            )
        finally:
            live.close()
        if result.exit_code not in (0, None):
            raise SandboxCallFailed(
                "failed to create the sandbox workspace directory",
                detail={"stderr": result.stderr[:400]},
            )

    def _mkdir(self, live, path: str) -> None:
        # Native argv, no shell: a path containing spaces/quotes/$ must never be
        # interpreted by a shell inside the sandbox.
        res = live.exec(["mkdir", "-p", "--", path], cwd=None, timeout_seconds=30)
        if res.exit_code not in (0, None):
            raise SandboxCallFailed(
                f"failed to create directory {path} in sandbox",
                detail={"stderr": res.stderr[:500]},
            )

    @staticmethod
    def _safe_rel(sandbox_path: str, root: str) -> str:
        """Derive a relative path from a sandbox-reported path, safely."""
        if not sandbox_path.startswith(root.rstrip("/") + "/"):
            raise PolicyViolation(
                f"sandbox reported a path outside the export root: {sandbox_path!r}"
            )
        rel = sandbox_path[len(root.rstrip("/")) + 1:]
        parts = [p for p in rel.replace("\\", "/").split("/") if p not in ("", ".")]
        if not parts:
            raise PolicyViolation(f"cannot derive a relative path from {sandbox_path!r}")
        if any(p == ".." for p in parts):
            raise PolicyViolation(f"sandbox reported a traversal path: {sandbox_path!r}")
        return "/".join(parts)

    @staticmethod
    def _safe_join(base: Path, rel: str) -> Path:
        """Join `rel` under `base` and prove the result did not escape."""
        base = base.resolve()
        target = (base / rel).resolve()
        if target != base and base not in target.parents:
            raise PolicyViolation(
                f"export target {target} escapes the answer directory {base}"
            )
        return target

    # --------------------------------------------------- submission artefacts
    # One sealed artifact per session is the only thing graders and re-graders
    # are allowed to read. `files/` + `manifest.json` remain the DRAFT export;
    # `frozen/` + `submission.json` are created exactly once, by `submit()`.
    @staticmethod
    def _submission_path(out_dir: Path) -> Path:
        return out_dir / "submission.json"

    @staticmethod
    def _canonical_digest(body: dict) -> str:
        canon = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return sha256_bytes(canon.encode("utf-8"))

    @staticmethod
    def _write_json_atomic(path: Path, doc: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(doc, ensure_ascii=False, indent=2))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    @classmethod
    def _load_submission(cls, out_dir: Path) -> dict:
        path = cls._submission_path(out_dir)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InvalidRequest(f"sealed submission {path} is unreadable: {exc}") from exc

    def _retry(self, action: str, session_id: str, path: str, call, *, attempts: int = 3, delay: float = 0.5):
        """Bounded retry for sandbox reads; a dead sandbox must fail, not hang."""
        for attempt in range(1, attempts + 1):
            try:
                return call()
            except ExamError as exc:
                if attempt >= attempts:
                    raise
                self.audit.event(
                    "export.retry",
                    session_id=session_id,
                    op=action,
                    path=path,
                    attempt=attempt,
                    error=exc.code,
                    message=exc.message[:200],
                )
                time.sleep(delay * (2 ** (attempt - 1)))
        raise SandboxCallFailed("retry loop exhausted")  # pragma: no cover

    @staticmethod
    def _reject_unsafe_archive_path(name: str) -> None:
        """Block absolute paths, drive letters and parent traversal in archives."""
        if not name or name.strip() == "":
            return
        normalised = name.replace("\\", "/")
        if normalised.startswith("/") or (len(normalised) > 1 and normalised[1] == ":"):
            raise PolicyViolation(f"task package contains an absolute path: {name!r}")
        if ".." in normalised.split("/"):
            raise PolicyViolation(f"task package contains path traversal: {name!r}")

    def _check_budget(self, rec: dict) -> None:
        if int(rec.get("exec_calls", 0)) >= self.policy.max_exec_calls:
            raise BudgetExceeded(
                f"session {rec['session_id']} hit the exec-call budget "
                f"({self.policy.max_exec_calls})",
                detail={"exec_calls": rec.get("exec_calls")},
            )
        if float(rec.get("exec_seconds", 0.0)) >= self.policy.max_exec_seconds_total:
            raise BudgetExceeded(
                f"session {rec['session_id']} hit the exec-time budget "
                f"({self.policy.max_exec_seconds_total}s)",
                detail={"exec_seconds": rec.get("exec_seconds")},
            )

    def _account_exec(self, rec: dict, duration_ms: int) -> None:
        rec["exec_calls"] = int(rec.get("exec_calls", 0)) + 1
        rec["exec_seconds"] = round(float(rec.get("exec_seconds", 0.0)) + duration_ms / 1000.0, 3)
        self.store.save(rec)

    # ---------------------------------------------------------------- create
    def create(self, session_id: str, *, image: str | None = None) -> dict:
        self.policy.check_session_id(session_id)
        if self.store.try_load(session_id) is not None:
            raise InvalidRequest(
                f"session {session_id!r} already exists on this host; "
                "use a fresh session id for every candidate (no reuse)"
            )
        # A stale answer directory would silently merge this candidate's answers
        # with a previous run's files.
        leftover = self.answers_root / session_id
        if leftover.exists() and any(leftover.iterdir()):
            raise InvalidRequest(
                f"answers/{session_id} already contains files from an earlier run; "
                "refusing to reuse this session id. Archive or remove that directory first."
            )
        image_ref = (image or self.policy.image).strip()
        if not image_ref or image_ref.endswith(IMAGE_BANNED_SUFFIX):
            raise PolicyViolation("image must be pinned to a digest or an explicit tag, not ':latest'")

        metadata = {
            "exam.managed": "1",
            "exam.session": session_id,
            "exam.policy_version": str(self.policy.version),
            # Label values must be <=63 chars of [A-Za-z0-9._-]: no colons, so
            # an ISO timestamp is rejected by the server. Use a compact form.
            "exam.created_at": utcnow().replace(":", "").replace("+", "Z"),
        }
        spec = CreateSpec(
            session_id=session_id,
            image=image_ref,
            resource=self.policy.limits.as_resource_dict(),
            timeout_seconds=self.policy.timeout_seconds,
            env=self.policy.build_env(None),
            metadata=metadata,
            approved_hosts=self.policy.approved_hosts,
            workspace_root=self.policy.workspace_root,
            task_dir=self.policy.task_dir,
        )
        self.audit.event(
            "create.request",
            session_id=session_id,
            image=image_ref,
            limits=self.policy.limits.as_resource_dict(),
            network={"default_action": "deny", "approved_hosts": list(self.policy.approved_hosts)},
        )
        sandbox_id = self.backend.create(spec)

        # Read the real container config back from Docker and refuse to hand over
        # anything that is not hardened. If verification fails the sandbox is
        # destroyed: never continue with "maybe weaker" isolation.
        try:
            verification = netverify.enforce(
                sandbox_id,
                expected={
                    "pids_limit": int((self.policy.raw.get("verify") or {}).get("pids_limit", 256)),
                    "memory_bytes": netverify.parse_size(self.policy.limits.memory),
                    "nano_cpus": int(float(self.policy.limits.cpu) * 1_000_000_000),
                    "require_disk_quota": bool(self.policy.raw.get("require_disk_quota", True)),
                },
            )
        except ExamError as exc:
            try:
                self.backend.destroy(sandbox_id)
            except ExamError:
                pass
            self.audit.event("create.rejected", session_id=session_id, sandbox_id=sandbox_id,
                             reason=getattr(exc, "message", str(exc)))
            raise

        # The image has no /workspace; create it before anything else runs.
        try:
            self._ensure_workspace(sandbox_id)
        except ExamError as exc:
            try:
                self.backend.destroy(sandbox_id)
            except ExamError:
                pass
            self.audit.event("create.rejected", session_id=session_id, sandbox_id=sandbox_id,
                             reason=f"workspace bootstrap failed: {exc.message}")
            raise
        rec = {
            "session_id": session_id,
            "sandbox_id": sandbox_id,
            "status": "active",
            "image": image_ref,
            "policy_version": self.policy.version,
            "limits": self.policy.limits.as_resource_dict(),
            "timeout_seconds": self.policy.timeout_seconds,
            "created_at": utcnow(),
            "exec_calls": 0,
            "exec_seconds": 0.0,
            "workspace_root": self.policy.workspace_root,
            "task_dir": self.policy.task_dir,
            "answer_dir": self._answer_dir_label(session_id),
        }
        self.store.save(rec)
        self.audit.event("create.ok", session_id=session_id, sandbox_id=sandbox_id)
        return {
            "session_id": session_id,
            "sandbox_id": sandbox_id,
            "image": image_ref,
            "resource": self.policy.limits.as_resource_dict(),
            "network": {
                "defaultAction": "deny",
                "egress": list(self.policy.approved_hosts),
            },
            "timeout_seconds": self.policy.timeout_seconds,
            "workspace_root": self.policy.workspace_root,
            "task_dir": self.policy.task_dir,
            "verification": verification,
        }

    # ---------------------------------------------------------------- status
    def status(self, session_id: str, *, with_metrics: bool = True) -> dict:
        rec = self._record(session_id, require_active=False)
        out = {
            "session_id": session_id,
            "status": rec.get("status"),
            "sandbox_id": rec.get("sandbox_id"),
            "image": rec.get("image"),
            "created_at": rec.get("created_at"),
            "destroyed_at": rec.get("destroyed_at"),
            "exec_calls": rec.get("exec_calls"),
            "exec_seconds": rec.get("exec_seconds"),
            "limits": rec.get("limits"),
            "timeout_seconds": rec.get("timeout_seconds"),
        }
        if rec.get("status") == "active":
            try:
                st = self.backend.state(rec["sandbox_id"])
                out.update(
                    {
                        "sandbox_state": st.state,
                        "expires_at": st.expires_at,
                        "sandbox_created_at": st.created_at,
                        "sandbox_metadata": st.metadata,
                    }
                )
            except ExamError as exc:
                out["sandbox_state"] = "UNREACHABLE"
                out["sandbox_state_error"] = exc.to_json()
            if with_metrics:
                live = None
                try:
                    live = self._live(rec)
                    out["metrics"] = live.metrics()
                except ExamError as exc:
                    out["metrics_error"] = exc.to_json()
                finally:
                    if live is not None:
                        live.close()
        return out

    # ---------------------------------------------------------------- import
    def import_package(self, session_id: str, package: Path, *, include_hidden: bool = False) -> dict:
        rec = self._record(session_id)
        # Fence the host side: examctl must never read an arbitrary host path
        # (review #3 H3 / review #4 F-1).
        package = self.policy.check_host_path(package, "packages", self.project_root)
        if not package.exists():
            raise InvalidRequest(f"task package not found: {package}")

        files: list[tuple[str, bytes]] = []
        with tempfile.TemporaryDirectory(prefix="exam-import-") as tmp:
            source_root = package
            if package.is_file():
                if package.suffix == ".zip":
                    with zipfile.ZipFile(package) as zf:
                        for member in zf.namelist():
                            self._reject_unsafe_archive_path(member)
                        zf.extractall(tmp)
                elif package.suffix in (".tar", ".gz", ".tgz"):
                    with tarfile.open(package) as tf:
                        for member in tf.getmembers():
                            if member.issym() or member.islnk():
                                raise PolicyViolation(
                                    f"task package contains a link entry ({member.name}); refusing"
                                )
                            self._reject_unsafe_archive_path(member.name)
                        # filter="data" blocks absolute paths / '..' / device files
                        try:
                            tf.extractall(tmp, filter="data")
                        except TypeError:  # Python < 3.12
                            tf.extractall(tmp)
                else:
                    raise InvalidRequest(
                        f"unsupported package type {package.suffix!r}; use a directory, .zip or .tar.gz"
                    )
                source_root = Path(tmp)
            total = 0
            for path in sorted(source_root.rglob("*")):
                if path.is_symlink():
                    raise PolicyViolation(
                        f"task package contains a symlink ({path}); refuse to follow it into a sandbox"
                    )
                if not path.is_file():
                    continue
                rel = path.relative_to(source_root).as_posix()
                if not include_hidden and _is_hidden(rel):
                    continue
                data = path.read_bytes()
                total += len(data)
                if len(data) > self.policy.max_upload_bytes:
                    raise PolicyViolation(
                        f"file {rel} is {len(data)} bytes, above the per-file cap "
                        f"{self.policy.max_upload_bytes}"
                    )
                if total > self.policy.max_upload_bytes:
                    raise PolicyViolation(
                        f"task package total exceeds {self.policy.max_upload_bytes} bytes"
                    )
                files.append((rel, data))

        if not files:
            raise InvalidRequest(f"task package {package} contains no files")

        live = self._live(rec)
        try:
            self._mkdir(live, self.policy.task_dir)
            manifest = {}
            for rel, data in files:
                dest = f"{self.policy.task_dir.rstrip('/')}/{rel}"
                parent = dest.rsplit("/", 1)[0]
                self._mkdir(live, parent)
                live.put_file(dest, data, mode=644)  # execd expects octal-string form; see osb_backend.put_file
                manifest[rel] = {"sha256": sha256_bytes(data), "size": len(data)}
        finally:
            live.close()

        rec["package_manifest"] = manifest
        rec["package_imported_at"] = utcnow()
        self.store.save(rec)
        self.audit.event(
            "import.ok",
            session_id=session_id,
            package=str(package),
            files=len(manifest),
            bytes=sum(m["size"] for m in manifest.values()),
        )
        return {
            "session_id": session_id,
            "files": len(manifest),
            "bytes": sum(m["size"] for m in manifest.values()),
            "dest": self.policy.task_dir,
            "manifest_sha256": sha256_bytes(json.dumps(manifest, sort_keys=True).encode()),
        }

    # ------------------------------------------------------------------ exec
    def exec(
        self,
        session_id: str,
        argv: list[str],
        *,
        cwd: str | None = None,
        timeout_seconds: int | None = None,
        shell: bool = False,
        env: dict[str, str] | None = None,
    ) -> dict:
        rec = self._record(session_id)
        if not argv:
            raise InvalidRequest("no command given (use: examctl exec <session> -- <cmd>)")
        timeout = int(timeout_seconds or self.policy.exec_timeout_seconds)
        if timeout <= 0 or timeout > self.policy.exec_timeout_seconds:
            raise PolicyViolation(
                f"timeout must be 1..{self.policy.exec_timeout_seconds} seconds (got {timeout})"
            )
        workdir = cwd or self.policy.workspace_root
        self.policy.check_sandbox_path(workdir)
        if workdir != self.policy.workspace_root and not workdir.startswith(
            self.policy.workspace_root.rstrip("/") + "/"
        ):
            raise PolicyViolation(f"cwd must live under {self.policy.workspace_root}")
        env_checked = self.policy.build_env(env)
        self._check_budget(rec)

        final_argv = ["/bin/sh", "-c", " ".join(argv)] if shell else list(argv)
        live = self._live(rec)
        try:
            result = live.exec(
                final_argv,
                cwd=workdir,
                timeout_seconds=timeout,
                env=env_checked or None,
            )
        finally:
            live.close()

        self._account_exec(rec, result.duration_ms)
        if self.policy.log_full_argv:
            audit_argv = final_argv
        else:
            # Never write a full command line into a long-lived log: a candidate
            # may have pasted a secret into it. Record an identity instead.
            digest = sha256_bytes(json.dumps(final_argv).encode("utf-8"))
            audit_argv = {"sha256": digest, "argv_len": len(final_argv),
                          "program": final_argv[0][:40] if final_argv else ""}
        self.audit.event(
            "exec",
            session_id=session_id,
            argv=audit_argv,
            cwd=workdir,
            exit_code=result.exit_code,
            timed_out=result.timed_out,
            duration_ms=result.duration_ms,
        )
        return {
            "session_id": session_id,
            "argv": final_argv,
            "cwd": workdir,
            "exit_code": result.exit_code,
            # `exit` is an alias kept for the acceptance harness contract
            "exit": result.exit_code,
            "timed_out": result.timed_out,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "duration_ms": result.duration_ms,
            "exec_calls_used": rec.get("exec_calls"),
            "exec_seconds_used": rec.get("exec_seconds"),
        }

    # ----------------------------------------------------------------- files
    def put(self, session_id: str, src: Path, dest: str) -> dict:
        rec = self._record(session_id)
        src = self.policy.check_host_path(src, "exchange", self.project_root)
        if not src.is_file():
            raise InvalidRequest(f"source file not found: {src}")
        self.policy.check_sandbox_path(dest)
        data = src.read_bytes()
        if len(data) > self.policy.max_upload_bytes:
            raise PolicyViolation(
                f"{src} is {len(data)} bytes, above the per-file cap {self.policy.max_upload_bytes}"
            )
        live = self._live(rec)
        try:
            self._mkdir(live, dest.rsplit("/", 1)[0])
            live.put_file(dest, data)
        finally:
            live.close()
        self.audit.event("put", session_id=session_id, src=str(src), dest=dest, bytes=len(data))
        return {"session_id": session_id, "dest": dest, "bytes": len(data), "sha256": sha256_bytes(data)}

    def get(self, session_id: str, src: str, dest: Path) -> dict:
        rec = self._record(session_id)
        self.policy.check_answer_path(src)
        live = self._live(rec)
        try:
            data = live.get_file(src)
        finally:
            live.close()
        dest = self.policy.check_host_path(
            dest, "answers", self.project_root, answers_root=self.answers_root
        )
        own_root = (self.answers_root / session_id).resolve()
        if dest != own_root and own_root not in dest.parents:
            raise PolicyViolation(
                "get may only write under this session's own answer directory "
                f"({own_root}); got {dest}"
            )
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        self.audit.event("get", session_id=session_id, src=src, dest=str(dest), bytes=len(data))
        return {"session_id": session_id, "src": src, "dest": str(dest), "bytes": len(data), "sha256": sha256_bytes(data)}

    # ---------------------------------------------------------------- content io
    def cat(self, session_id: str, src: str, *, max_bytes: int | None = None) -> dict:
        """Read a sandbox file and return its content inline (gateway primitive).

        Text is returned as-is; anything that is not valid UTF-8 comes back
        base64-encoded with ``binary: true`` so the caller never guesses.
        """
        rec = self._record(session_id)
        self.policy.check_answer_path(src)
        cap = int(max_bytes or self.policy.max_upload_bytes)
        live = self._live(rec)
        try:
            data = live.get_file(src)
        finally:
            live.close()
        if len(data) > cap:
            raise InvalidRequest(
                f"{src} is {len(data)} bytes which exceeds the inline read cap {cap}"
            )
        try:
            text = data.decode("utf-8")
            binary = False
            payload = text
        except UnicodeDecodeError:
            import base64

            binary = True
            payload = base64.b64encode(data).decode("ascii")
        self.audit.event("cat", session_id=session_id, src=src, bytes=len(data), binary=binary)
        return {
            "session_id": session_id,
            "src": src,
            "bytes": len(data),
            "sha256": sha256_bytes(data),
            "binary": binary,
            "content": payload,
        }

    def list_dir(self, session_id: str, path: str, *, timeout_seconds: int = 30) -> dict:
        """List one directory inside the sandbox workspace (read-only).

        Added for the operator console: parsing `ls` output out of a shell would
        be both fragile and locale-dependent. This goes through the same
        LiveSandbox.list_dir the export walker already relies on, and the path is
        fenced to the workspace root, so it adds no host-side capability.
        """
        rec = self._record(session_id)
        self.policy.check_answer_path(path)  # must be inside workspace_root
        live = self._live(rec)
        try:
            raw_entries = live.list_dir(path)
        finally:
            live.close()
        base = path.rstrip("/")
        entries = []
        for entry in raw_entries:
            raw_path = (entry.path or "").rstrip("/")
            if not raw_path or raw_path == base:
                continue
            if raw_path.startswith(base + "/"):
                name = raw_path[len(base) + 1:]
            else:
                name = raw_path.rsplit("/", 1)[-1]
            if "/" in name:  # depth>1 answer: keep only the direct child
                name = name.split("/", 1)[0]
            kind = str(entry.entry_type or "").lower()
            if kind in ("directory", "dir"):
                entry_type = "dir"
            elif "link" in kind:
                entry_type = "link"
            else:
                entry_type = "file"
            entries.append({"name": name, "type": entry_type, "size": int(entry.size or 0)})
        entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
        self.audit.event("list_dir", session_id=session_id, path=path, count=len(entries))
        return {"session_id": session_id, "path": path, "entries": entries}

    def write_text(self, session_id: str, dest: str, content: str) -> dict:
        """Write a file into the sandbox from inline content (gateway primitive)."""
        rec = self._record(session_id)
        self.policy.check_sandbox_path(dest)
        data = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        if len(data) > self.policy.max_upload_bytes:
            raise PolicyViolation(
                f"content is {len(data)} bytes, above the cap {self.policy.max_upload_bytes}"
            )
        self._check_budget(rec)
        live = self._live(rec)
        try:
            self._mkdir(live, dest.rsplit("/", 1)[0])
            live.put_file(dest, data)
        finally:
            live.close()
        self.audit.event("write", session_id=session_id, dest=dest, bytes=len(data))
        return {
            "session_id": session_id,
            "dest": dest,
            "bytes": len(data),
            "sha256": sha256_bytes(data),
        }

    # ---------------------------------------------------------------- export
    def export(self, session_id: str, *, allow_partial: bool = False, refresh: bool = False) -> dict:
        rec = self._record(session_id)
        out_dir = self.answers_root / session_id
        files_dir = out_dir / "files"
        manifest_path = out_dir / "manifest.json"
        sub_path = self._submission_path(out_dir)
        if sub_path.is_file():
            sealed = self._load_submission(out_dir)
            raise InvalidRequest(
                f"{session_id} already has a sealed submission "
                f"({sealed.get('submission_id')}, sha256={sealed.get('submission_sha256')}). "
                "Grading reads that frozen artifact, so a new export would not change the "
                "grade. Use `submit --reopen --reason '<why>'` only if a revision is truly required."
            )
        if manifest_path.is_file() and not allow_partial and not refresh:
            raise InvalidRequest(
                f"answers for {session_id} were already exported ({manifest_path}); "
                "a second export would overwrite a graded sheet. Move it away first, "
                "or pass --allow-partial to override deliberately."
            )
        # Build the full snapshot beside the old draft. The previous draft is
        # replaced only after the new snapshot and manifest are complete, so a
        # transient sandbox read failure cannot destroy the last usable answer.
        out_dir.mkdir(parents=True, exist_ok=True)
        export_dir = Path(tempfile.mkdtemp(dir=str(out_dir), prefix=".export-"))
        root = self.policy.workspace_root.rstrip("/")
        task_prefix = self.policy.task_dir.rstrip("/")
        try:
            live = self._live(rec)
        except Exception:
            shutil.rmtree(export_dir, ignore_errors=True)
            raise
        collected: list[dict] = []
        skipped: list[dict] = []
        total_bytes = 0
        try:
            queue = [root]
            while queue:
                current = queue.pop(0)
                try:
                    entries = self._retry(
                        "list", session_id, current, lambda c=current: live.list_dir(c)
                    )
                except ExamError as exc:
                    skipped.append({"path": current, "reason": f"list failed: {exc.message}"})
                    continue
                for entry in entries:
                    path = entry.path or ""
                    if not path or path == current:
                        continue
                    if entry.entry_type == "Directory" or entry.entry_type == "directory":
                        if path == task_prefix or path.startswith(task_prefix + "/"):
                            skipped.append({"path": path, "reason": "task package (input) excluded"})
                            continue
                        queue.append(path)
                        continue
                    if path == task_prefix or path.startswith(task_prefix + "/"):
                        skipped.append({"path": path, "reason": "task package (input) excluded"})
                        continue
                    if len(collected) >= self.policy.max_export_files:
                        skipped.append({"path": path, "reason": "max_export_files reached"})
                        continue
                    if total_bytes > self.policy.max_upload_bytes:
                        skipped.append({"path": path, "reason": "max total bytes reached"})
                        continue
                    try:
                        data = self._retry(
                            "read", session_id, path, lambda p=path: live.get_file(p)
                        )
                    except ExamError as exc:
                        skipped.append({"path": path, "reason": f"read failed: {exc.message}"})
                        continue
                    rel = self._safe_rel(path, root)
                    target = self._safe_join(export_dir, rel)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    total_bytes += len(data)
                    collected.append(
                        {
                            "sandbox_path": path,
                            "relative_path": rel,
                            "size": len(data),
                            "sha256": sha256_bytes(data),
                        }
                    )
        except Exception:
            shutil.rmtree(export_dir, ignore_errors=True)
            raise
        finally:
            live.close()

        # An export that silently dropped files is an exam incident, not a
        # success: fail loudly unless the operator explicitly accepted partial.
        failures = [s for s in skipped if "failed" in str(s.get("reason", ""))]
        if failures and not allow_partial:
            shutil.rmtree(export_dir, ignore_errors=True)
            raise SandboxCallFailed(
                f"export failed for {len(failures)} path(s); the answer sheet would be "
                "incomplete. Re-run with --allow-partial only if you accept that.",
                detail={"failures": failures[:10]},
            )
        if not collected and not allow_partial:
            shutil.rmtree(export_dir, ignore_errors=True)
            raise SandboxCallFailed(
                f"export collected no files from {root}; an empty answer sheet is treated "
                "as a failure (candidate may have written outside /workspace). "
                "Pass --allow-partial to accept an empty submission deliberately."
            )

        manifest = {
            "session_id": session_id,
            "sandbox_id": rec.get("sandbox_id"),
            "image": rec.get("image"),
            "exported_at": utcnow(),
            "workspace_root": root,
            "files": collected,
            "skipped": skipped,
            "total_bytes": total_bytes,
            "file_count": len(collected),
            "complete": not failures,
        }
        manifest_path = out_dir / "manifest.json"
        manifest_next = out_dir / ".manifest.next"
        self._write_json_atomic(manifest_next, manifest)
        backup_dir = out_dir / (".files-backup-" + uuid.uuid4().hex)
        moved_old = False
        try:
            if files_dir.exists():
                os.replace(files_dir, backup_dir)
                moved_old = True
            os.replace(export_dir, files_dir)
            os.replace(manifest_next, manifest_path)
        except Exception:
            shutil.rmtree(export_dir, ignore_errors=True)
            if moved_old and backup_dir.exists() and not files_dir.exists():
                os.replace(backup_dir, files_dir)
            raise
        finally:
            if backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
            if manifest_next.exists():
                manifest_next.unlink(missing_ok=True)
        self.audit.event(
            "export.ok",
            session_id=session_id,
            file_count=len(collected),
            bytes=total_bytes,
            answer_dir=str(out_dir),
            complete=not failures,
        )
        return {
            "session_id": session_id,
            "answer_dir": str(out_dir),
            "manifest": str(manifest_path),
            "file_count": len(collected),
            "bytes": total_bytes,
            "skipped": len(skipped),
            "complete": not failures,
            "files": [f["relative_path"] for f in collected],
        }

    # ------------------------------------------------------ submit / freeze
    def submit(
        self,
        session_id: str,
        *,
        reason: str | None = None,
        allow_empty: bool = False,
        reopen: bool = False,
    ) -> dict:
        """Seal the answer sheet into the single authoritative artifact.

        Two modes:
          * candidate submit (no reason): always takes a fresh export, then seals
            it. A second call is refused with ALREADY_SUBMITTED - the frozen
            artifact is never overwritten.
          * operator seal (reason given): seals the existing draft as-is, so a
            frozen/unreachable candidate page can still be preserved. `--reopen`
            archives the old artifact under `revisions/<ts>/` first.
        """
        rec = self._record(session_id)
        out_dir = self.answers_root / session_id
        reason = (reason or "").strip()
        sub_path = self._submission_path(out_dir)
        # One seal at a time: the sealed check alone cannot stop two concurrent
        # submits (candidate + operator) from both passing it and both freezing.
        out_dir.mkdir(parents=True, exist_ok=True)
        lock_path = out_dir / ".submit.lock"
        lock_fd = None
        try:
            lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(lock_fd, str(os.getpid()).encode("ascii"))
            os.close(lock_fd)
            lock_fd = "held"
        except FileExistsError:
            raise InvalidRequest(
                f"another submit is already running for {session_id} (lock: {lock_path}); "
                "check no other operator/process is sealing, delete the lock only then, and retry"
            )
        try:
            return self._submit_locked(
                session_id,
                rec,
                out_dir,
                sub_path,
                reason=reason,
                allow_empty=allow_empty,
                reopen=reopen,
            )
        finally:
            if lock_fd == "held":
                try:
                    os.unlink(lock_path)
                except OSError:
                    pass

    def _submit_locked(
        self,
        session_id: str,
        rec: dict,
        out_dir: Path,
        sub_path: Path,
        *,
        reason: str,
        allow_empty: bool,
        reopen: bool,
    ) -> dict:
        if sub_path.is_file():
            existing = self._load_submission(out_dir)
            if not reopen:
                self.audit.event(
                    "submit.duplicate_rejected",
                    session_id=session_id,
                    submission_id=existing.get("submission_id"),
                    submission_sha256=existing.get("submission_sha256"),
                )
                raise AlreadySubmitted(
                    f"{session_id} already has a sealed submission "
                    f"({existing.get('submission_id')}); refusing to overwrite it",
                    detail={
                        "submission_id": existing.get("submission_id"),
                        "submission_sha256": existing.get("submission_sha256"),
                        "artifact_dir": str(out_dir / "frozen"),
                    },
                )
            if not reason:
                raise InvalidRequest("reopening a sealed submission requires --reason '<why>'")
            self._archive_revision(session_id, out_dir, reason)

        if reason and not reopen:
            # Operator seal: the draft is the evidence; do not re-read a sandbox
            # that may be frozen or already gone.
            if not (out_dir / "manifest.json").is_file():
                self.export(session_id, allow_partial=True, refresh=True)
        else:
            # Candidate submit / reopen: a fresh export is the only source of
            # truth, so a write after an earlier draft export is still included.
            self.export(session_id, allow_partial=allow_empty, refresh=True)

        manifest_path = out_dir / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InvalidRequest(f"answer manifest is unreadable: {exc}") from exc
        return self._freeze(
            rec,
            out_dir,
            manifest,
            reason=reason or None,
            mode="operator" if reason else "candidate",
            allow_empty=allow_empty,
        )

    def _archive_revision(self, session_id: str, out_dir: Path, reason: str) -> dict:
        stamp = utcnow().replace(":", "").replace("-", "")
        target = out_dir / "revisions" / stamp
        suffix = 1
        while target.exists():
            suffix += 1
            target = out_dir / "revisions" / f"{stamp}-{suffix}"
        target.mkdir(parents=True, exist_ok=True)
        moved = []
        for name in ("manifest.json", "submission.json", "submission.sha256", "frozen", "files"):
            src = out_dir / name
            if src.exists():
                shutil.move(str(src), str(target / name))
                moved.append(name)
        self.audit.event(
            "submit.reopened",
            session_id=session_id,
            revision=str(target),
            reason=reason,
            moved=moved,
        )
        return {"revision_dir": str(target), "moved": moved}

    def _freeze(
        self,
        rec: dict,
        out_dir: Path,
        manifest: dict,
        *,
        reason: str | None,
        mode: str,
        allow_empty: bool,
    ) -> dict:
        entries = []
        for item in manifest.get("files") or []:
            rel = item.get("relative_path")
            if not rel:
                continue
            entries.append(
                {
                    "relative_path": str(rel),
                    "size": int(item.get("size") or 0),
                    "sha256": str(item.get("sha256") or ""),
                }
            )
        if not entries and not allow_empty:
            raise InvalidRequest(
                f"the answer sheet for {rec['session_id']} is empty; refusing to seal "
                "an empty submission without --allow-empty (operators: pass --reason too)"
            )
        entries.sort(key=lambda e: e["relative_path"])

        frozen_tmp = Path(tempfile.mkdtemp(dir=str(out_dir), prefix=".frozen-tmp-"))
        total = 0
        try:
            for entry in entries:
                rel = entry["relative_path"]
                src = self._safe_join(out_dir / "files", rel)
                if not src.is_file():
                    raise SubmissionTampered(f"exported file is missing while sealing: {rel}")
                data = src.read_bytes()
                digest = sha256_bytes(data)
                if digest != entry["sha256"]:
                    raise SubmissionTampered(
                        f"exported file {rel} does not match the manifest sha256 recorded during export"
                    )
                target = self._safe_join(frozen_tmp, rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                if sha256_file(target) != digest:
                    raise SandboxCallFailed(f"frozen copy of {rel} failed its own hash check")
                total += len(data)
        except Exception:
            shutil.rmtree(frozen_tmp, ignore_errors=True)
            raise

        body = {
            "schema": 1,
            "kind": "exam_submission",
            "authoritative": True,
            "artifact_dir": "frozen",
            "session_id": rec["session_id"],
            "sandbox_id": rec.get("sandbox_id"),
            "image": rec.get("image"),
            "exported_at": manifest.get("exported_at"),
            "frozen_at": utcnow(),
            "mode": mode,
            "complete": bool(manifest.get("complete")),
            "file_count": len(entries),
            "total_bytes": total,
            "files": entries,
        }
        if reason:
            body["reason"] = reason
        digest = self._canonical_digest(body)
        body["submission_id"] = f"sub-{rec['session_id']}-{digest[:12]}"
        body["submission_sha256"] = digest
        shutil.move(str(frozen_tmp), str(out_dir / "frozen"))
        self._write_json_atomic(self._submission_path(out_dir), body)
        (out_dir / "submission.sha256").write_text(digest + "\n", encoding="utf-8")
        self.audit.event(
            "submit.frozen",
            session_id=rec["session_id"],
            submission_id=body["submission_id"],
            submission_sha256=digest,
            file_count=len(entries),
            bytes=total,
            mode=mode,
            complete=body["complete"],
            reason=reason,
            artifact_dir=str(out_dir / "frozen"),
        )
        rec["submitted_at"] = body["frozen_at"]
        rec["submission_id"] = body["submission_id"]
        rec["submission_sha256"] = digest
        rec["submission_file_count"] = len(entries)
        rec["submission_complete"] = body["complete"]
        rec["submission_mode"] = mode
        self.store.save(rec)
        return {
            "session_id": rec["session_id"],
            "submission_id": body["submission_id"],
            "submission_sha256": digest,
            "artifact_dir": str(out_dir / "frozen"),
            "manifest": str(self._submission_path(out_dir)),
            "file_count": len(entries),
            "bytes": total,
            "complete": body["complete"],
            "mode": mode,
            "sealed": True,
            "already_submitted": False,
            "files": [e["relative_path"] for e in entries],
        }

    def submission(self, session_id: str) -> dict:
        """Describe the sealed artifact (grading/re-grading entry point)."""
        self._record(session_id, require_active=False)
        out_dir = self.answers_root / session_id
        if not self._submission_path(out_dir).is_file():
            raise InvalidRequest(f"no sealed submission for {session_id}")
        sub = self._load_submission(out_dir)
        return {
            "session_id": session_id,
            "sealed": True,
            "submission_id": sub.get("submission_id"),
            "submission_sha256": sub.get("submission_sha256"),
            "artifact_dir": str(out_dir / "frozen"),
            "manifest": str(self._submission_path(out_dir)),
            "file_count": sub.get("file_count"),
            "bytes": sub.get("total_bytes"),
            "complete": sub.get("complete"),
            "mode": sub.get("mode"),
            "frozen_at": sub.get("frozen_at"),
            "files": [e.get("relative_path") for e in sub.get("files") or []],
        }

    def verify_submission(self, session_id: str) -> dict:
        """Recompute the sealed artifact: content hash, every file, no extras."""
        self._record(session_id, require_active=False)
        return self.verify_sealed_directory(self.answers_root / session_id, session_id)

    @classmethod
    def verify_sealed_directory(cls, out_dir: Path, session_id: str) -> dict:
        """Verify the same seal on a live session or a standalone grading host."""
        sub_path = cls._submission_path(out_dir)
        if not sub_path.is_file():
            raise InvalidRequest(
                f"no sealed submission for {session_id} (only a draft export exists)"
            )
        sub = cls._load_submission(out_dir)
        problems: list[str] = []
        if int(sub.get("schema") or 0) != 1:
            problems.append(f"unsupported schema {sub.get('schema')!r}")
        if sub.get("kind") != "exam_submission":
            problems.append(f"unexpected kind {sub.get('kind')!r}")
        if not sub.get("authoritative"):
            problems.append("artefact is not marked authoritative")
        if sub.get("session_id") != session_id or sub.get("artifact_dir") != "frozen":
            problems.append("session or artifact directory mismatch")
        stored = str(sub.get("submission_sha256") or "")
        body = {k: v for k, v in sub.items() if k not in ("submission_id", "submission_sha256")}
        recomputed = cls._canonical_digest(body)
        if stored != recomputed:
            problems.append("submission.json content hash does not match its own sha256")
        seal_file = out_dir / "submission.sha256"
        if seal_file.is_file():
            listed = seal_file.read_text(encoding="utf-8").strip()
            if listed != stored:
                problems.append("submission.sha256 does not match submission.json")

        frozen = out_dir / "frozen"
        expected = {str(e.get("relative_path")): e for e in sub.get("files") or []}
        mismatches: list[dict] = []
        missing: list[str] = []
        checked = 0
        actual_total = 0
        actual: set[str] = set()
        if frozen.is_dir():
            for path in frozen.rglob("*"):
                if path.is_file():
                    actual.add(path.relative_to(frozen).as_posix())
        for rel in sorted(expected):
            entry = expected[rel]
            try:
                path = cls._safe_join(frozen, rel)
            except ExamError as exc:
                mismatches.append({"path": rel, "reason": exc.message})
                continue
            if not path.is_file():
                missing.append(rel)
                continue
            digest = sha256_file(path)
            size = path.stat().st_size
            actual_total += size
            checked += 1
            if digest != entry.get("sha256") or size != int(entry.get("size", -1)):
                mismatches.append(
                    {
                        "path": rel,
                        "expected": entry.get("sha256"),
                        "actual": digest,
                        "expected_size": entry.get("size"),
                        "actual_size": size,
                    }
                )
        extra = sorted(actual - set(expected))
        if extra:
            problems.append(f"{len(extra)} unexpected file(s) inside frozen/")
        if sub.get("file_count") is not None and int(sub.get("file_count")) != len(expected):
            problems.append("file_count does not match the file list")
        if sub.get("total_bytes") is not None and int(sub.get("total_bytes")) != actual_total:
            problems.append("total_bytes does not match the frozen files")
        ok = (
            not problems
            and not mismatches
            and not missing
            and not extra
            and (checked > 0 or int(sub.get("file_count") or 0) == 0)
        )
        return {
            "session_id": session_id,
            "sealed": True,
            "ok": ok,
            "checked": checked,
            "expected": len(expected),
            "mismatches": mismatches,
            "missing": missing,
            "extra": extra,
            "problems": problems,
            "submission_id": sub.get("submission_id"),
            "submission_sha256": recomputed,
            "stored_sha256": stored,
            "complete": bool(sub.get("complete")),
            "file_count": sub.get("file_count"),
            "bytes": sub.get("total_bytes"),
            "manifest": str(sub_path),
            "artifact_dir": str(frozen),
        }

    # --------------------------------------------------------------- destroy
    def destroy(self, session_id: str, *, force_reason: str | None = None) -> dict:
        rec = self._record(session_id, require_active=False)
        if rec.get("status") == "destroyed":
            return {
                "session_id": session_id,
                "already_destroyed": True,
                "destroyed_at": rec.get("destroyed_at"),
            }
        sandbox_id = rec.get("sandbox_id")
        # Never destroy a sandbox whose answer sheet has not been exported:
        # destroying first loses the exam irrecoverably (review #3 H5).
        # An override exists for setup/teardown but requires a written reason,
        # which is recorded in the audit log - it is never silent.
        manifest_path = self.answers_root / session_id / "manifest.json"
        gate_problem = None
        if not manifest_path.is_file():
            gate_problem = f"no exported answer sheet ({manifest_path} missing)"
        else:
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if int(manifest.get("file_count") or 0) <= 0:
                    gate_problem = "the exported answer sheet is empty"
            except json.JSONDecodeError as exc:
                gate_problem = f"answer manifest is corrupt: {exc}"
        sub_path = self.answers_root / session_id / "submission.json"
        if sub_path.is_file():
            # The sealed artifact supersedes the draft gate: an empty/incomplete
            # draft is fine if the authoritative submission verifies. A sealed
            # artefact that no longer verifies must not be destroyed quietly.
            sealed = self.verify_submission(session_id)
            if sealed.get("ok"):
                if gate_problem == "the exported answer sheet is empty":
                    gate_problem = None
            else:
                gate_problem = "the sealed submission no longer verifies (" + ", ".join(
                    sealed.get("problems") or ["hash mismatch"]
                ) + ")"
        elif gate_problem is None and manifest_path.is_file():
            self.audit.event(
                "destroy.unsealed_submission",
                session_id=session_id,
                manifest=str(manifest_path),
                note="draft export only; grading must read a sealed submission",
            )
        if gate_problem is not None:
            if not (force_reason or "").strip():
                raise InvalidRequest(
                    f"refusing to destroy {session_id}: {gate_problem}. "
                    "Run `examctl export` first, or pass --force-reason '<why>' "
                    "for a setup/teardown sandbox (the reason is audited)."
                )
            self.audit.event(
                "destroy.forced",
                session_id=session_id,
                sandbox_id=sandbox_id,
                reason=force_reason.strip(),
                gate_problem=gate_problem,
            )
        self.audit.event("destroy.request", session_id=session_id, sandbox_id=sandbox_id)
        self.backend.destroy(sandbox_id)
        gone, detail = self._await_gone(sandbox_id, timeout_seconds=45)
        rec["status"] = "destroyed" if gone else "destroy-unverified"
        rec["destroyed_at"] = utcnow()
        rec["destroy_verified"] = gone
        self.store.save(rec)
        self.audit.event("destroy.ok", session_id=session_id, sandbox_id=sandbox_id, verified=gone)
        if not gone:
            raise ResidueDetected(
                f"sandbox {sandbox_id} was not confirmed gone after destroy",
                detail={"session_id": session_id, "last_observed": detail},
            )
        return {
            "session_id": session_id,
            "sandbox_id": sandbox_id,
            "destroyed_at": rec["destroyed_at"],
            "confirmed_gone": True,
            "detail": detail,
        }

    def _await_gone(self, sandbox_id: str, *, timeout_seconds: int) -> tuple[bool, dict]:
        deadline = time.monotonic() + timeout_seconds
        last = {}
        while time.monotonic() < deadline:
            try:
                state = self.backend.state(sandbox_id)
                last = {"state": state.state}
                if state.state.lower() in ("terminated", "destroyed", "failed", "notfound"):
                    return True, last
            except SessionNotFound:
                return True, {"state": "not-found"}
            except ExamError as exc:
                # A backend that answers "no such sandbox" is the good case.
                text = (exc.message + json.dumps(exc.detail)).lower()
                if "not found" in text or "404" in text or "no such" in text:
                    return True, {"state": "not-found"}
                last = {"error": exc.message}
            time.sleep(1.5)
        return False, last or {"state": "still-present-after-timeout"}

    # --------------------------------------------------------------- residue
    def verify_residue(self, session_id: str) -> dict:
        rec = self._record(session_id, require_active=False)
        checks: list[dict] = []
        sandbox_id = rec.get("sandbox_id")

        # 1. Server-side: the sandbox must not be listed anymore.
        listed_ids: list[str] = []
        list_error = None
        try:
            listed_ids = [s.sandbox_id for s in self.backend.list_managed()]
        except ExamError as exc:
            list_error = exc.to_json()
        checks.append(
            {
                "name": "not_in_server_list",
                "expected": "sandbox id absent from exam-managed sandboxes",
                "observed": {"present": sandbox_id in listed_ids, "listed": listed_ids, "error": list_error},
                "pass": list_error is None and sandbox_id not in listed_ids,
            }
        )

        # 2. Server-side: get-by-id must fail / report a terminal state.
        state_ok = False
        observed_state = None
        try:
            st = self.backend.state(sandbox_id)
            observed_state = st.state
            state_ok = st.state.lower() in ("terminated", "destroyed", "failed")
        except ExamError as exc:
            text = (exc.message + json.dumps(exc.detail)).lower()
            state_ok = any(t in text for t in ("not found", "404", "no such"))
            observed_state = {"error": exc.message}
        checks.append(
            {
                "name": "backend_state_terminal",
                "expected": "no running sandbox object for this session",
                "observed": observed_state,
                "pass": state_ok,
            }
        )

        # 3. Docker-side: no container/volume/network carrying the sandbox id.
        docker = self._docker_residue(sandbox_id)
        matches = docker.get("matches") or {}
        has_matches = any(bool(v) for v in matches.values())
        docker_ok = bool(docker.get("available")) and not has_matches
        checks.append(
            {
                "name": "no_docker_objects",
                "expected": "no container/volume/network referencing this sandbox id",
                "observed": docker,
                # Fail closed: if we cannot look, we cannot claim the sandbox is gone.
                "pass": docker_ok,
                "note": None if docker.get("available") else "docker CLI unavailable: cannot verify, treated as failure",
            }
        )

        # 4. The answer artifact must be real, not just a directory. A sealed
        # submission counts even when it is intentionally empty (operator seal
        # of a lost/frozen candidate): that is evidence, not a missing sheet.
        answers_dir = self.answers_root / session_id
        manifest_path = answers_dir / "manifest.json"
        submission_path = answers_dir / "submission.json"
        manifest: dict = {}
        manifest_error = None
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            manifest_error = f"{type(exc).__name__}: {exc}"
        file_count = int(manifest.get("file_count") or 0)
        sealed_info = None
        sealed_error = None
        if submission_path.is_file():
            try:
                sealed_info = json.loads(submission_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                sealed_error = f"{type(exc).__name__}: {exc}"
        if sealed_info is not None:
            preserved = True
            detail_note = "sealed submission present (0 files = intentional abnormal seal)" if int(
                sealed_info.get("file_count") or 0
            ) == 0 else "sealed submission present"
        else:
            preserved = manifest_path.is_file() and file_count > 0
            detail_note = None
        checks.append(
            {
                "name": "answers_preserved",
                "expected": "a sealed submission OR an exported answer sheet with at least one file",
                "observed": {
                    "path": str(answers_dir),
                    "manifest": str(manifest_path),
                    "file_count": file_count,
                    "submission": str(submission_path) if submission_path.is_file() else None,
                    "submission_id": (sealed_info or {}).get("submission_id"),
                    "submission_file_count": (sealed_info or {}).get("file_count"),
                    "error": manifest_error or sealed_error,
                    "note": detail_note,
                },
                "pass": preserved,
            }
        )

        ok = all(c["pass"] for c in checks)
        result = {
            "session_id": session_id,
            "sandbox_id": sandbox_id,
            "status": rec.get("status"),
            "checks": checks,
            "ok": ok,
        }
        if list_error:
            result["list_error"] = list_error
        if not ok:
            raise ResidueDetected(
                f"residue detected for session {session_id}",
                detail={"checks": checks},
            ) from None
        return result

    def _docker_residue(self, sandbox_id: str | None) -> dict:
        """Best-effort read-only Docker check. Fixed argv, sanitised token."""
        from .hostinspect import docker_objects_matching

        if not sandbox_id:
            return {"available": False, "reason": "no sandbox id recorded"}
        token = "".join(ch for ch in sandbox_id if ch.isalnum() or ch in "-_")
        if not token:
            return {"available": False, "reason": "sandbox id had no safe characters"}
        return docker_objects_matching(token[:12])

    # ------------------------------------------------------------- isolation
    def verify_isolation(self, session_id: str, *, mock_service: str | None = None) -> dict:
        rec = self._record(session_id)
        live = self._live(rec)
        try:
            live.put_file(probes.PROBE_PATH, probes.PROBE_SOURCE.encode("utf-8"), mode=755)  # octal-string form; see osb_backend.put_file
            result = live.exec(
                ["python3", probes.PROBE_PATH],
                cwd="/tmp",
                timeout_seconds=120,
            )
        finally:
            live.close()

        raw = None
        checks: list[dict] = []
        parse_error = None
        if result.exit_code not in (0, None):
            parse_error = f"probe exited {result.exit_code}: {result.stderr[:400]}"
        else:
            try:
                raw = probes.parse_probe_output(result.stdout)
                checks = probes.summarize(raw, mock_service=mock_service)
            except probes.ProbeError as exc:
                parse_error = str(exc)
        decisive = [c for c in checks if not c.get("informational")]
        ok = bool(decisive) and all(c["pass"] for c in decisive)
        self.audit.event(
            "verify_isolation",
            session_id=session_id,
            ok=ok,
            checks=len(checks),
            parse_error=parse_error,
        )
        return {
            "session_id": session_id,
            "ok": ok,
            "checks": checks,
            "raw": raw,
            "parse_error": parse_error,
            "note": "sandbox-reported observation; the authoritative verdict comes from tests/acceptance.py",
        }

    # ----------------------------------------------------------------- prune
    def verify_answers(self, session_id: str) -> dict:
        """Re-verify the authoritative answer sheet on the host side.

        If the session has a sealed submission, only the frozen artifact is
        checked (that is what grading and re-grading must read). A draft export
        (no seal yet) is still checked for compatibility, but reported as
        `sealed: false` so nobody mistakes it for a graded artifact.
        """
        rec = self._record(session_id, require_active=False)
        out_dir = self.answers_root / session_id
        if self._submission_path(out_dir).is_file():
            result = self.verify_submission(session_id)
            self.audit.event(
                "verify_answers",
                session_id=session_id,
                ok=result["ok"],
                checked=result["checked"],
                mismatches=len(result["mismatches"]),
                missing=len(result["missing"]),
                extra=len(result["extra"]),
                sealed=True,
                submission_sha256=result.get("submission_sha256"),
            )
            return result

        manifest_path = out_dir / "manifest.json"
        if not manifest_path.is_file():
            raise InvalidRequest(f"no exported answer sheet for {session_id}")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InvalidRequest(f"answer manifest is corrupt: {exc}") from exc

        checked = 0
        mismatches: list[dict] = []
        missing: list[str] = []
        expected = 0
        for entry in manifest.get("files") or []:
            rel = entry.get("relative_path")
            if not rel:
                continue
            expected += 1
            try:
                path = self._safe_join(out_dir / "files", rel)
            except ExamError as exc:
                mismatches.append({"path": rel, "reason": exc.message})
                continue
            if not path.is_file():
                missing.append(rel)
                continue
            actual = sha256_file(path)
            checked += 1
            if actual != entry.get("sha256"):
                mismatches.append(
                    {"path": rel, "expected": entry.get("sha256"), "actual": actual}
                )
        files_dir = out_dir / "files"
        actual_files = set()
        if files_dir.is_dir():
            for path in files_dir.rglob("*"):
                if path.is_file():
                    actual_files.add(path.relative_to(files_dir).as_posix())
        expected_files = {
            str(e.get("relative_path")) for e in manifest.get("files") or [] if e.get("relative_path")
        }
        extra = sorted(actual_files - expected_files)
        ok = not mismatches and not missing and not extra and checked > 0
        self.audit.event(
            "verify_answers",
            session_id=session_id,
            ok=ok,
            checked=checked,
            mismatches=len(mismatches),
            missing=len(missing),
            extra=len(extra),
            sealed=False,
        )
        return {
            "session_id": session_id,
            "sealed": False,
            "ok": ok,
            "checked": checked,
            "expected": expected,
            "mismatches": mismatches,
            "missing": missing,
            "extra": extra,
            "manifest": str(manifest_path),
            "note": "draft export only: no sealed submission exists, so this is not a "
                    "graded artifact; run `examctl submit` to freeze it",
        }

    # ----------------------------------------------------------------- prune
    def prune(self, *, apply: bool = False, force_confirm: str | None = None) -> dict:
        managed = self.backend.list_managed()
        records = {r.get("sandbox_id"): r for r in self.store.list()}
        orphans = [s for s in managed if s.sandbox_id not in records or records[s.sandbox_id].get("status") != "active"]
        # Destroying "orphans" is destructive and, if the state store was lost,
        # every running exam sandbox looks like an orphan. Require an explicit
        # confirmation string before anything is destroyed.
        if apply and orphans and force_confirm != "DESTROY-ORPHANS":
            raise InvalidRequest(
                f"prune --apply would destroy {len(orphans)} sandbox(es) with no active "
                "session record. Re-run with --force-confirm DESTROY-ORPHANS only after "
                "checking the list (and after exporting every live candidate's answers).",
                detail={"orphans": [s.sandbox_id for s in orphans]},
            )
        removed = []
        if apply:
            for state in orphans:
                try:
                    self.backend.destroy(state.sandbox_id)
                    removed.append(state.sandbox_id)
                    self.audit.event("prune.destroy", session_id=None, sandbox_id=state.sandbox_id)
                except ExamError as exc:
                    removed.append({"sandbox_id": state.sandbox_id, "error": exc.message})
        return {
            "managed": [s.sandbox_id for s in managed],
            "orphans": [s.sandbox_id for s in orphans],
            "applied": apply,
            "removed": removed,
        }