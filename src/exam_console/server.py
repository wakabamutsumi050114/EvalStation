"""Local HTTP front end for the exam sandbox operator console.

Security posture (documented in docs/07-操作台前端.md §5.1):

* binds 127.0.0.1 only - there is deliberately no flag to change the address;
* every write request needs the ``X-Exam-Console: 1`` header *and* a JSON
  content type, so a cross-site form/fetch cannot reach it;
* ``Host`` and ``Origin`` are allow-listed (DNS-rebinding / CSRF);
* no CORS headers are ever emitted;
* a strict CSP forbids inline script/style, so even a rendering bug cannot
  turn candidate-controlled text into executable script;
* it never executes anything on the host - every data operation goes through
  ``examctl.ExamService`` and therefore into a sandbox.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from examctl.errors import ExamError

from . import __version__
from .api import ApiError, ConsoleApi, RawResponse, Request

DEFAULT_PORT = 18124
MAX_BODY_BYTES = 64 * 1024 * 1024
CSP = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'none'"
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_FILES = {
    "/mark.svg": ("mark.svg", "image/svg+xml"),
    "/lite": ("models.html", "text/html; charset=utf-8"),
    "/models": ("models.html", "text/html; charset=utf-8"),
    "/models.js": ("models.js", "application/javascript; charset=utf-8"),
    "/models.css": ("models.css", "text/css; charset=utf-8"),
    "/station": ("station.html", "text/html; charset=utf-8"),
    "/practice": ("practice.html", "text/html; charset=utf-8"),
    "/station.js": ("station.js", "application/javascript; charset=utf-8"),
    "/practice.js": ("practice.js", "application/javascript; charset=utf-8"),
    "/glyphs.js": ("glyphs.js", "application/javascript; charset=utf-8"),
    "/station.css": ("station.css", "text/css; charset=utf-8"),
    "/practice.css": ("practice.css", "text/css; charset=utf-8"),

    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/batch.js": ("batch.js", "application/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/batch.css": ("batch.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}

# (method, compiled pattern, ConsoleApi handler name)
ROUTES: list[tuple[str, re.Pattern, str]] = [
    ("GET", re.compile(r"^/api/examiner/history$"), "examiner_history"),
    ("GET", re.compile(r"^/api/examiner/(?P<batch>[0-9a-f]{16})$"), "examiner_batch"),
    ("GET", re.compile(r"^/api/examiner$"), "examiner_status"),
    ("POST", re.compile(r"^/api/models$"), "models_control"),
    ("GET", re.compile(r"^/api/race$"), "race_status"),
    ("POST", re.compile(r"^/api/race$"), "race_control"),
    ("GET", re.compile(r"^/api/station$"), "station_summary"),
    ("POST", re.compile(r"^/api/station/plan$"), "station_plan"),
    ("GET", re.compile(r"^/api/health$"), "health"),
    ("GET", re.compile(r"^/api/selftest$"), "selftest"),
    ("GET", re.compile(r"^/api/sessions$"), "sessions_list"),
    ("POST", re.compile(r"^/api/sessions$"), "sessions_create"),
    ("GET", re.compile(r"^/api/sessions/(?P<id>[^/]+)$"), "session_detail"),
    ("DELETE", re.compile(r"^/api/sessions/(?P<id>[^/]+)$"), "session_destroy"),
    ("POST", re.compile(r"^/api/sessions/(?P<id>[^/]+)/exec$"), "session_exec"),
    ("GET", re.compile(r"^/api/sessions/(?P<id>[^/]+)/files$"), "session_files"),
    ("GET", re.compile(r"^/api/sessions/(?P<id>[^/]+)/file$"), "session_file_read"),
    ("PUT", re.compile(r"^/api/sessions/(?P<id>[^/]+)/file$"), "session_file_write"),
    ("POST", re.compile(r"^/api/sessions/(?P<id>[^/]+)/import$"), "session_import"),
    ("POST", re.compile(r"^/api/sessions/(?P<id>[^/]+)/export$"), "session_export"),
    ("GET", re.compile(r"^/api/sessions/(?P<id>[^/]+)/answers$"), "session_answers"),
    ("GET", re.compile(r"^/api/sessions/(?P<id>[^/]+)/answers/file$"), "session_answer_file"),
    ("POST", re.compile(r"^/api/sessions/(?P<id>[^/]+)/verify-answers$"), "session_verify_answers"),
    ("POST", re.compile(r"^/api/sessions/(?P<id>[^/]+)/verify-residue$"), "session_verify_residue"),
    ("POST", re.compile(r"^/api/sessions/(?P<id>[^/]+)/verify-isolation$"), "session_verify_isolation"),
    ("GET", re.compile(r"^/api/packages$"), "packages_list"),
    ("PUT", re.compile(r"^/api/packages/(?P<name>[^/]+)$"), "package_upload"),
    ("DELETE", re.compile(r"^/api/packages/(?P<name>[^/]+)$"), "package_delete"),
    ("GET", re.compile(r"^/api/orphans$"), "orphans_list"),
    ("POST", re.compile(r"^/api/orphans$"), "orphans_destroy"),
    ("GET", re.compile(r"^/api/audit$"), "audit"),
    ("GET", re.compile(r"^/api/batch$"), "batch_state"),
    ("GET", re.compile(r"^/api/batch/postcheck$"), "batch_postcheck"),
    ("POST", re.compile(r"^/api/batch/prepare$"), "batch_prepare"),
    ("POST", re.compile(r"^/api/batch/teardown$"), "batch_teardown"),
    ("POST", re.compile(r"^/api/batch/preflight$"), "batch_preflight"),
    ("POST", re.compile(r"^/api/batch/handoff$"), "batch_handoff"),
    ("GET", re.compile(r"^/api/batch/jobs/(?P<job>[^/]+)$"), "batch_job"),
]

# examctl error code -> HTTP status
STATUS_BY_CODE = {
    "INVALID_REQUEST": 400,
    "POLICY_VIOLATION": 403,
    "SESSION_NOT_FOUND": 404,
    "BUDGET_EXCEEDED": 429,
    "RESIDUE_DETECTED": 409,
    "SANDBOX_CALL_FAILED": 502,
    "SANDBOX_UNAVAILABLE": 503,
    "EXAM_LOCKED": 403,
}

WRITE_METHODS = ("POST", "PUT", "DELETE", "PATCH")


def _is_binary_upload(method: str, path: str) -> bool:
    return method == "PUT" and re.match(r"^/api/packages/[^/]+$", path) is not None


class ConsoleServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        api: ConsoleApi,
        *,
        verbose: bool = True,
        lite: bool = False,
    ) -> None:
        super().__init__(address, ConsoleHandler)
        self.api = api
        self.verbose = verbose
        self.lite = lite
        self.host = address[0]
        self.port = address[1]
        self.allowed_hosts = {
            f"127.0.0.1:{self.port}",
            f"localhost:{self.port}",
            f"[::1]:{self.port}",
        }
        self.allowed_origins = {
            f"http://127.0.0.1:{self.port}",
            f"http://localhost:{self.port}",
            f"http://[::1]:{self.port}",
        }


class ConsoleHandler(BaseHTTPRequestHandler):
    server: ConsoleServer
    protocol_version = "HTTP/1.1"
    server_version = f"exam-console/{__version__}"
    sys_version = ""
    # Bound a stalled connection (uploads/reads), including the socket kept open
    # between keep-alive requests. Long exec calls are not affected: the timeout
    # applies to blocking socket I/O, not to handler compute time.
    timeout = 300

    # ------------------------------------------------------------- http verbs
    def do_GET(self):  # noqa: N802 - stdlib naming
        self._handle("GET")

    def do_POST(self):  # noqa: N802
        self._handle("POST")

    def do_PUT(self):  # noqa: N802
        self._handle("PUT")

    def do_DELETE(self):  # noqa: N802
        self._handle("DELETE")

    def do_OPTIONS(self):  # noqa: N802
        # No CORS: an OPTIONS probe gets a plain 405 with no allow headers.
        self._send_json(405, {"ok": False, "error": {"code": "METHOD_NOT_ALLOWED", "message": "no CORS support", "detail": {}}})

    # --------------------------------------------------------------- plumbing
    def log_message(self, fmt, *args):  # noqa: A003 - stdlib signature
        # Keep stdlib's access log out of the console's own stderr format.
        pass

    def _security_headers(self) -> None:
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")

    def _send_json(self, status: int, payload: dict, *, extra: tuple[tuple[str, str], ...] = ()) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, status: int, data: bytes, content_type: str, extra: tuple[tuple[str, str], ...] = ()) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _reject(
        self,
        status: int,
        code: str,
        message: str,
        detail: dict | None = None,
        *,
        close: bool = False,
    ) -> None:
        if close:
            # The request body was not consumed, so this connection must not be
            # reused for another request.
            self.close_connection = True
        self._send_json(status, {"ok": False, "error": {"code": code, "message": message, "detail": detail or {}}})

    def _read_body(self) -> bytes:
        """Read the request body. Raises ApiError (and marks the connection unusable)."""
        # chunked bodies are refused outright: this server only speaks
        # Content-Length, and silently ignoring a chunked body would leave the
        # remaining bytes in the socket to be parsed as the next request.
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            raise ApiError(
                400,
                "INVALID_REQUEST",
                "Transfer-Encoding is not supported; send a Content-Length body",
            )
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return b""
        try:
            length = int(raw_length)
        except ValueError:
            self.close_connection = True
            raise ApiError(400, "INVALID_REQUEST", "Content-Length is not an integer")
        if length < 0:
            self.close_connection = True
            raise ApiError(400, "INVALID_REQUEST", "Content-Length is negative")
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            raise ApiError(
                413,
                "PAYLOAD_TOO_LARGE",
                f"request body is {length} bytes, above the console cap {MAX_BODY_BYTES}",
            )
        if length == 0:
            return b""
        data = self.rfile.read(length)
        if len(data) != length:
            self.close_connection = True
            raise ApiError(400, "INVALID_REQUEST", "request body ended early")
        return data

    def _drain_body(self) -> None:
        """Consume the body of a request we are about to reject (keep-alive safety)."""
        raw_length = self.headers.get("Content-Length") or "0"
        try:
            length = int(raw_length)
        except ValueError:
            self.close_connection = True
            return
        if length <= 0:
            return
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            return
        try:
            self.rfile.read(length)
        except OSError:
            self.close_connection = True

    # ---------------------------------------------------------------- routing
    def _handle(self, method: str) -> None:
        started = time.monotonic()
        split = urlsplit(self.path)
        raw_path = split.path or "/"
        status = 500

        host = (self.headers.get("Host") or "").lower()
        if host not in self.server.allowed_hosts:
            status = 421
            self._reject(
                421,
                "BAD_HOST",
                f"unexpected Host header {host!r}; this console only answers on 127.0.0.1/localhost",
                detail={"allowed": sorted(self.server.allowed_hosts)},
                close=method in WRITE_METHODS,
            )
            self._log(method, raw_path, status, started)
            return

        if self.server.lite and not (
            (method == "GET" and raw_path in {"/lite", "/models.js", "/models.css", "/mark.svg", "/favicon.svg"})
            or (method == "POST" and raw_path == "/api/models")
        ):
            self._reject(404, "LITE_ONLY", "轻量模式仅开放模型管理和单次测评。", close=True)
            return

        if method in WRITE_METHODS:
            origin = (self.headers.get("Origin") or "").lower()
            if origin and origin not in self.server.allowed_origins:
                status = 403
                self._reject(
                    403, "BAD_ORIGIN", f"cross-origin write rejected (Origin: {origin})", close=True
                )
                self._log(method, raw_path, status, started)
                return
            if self.headers.get("X-Exam-Console") != "1":
                status = 403
                self._reject(
                    403,
                    "CSRF_REJECTED",
                    "write requests must carry the X-Exam-Console: 1 header",
                    close=True,
                )
                self._log(method, raw_path, status, started)
                return
            content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if _is_binary_upload(method, raw_path):
                if content_type != "application/octet-stream":
                    status = 403
                    self._reject(
                        403,
                        "BAD_CONTENT_TYPE",
                        "package upload must be application/octet-stream",
                        close=True,
                    )
                    self._log(method, raw_path, status, started)
                    return
            elif content_type != "application/json":
                status = 403
                self._reject(
                    403,
                    "BAD_CONTENT_TYPE",
                    "write requests must be application/json",
                    detail={"got": content_type or "(missing)"},
                    close=True,
                )
                self._log(method, raw_path, status, started)
                return

        if raw_path == "/api" or raw_path.startswith("/api/"):
            if self._batch_locked(method, raw_path):
                self._drain_body()
                status = 403
                self._reject(
                    403,
                    "EXAM_LOCKED",
                    "a batch is prepared: single-session writes are locked until teardown",
                    detail={"batch": True},
                )
                self._log(method, raw_path, status, started)
                return
            self._handle_api(method, raw_path, split.query, started)
            return

        if method != "GET":
            status = 405
            self._reject(
                405, "METHOD_NOT_ALLOWED", f"{method} is not allowed on {raw_path}", close=True
            )
            self._log(method, raw_path, status, started)
            return
        self._serve_static(raw_path, started)

    def _batch_locked(self, method: str, path: str) -> bool:
        """Block single-session writes while a prepared batch exists.

        The batch endpoints themselves are exempt (they are how the operator gets
        in and out); everything that can touch a candidate sandbox is refused.
        The lock is derived from state/batch/current.json, so it survives a
        console restart and lifts when teardown removes that file.
        """
        if method not in WRITE_METHODS:
            return False
        races = getattr(self.server.api, "races", None)
        if path != "/api/race" and races and races.active():
            return True
        if path == "/api/batch" or path.startswith("/api/batch/"):
            return False
        try:
            active = self.server.api.batch.active()
        except Exception:
            return False
        if not active:
            return False
        return path.startswith(("/api/sessions", "/api/packages", "/api/orphans"))

    def _handle_api(self, method: str, path: str, query: str, started: float) -> None:
        allowed: list[str] = []
        for route_method, pattern, handler_name in ROUTES:
            match = pattern.match(path)
            if not match:
                continue
            allowed.append(route_method)
            if route_method != method:
                # Keep scanning: another route may serve this method on the same
                # path (e.g. GET and DELETE on /api/sessions/{id}).
                continue
            params = {key: unquote(value) for key, value in match.groupdict().items()}
            try:
                if path in ("/api/models","/api/race"):
                    n=self.headers.get("Content-Length","0")
                    if not n.isascii() or not n.isdecimal() or len(n)>6 or int(n)>32768:
                        self._reject(413,"TOO_LARGE","Configuration exceeds 32 KiB",close=True)
                        return
                body = self._read_body()
            except ApiError as exc:
                self._reject(exc.status, exc.code, exc.message, exc.detail)
                self._log(method, path, exc.status, started)
                return
            request = Request(
                method=method,
                path=path,
                query=parse_qs(query, keep_blank_values=True),
                body=body,
                headers={k.lower(): v for k, v in self.headers.items()},
                params=params,
            )
            self._invoke(method, path, handler_name, request, started)
            return

        self._drain_body()
        if allowed:
            self._reject(
                405,
                "METHOD_NOT_ALLOWED",
                f"{method} is not allowed on {path}",
                detail={"allowed": sorted(set(allowed))},
            )
            self._log(method, path, 405, started)
            return
        self._reject(404, "NOT_FOUND", f"no such API endpoint: {path}")
        self._log(method, path, 404, started)

    def _invoke(self, method: str, path: str, handler_name: str, request: Request, started: float) -> None:
        handler = getattr(self.server.api, handler_name)
        try:
            result = handler(request)
        except ApiError as exc:
            self._reject(exc.status, exc.code, exc.message, exc.detail)
            self._log(method, path, exc.status, started)
            return
        except ExamError as exc:
            status = STATUS_BY_CODE.get(exc.code, 500)
            self._send_json(status, {"ok": False, "error": exc.to_json()})
            self._log(method, path, status, started)
            return
        except Exception as exc:  # noqa: BLE001 - never leak a traceback to the client
            if path in ("/api/models","/api/race"):
                self._reject(500,"INTERNAL","Local operation failed. Check status before retrying.")
                self._log(method,path,500,started)
                return
            traceback.print_exc(file=sys.stderr)
            self._reject(500, "INTERNAL", f"{type(exc).__name__}: {exc}")
            self._log(method, path, 500, started)
            return

        if isinstance(result, RawResponse):
            self._send_bytes(200, result.data, result.content_type, result.headers)
        else:
            self._send_json(200, result)
        self._log(method, path, 200, started)

    def _serve_static(self, path: str, started: float) -> None:
        mapping = STATIC_FILES.get(path)
        if mapping is None:
            self._reject(404, "NOT_FOUND", "static asset not found")
            self._log("GET", path, 404, started)
            return
        filename, content_type = mapping
        target = STATIC_DIR / filename
        if not target.is_file():
            self._reject(
                503,
                "FRONTEND_NOT_BUILT",
                f"static asset missing: {target} (the console API still works)",
            )
            self._log("GET", path, 503, started)
            return
        self._send_bytes(200, target.read_bytes(), content_type)
        self._log("GET", path, 200, started)

    # ------------------------------------------------------------------- log
    def _log(self, method: str, path: str, status: int, started: float) -> None:
        if not self.server.verbose:
            return
        elapsed_ms = int((time.monotonic() - started) * 1000)
        sys.stderr.write(f"[console] {method:<6} {path:<48} {status} {elapsed_ms}ms\n")
        sys.stderr.flush()


# ---------------------------------------------------------------------- main
def _build_api(args) -> ConsoleApi:
    return ConsoleApi(
        port=args.port,
        policy_path=args.policy,
        state_dir=args.state_dir,
        answers_dir=args.answers_dir,
        domain=args.domain,
        protocol=args.protocol,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="exam_console",
        description="Local operator console for the exam sandbox environment (binds 127.0.0.1 only)",
    )
    parser.add_argument("--port", type=int, default=int(os.environ.get("EXAM_CONSOLE_PORT", DEFAULT_PORT)))
    parser.add_argument("--policy", default=None, help="exam policy JSON (default: config/exam-policy.json)")
    parser.add_argument("--state-dir", default=None)
    parser.add_argument(
        "--answers-dir", default=os.environ.get("EXAM_ANSWERS_DIR") or None
    )
    parser.add_argument("--domain", default=None, help="OpenSandbox server host:port")
    parser.add_argument("--protocol", default="http", choices=["http", "https"])
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--version", action="version", version=f"exam-console {__version__}")
    args = parser.parse_args(argv)

    try:
        api = _build_api(args)
    except ExamError as exc:
        print(f"exam-console: cannot start: {exc.message}", file=sys.stderr)
        return 1

    try:
        httpd = ConsoleServer(("127.0.0.1", args.port), api, verbose=not args.quiet)
    except OSError as exc:
        print(f"exam-console: cannot bind 127.0.0.1:{args.port}: {exc}", file=sys.stderr)
        return 1

    backend = api.service.backend
    print(f"exam-console {__version__}")
    print(f"  url        http://127.0.0.1:{args.port}")
    print(f"  sandbox    {backend.protocol}://{backend.domain}  (api key: {'set' if backend.api_key else 'NOT SET'})")
    print(f"  project    {api.project_root}")
    print(f"  policy     {api.service.policy.version}  image={api.service.policy.image}")
    print(f"  bind       127.0.0.1 only (no LAN, no sandbox access)")
    try:
        health = backend.health()
        state = "healthy" if health.get("healthy") else "UNHEALTHY"
        print(f"  server     {state} {health.get('status', '')}")
    except ExamError as exc:
        print(f"  server     UNREACHABLE ({exc.message})")
    print("  ctrl-c to stop")
    sys.stdout.flush()

    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nexam-console: stopping")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
