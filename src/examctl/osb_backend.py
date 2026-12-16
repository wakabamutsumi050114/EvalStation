"""OpenSandbox-backed implementation of the exam sandbox backend.

This is the ONLY place in the project that talks to the sandbox runtime. Every
method either returns data from OpenSandbox or raises one of the errors in
``errors.py``. Nothing here can execute on the host.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from datetime import timedelta

from .backend import CreateSpec, ExecResult, FileEntry, SandboxState
from .errors import (
    InvalidRequest,
    PolicyViolation,
    SandboxCallFailed,
    SandboxUnavailable,
)

# Imported lazily so that `examctl --help` and policy checks still work on a
# machine where the SDK is not installed yet.
_SDK = None


def _sdk():
    global _SDK
    if _SDK is None:
        try:
            import opensandbox  # noqa: F401
            from opensandbox import SandboxManagerSync, SandboxSync
            from opensandbox.config import ConnectionConfigSync
            from opensandbox.models.execd import RunCommandOpts
            from opensandbox.models.filesystem import DirectoryListEntry, WriteEntry
            from opensandbox.models.sandboxes import (
                LifecycleHook,
                NetworkPolicy,
                NetworkRule,
                SandboxFilter,
                SandboxLifecycle,
            )
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise SandboxUnavailable(
                "the opensandbox Python SDK is not installed in this interpreter",
                detail={"hint": "pip install 'opensandbox==1.2.1' inside WSL2 Ubuntu"},
            ) from exc
        _SDK = {
            "SandboxSync": SandboxSync,
            "SandboxManagerSync": SandboxManagerSync,
            "ConnectionConfigSync": ConnectionConfigSync,
            "RunCommandOpts": RunCommandOpts,
            "DirectoryListEntry": DirectoryListEntry,
            "WriteEntry": WriteEntry,
            "NetworkPolicy": NetworkPolicy,
            "NetworkRule": NetworkRule,
            "SandboxFilter": SandboxFilter,
            "LifecycleHook": LifecycleHook,
            "SandboxLifecycle": SandboxLifecycle,
        }
    return _SDK


_UNREACHABLE_MARKERS = (
    "connection",
    "connect",
    "timeout",
    "timed out",
    "transport",
    "refused",
    "unreachable",
    "resolve",
    "dns",
)


def _classify(exc: BaseException, what: str) -> Exception:
    """Map an SDK/transport exception onto the exam error taxonomy."""
    text = f"{type(exc).__name__}: {exc}"
    lowered = text.lower()
    if any(marker in lowered for marker in _UNREACHABLE_MARKERS):
        return SandboxUnavailable(
            f"{what}: sandbox backend unreachable ({type(exc).__name__})",
            detail={"reason": text[:600]},
        )
    return SandboxCallFailed(f"{what} failed ({type(exc).__name__})", detail={"reason": text[:600]})


def _iso(ts) -> str | None:
    if ts is None:
        return None
    try:
        return ts.isoformat()
    except AttributeError:
        return str(ts)


class OpenSandboxBackend:
    """Docker-backed OpenSandbox runtime, spoken to over the lifecycle API."""

    def __init__(
        self,
        *,
        domain: str,
        api_key: str | None,
        protocol: str = "http",
        request_timeout_seconds: int = 60,
    ) -> None:
        if not domain:
            raise InvalidRequest("sandbox domain must be configured (EXAM_SANDBOX_DOMAIN)")
        self.domain = domain
        self.api_key = api_key or None
        self.protocol = protocol
        self.request_timeout_seconds = request_timeout_seconds

    # ------------------------------------------------------------------ infra
    def _connection(self):
        sdk = _sdk()
        return sdk["ConnectionConfigSync"](
            domain=self.domain,
            api_key=self.api_key,
            protocol=self.protocol,
            request_timeout=timedelta(seconds=self.request_timeout_seconds),
        )

    def _health_url(self) -> str:
        return f"{self.protocol}://{self.domain}/health"

    def health(self) -> dict:
        req = urllib.request.Request(self._health_url(), method="GET")
        if self.api_key:
            req.add_header("OPEN-SANDBOX-API-KEY", self.api_key)
        try:
            # The local control plane must not depend on a system HTTP proxy.
            from urllib.parse import urlsplit
            host = urlsplit(req.full_url).hostname
            if host in ("localhost", "127.0.0.1", "::1"):
                open_request = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
            else:
                open_request = urllib.request.urlopen
            with open_request(req, timeout=10) as resp:
                body = resp.read(4096).decode("utf-8", "replace")
                status = resp.status
        except urllib.error.HTTPError as exc:
            return {
                "healthy": False,
                "status": exc.code,
                "reason": exc.reason,
                "url": self._health_url(),
                "auth_configured": bool(self.api_key),
            }
        except (urllib.error.URLError, OSError) as exc:
            raise SandboxUnavailable(
                "OpenSandbox server is not reachable",
                detail={"url": self._health_url(), "reason": str(exc)},
            ) from exc
        return {
            "healthy": 200 <= status < 300,
            "status": status,
            "url": self._health_url(),
            "body": body[:2000],
            "auth_configured": bool(self.api_key),
        }

    # --------------------------------------------------------------- lifecycle
    def create(self, spec: CreateSpec) -> str:
        sdk = _sdk()
        # Re-assert the two invariants that make this an exam sandbox. Doing it
        # here (and not only in policy.py) means a caller cannot construct a
        # CreateSpec by hand and skip them.
        if spec.approved_hosts:
            for host in spec.approved_hosts:
                if host.strip().endswith("."):
                    raise PolicyViolation(
                        f"approved host {host!r} has a trailing dot: OpenSandbox 1.2.1 "
                        "silently treats such deny/allow rules as inert (fixed only on 1.3.x)"
                    )
        policy = sdk["NetworkPolicy"](
            default_action="deny",
            egress=[
                sdk["NetworkRule"](action="allow", target=h)
                for h in spec.approved_hosts
            ]
            or None,
        )
        # NOTE: the Docker provider rejects lifecycle.preStart hooks ("only
        # lifecycle.renewalPolicy is accepted"), so the workspace directories are
        # created by the adapter right after create (see ExamService._ensure_workspace).
        try:
            sandbox = sdk["SandboxSync"].create(
                image=spec.image,
                connection_config=self._connection(),
                timeout=timedelta(seconds=spec.timeout_seconds),
                ready_timeout=timedelta(seconds=180),
                resource=dict(spec.resource),
                env=dict(spec.env),
                metadata=dict(spec.metadata),
                network_policy=policy,
                volumes=None,          # never mount host directories
                snapshot_id=None,      # never restore a previous sandbox state
                skip_health_check=False,
            )
        except Exception as exc:  # noqa: BLE001 - normalised below
            raise _classify(exc, "sandbox create") from exc
        sandbox_id = getattr(sandbox, "id", None)
        if not sandbox_id:
            raise SandboxCallFailed("sandbox create returned no sandbox id")
        try:
            sandbox.close()  # local HTTP resources only; remote sandbox stays up
        except Exception:  # noqa: BLE001 - closing must not mask success
            pass
        return sandbox_id

    def connect(self, sandbox_id: str):
        return _LiveSandbox(self, sandbox_id)

    def state(self, sandbox_id: str) -> SandboxState:
        sdk = _sdk()
        manager = sdk["SandboxManagerSync"].create(connection_config=self._connection())
        try:
            info = manager.get_sandbox_info(sandbox_id)
            return _to_state(info)
        except Exception as exc:  # noqa: BLE001
            raise _classify(exc, f"sandbox state for {sandbox_id}") from exc
        finally:
            try:
                manager.close()
            except Exception:  # noqa: BLE001
                pass

    def destroy(self, sandbox_id: str) -> None:
        sdk = _sdk()
        manager = sdk["SandboxManagerSync"].create(connection_config=self._connection())
        try:
            manager.kill_sandbox(sandbox_id)
        except Exception as exc:  # noqa: BLE001
            text = str(exc).lower()
            if "not found" in text or "404" in text:
                return  # already gone counts as destroyed
            raise _classify(exc, f"sandbox destroy {sandbox_id}") from exc
        finally:
            try:
                manager.close()
            except Exception:  # noqa: BLE001
                pass

    def list_managed(self) -> list[SandboxState]:
        sdk = _sdk()
        manager = sdk["SandboxManagerSync"].create(connection_config=self._connection())
        out: list[SandboxState] = []
        try:
            page = 1
            while page <= 50:
                paged = manager.list_sandbox_infos(
                    sdk["SandboxFilter"](page=page, page_size=100)
                )
                infos = getattr(paged, "sandbox_infos", None) or []
                for info in infos:
                    st = _to_state(info)
                    if (st.metadata or {}).get("exam.managed") == "1":
                        out.append(st)
                pagination = getattr(paged, "pagination", None)
                if pagination is None or not getattr(pagination, "has_next_page", False):
                    break
                page += 1
        except Exception as exc:  # noqa: BLE001
            raise _classify(exc, "sandbox list") from exc
        finally:
            try:
                manager.close()
            except Exception:  # noqa: BLE001
                pass
        return out


def _to_state(info) -> SandboxState:
    status = getattr(info, "status", None)
    image = getattr(info, "image", None)
    return SandboxState(
        sandbox_id=getattr(info, "id", ""),
        state=getattr(status, "state", "Unknown") if status is not None else "Unknown",
        expires_at=_iso(getattr(info, "expires_at", None)),
        created_at=_iso(getattr(info, "created_at", None)),
        image=getattr(image, "image", None) if image is not None else None,
        metadata=dict(getattr(info, "metadata", None) or {}),
    )


class _LiveSandbox:
    """A handle bound to one already-created sandbox."""

    def __init__(self, backend: OpenSandboxBackend, sandbox_id: str) -> None:
        self._backend = backend
        self.sandbox_id = sandbox_id
        self._sandbox = None

    # ------------------------------------------------------------------ setup
    def _sb(self):
        if self._sandbox is None:
            sdk = _sdk()
            try:
                self._sandbox = sdk["SandboxSync"].connect(
                    self.sandbox_id,
                    connection_config=self._backend._connection(),
                    connect_timeout=timedelta(seconds=60),
                )
            except Exception as exc:  # noqa: BLE001
                raise _classify(exc, f"connect to sandbox {self.sandbox_id}") from exc
        return self._sandbox

    # --------------------------------------------------------------- commands
    def exec(
        self,
        argv: list[str],
        *,
        cwd: str | None,
        timeout_seconds: int,
        env: dict[str, str] | None = None,
    ) -> ExecResult:
        if not argv or not all(isinstance(a, str) for a in argv):
            raise InvalidRequest("exec argv must be a non-empty list of strings")
        # execd v1.1.0 does NOT support native argv execution (the server rejects
        # RunCommandRequest.Command being absent), so hand it a properly quoted
        # single command string. shlex.join keeps every argument as one token, so
        # no caller-controlled string can break out of its quoting.
        import shlex

        command = shlex.join(argv)
        sdk = _sdk()
        opts = sdk["RunCommandOpts"](
            working_directory=cwd,
            timeout=timedelta(seconds=timeout_seconds),
            envs=env or None,
        )
        started = time.monotonic()
        try:
            result = self._sb().commands.run(command, opts=opts)
        except Exception as exc:  # noqa: BLE001
            text = str(exc).lower()
            if "timeout" in text or "timed out" in text or "deadline" in text:
                return ExecResult(
                    exit_code=124,  # conventional "timed out" code, like coreutils timeout
                    stdout="",
                    stderr=f"command exceeded {timeout_seconds}s and was stopped",
                    duration_ms=timeout_seconds * 1000,
                    timed_out=True,
                )
            raise _classify(exc, "command execution") from exc

        stdout = _join_messages(getattr(getattr(result, "logs", None), "stdout", None))
        stderr = _join_messages(getattr(getattr(result, "logs", None), "stderr", None))
        if not stderr:
            err = getattr(result, "error", None)
            if err is not None:
                stderr = str(getattr(err, "value", "") or "")
        exit_code = getattr(result, "exit_code", None)
        if exit_code is None:
            err = getattr(result, "error", None)
            if err is not None:
                exit_code = getattr(err, "exit_code", None)
        complete = getattr(result, "complete", None)
        duration_ms = int(getattr(complete, "execution_time_in_millis", 0) or 0)
        wall_ms = int((time.monotonic() - started) * 1000)
        if duration_ms <= 0:
            duration_ms = wall_ms

        # MEASURED: when execd kills a command (deadline or OOM) it reports
        # exit_code=-1, stderr="-1" and duration 0. It does NOT raise and does
        # NOT set a timeout flag, so infer it here from the local wall clock:
        # a kill that lands at (or after) the deadline is a timeout.
        if exit_code in (None, -1):
            if wall_ms >= timeout_seconds * 800:
                return ExecResult(
                    exit_code=124,
                    stdout=stdout,
                    stderr=stderr.strip() not in ("", "-1")
                    and stderr
                    or f"command exceeded {timeout_seconds}s and was stopped",
                    duration_ms=duration_ms,
                    timed_out=True,
                )
            if stderr.strip() == "-1":
                stderr = "command was killed inside the sandbox (signal); no output"
        return ExecResult(
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_ms=duration_ms,
        )

    # ------------------------------------------------------------------ files
    def put_file(self, dest: str, data: bytes, *, mode: int = 644) -> None:
        # NOTE: execd parses this field as an OCTAL STRING, while the SDK sends
        # the int in decimal. Passing 0o644 therefore becomes "420" and 0o755
        # becomes "493" ("9" is not an octal digit) and the upload 500s.
        # Pass the octal-looking decimal (644 / 755) to get the intended bits.
        sdk = _sdk()
        try:
            self._sb().files.write_files(
                [sdk["WriteEntry"](path=dest, data=bytes(data), mode=mode)]
            )
        except Exception as exc:  # noqa: BLE001
            raise _classify(exc, f"upload to {dest}") from exc

    def get_file(self, src: str) -> bytes:
        try:
            data = self._sb().files.read_bytes(src)
        except Exception as exc:  # noqa: BLE001
            raise _classify(exc, f"download of {src}") from exc
        if isinstance(data, (bytes, bytearray)):
            return bytes(data)
        if isinstance(data, str):  # pragma: no cover - defensive
            return data.encode("utf-8")
        raise SandboxCallFailed(f"download of {src} returned unexpected type {type(data)!r}")

    def list_dir(self, path: str) -> list[FileEntry]:
        sdk = _sdk()
        try:
            entries = self._sb().files.list_directory(
                sdk["DirectoryListEntry"](path=path, depth=1)
            )
        except Exception as exc:  # noqa: BLE001
            raise _classify(exc, f"list of {path}") from exc
        out: list[FileEntry] = []
        for entry in entries or []:
            out.append(
                FileEntry(
                    path=getattr(entry, "path", ""),
                    entry_type=getattr(entry, "entry_type", None),
                    size=int(getattr(entry, "size", 0) or 0),
                )
            )
        return out

    def metrics(self) -> dict:
        try:
            m = self._sb().get_metrics()
        except Exception as exc:  # noqa: BLE001
            raise _classify(exc, "metrics") from exc
        return {
            "cpu_count": getattr(m, "cpu_count", None),
            "cpu_used_percentage": getattr(m, "cpu_used_percentage", None),
            "memory_total_mib": getattr(m, "memory_total_in_mib", None),
            "memory_used_mib": getattr(m, "memory_used_in_mib", None),
        }

    def close(self) -> None:
        if self._sandbox is not None:
            try:
                self._sandbox.close()
            except Exception:  # noqa: BLE001
                pass
            self._sandbox = None


def _join_messages(messages) -> str:
    """Rebuild command output from execd's per-line message list.

    MEASURED: execd sends one message per output LINE and strips the trailing
    newline ("printf 'a\\nb\\n'" arrives as ["a","b"]). A plain "".join() would
    glue lines together, so restore the separators; if a message already carries
    its own newlines (fragments), keep them and do not add another.
    """
    if not messages:
        return ""
    parts: list[str] = []
    for msg in messages:
        text = getattr(msg, "text", None)
        if text is None and isinstance(msg, dict):
            text = msg.get("text")
        if text:
            parts.append(str(text))
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    out: list[str] = []
    for part in parts:
        out.append(part)
        if not part.endswith("\n"):
            out.append("\n")
    return "".join(out).rstrip("\n")


def dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _shquote(value: str) -> str:
    """Single-quote a path for the pre_start shell command."""
    import shlex

    return shlex.quote(value)