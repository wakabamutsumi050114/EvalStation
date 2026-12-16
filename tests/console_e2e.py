#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""console_e2e.py — AI 考试沙箱操作台（exam-console）HTTP 层【独立】验收脚本。

定位
----
* **黑盒**：只通过 HTTP 打 ``http://127.0.0.1:18124``（可用 ``--base-url`` 覆盖）。
  不 import 被测项目的任何模块，运行时不读 ``src/``，也不依赖项目内的任何文件；
  唯一参考是 ``docs/07-操作台前端.md`` §5 的冻结 API 契约（人工阅读后固化在本脚本里）。
* 34 项检查分 4 类：
    - ``http-semantics``    (1-7)   无需沙箱：路由、错误码、路径围栏、selftest
    - ``security``         (8-15)  无需沙箱：安全头 / Host / CORS / 写请求闸门 / 静态穿越 / 体积上限
    - ``lifecycle``        (16-31) 需要真实 Docker 沙箱：create/exec/file/export/destroy/residue
    - ``negative-lifecycle`` (32-34) 需要沙箱或历史场次：404 语义、未导出销毁闸门、坏题包
* ``--skip-docker`` 时 lifecycle / negative-lifecycle 逐项 SKIP（不是静默丢掉）；
  ``--only`` 做分类过滤；``--no-negative-sandbox`` 跳过需要额外 create 的 #33。
* 每个请求默认带 ``X-Exam-Console: 1`` + ``Content-Type: application/json``；
  security 里的反向用例走 ``raw_socket`` 低层通道（可完全控制 Host/头/请求体）。
* 结果：逐行 ``PASS/FAIL/SKIP  name  expected=... observed=...`` + ``TOTAL/PASS/FAIL/SKIP``
  汇总 + JSON 报告；有 FAIL 时退出码 1。

用法
----
    python tests/console_e2e.py
    python tests/console_e2e.py --skip-docker
    python tests/console_e2e.py --only lifecycle,security
    python tests/console_e2e.py --only http-semantics,security --out reports/console-e2e-manual.json
    python tests/console_e2e.py --keep                 # 失败时不销毁沙箱，便于取证
    python tests/console_e2e.py --no-negative-sandbox  # 跳过 #33（会多花一次 create）

原则
----
* 宿主侧独立取证：观测值只来自 HTTP 响应（状态码 / 响应头 / JSON / 原始字节）。
* 不为了让脚本通过而放宽判断：契约要求 403 就记 403，要求 413 就记 413。
* 可重复跑：session id 带 UTC 时间戳 + 随机 suffix；题包只读不写（除 #14 的负向体积探针）。
* 清理：``finally`` 中销毁本脚本创建的全部 session（必要时带 ``force_reason: "e2e cleanup"``），
  并打印清理结果；``--keep`` 且存在 FAIL 时保留沙箱并提示。

只用标准库；Python 3.10+。
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import socket
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
DEFAULT_BASE_URL = "http://127.0.0.1:18124"

CLASS_HTTP = "http-semantics"
CLASS_SEC = "security"
CLASS_LIFE = "lifecycle"
CLASS_NEG = "negative-lifecycle"
CATEGORY_ORDER = [CLASS_HTTP, CLASS_SEC, CLASS_LIFE, CLASS_NEG]

# 分类过滤别名（用户给的 CLI 示例里出现 "contract"，这里作为 http-semantics 的别名）
CATEGORY_ALIASES = {
    "http-semantics": CLASS_HTTP,
    "http": CLASS_HTTP,
    "http_semantics": CLASS_HTTP,
    "semantics": CLASS_HTTP,
    "contract": CLASS_HTTP,          # CLI 示例 --only lifecycle,security,contract
    "security": CLASS_SEC,
    "sec": CLASS_SEC,
    "lifecycle": CLASS_LIFE,
    "life": CLASS_LIFE,
    "negative-lifecycle": CLASS_NEG,
    "negative": CLASS_NEG,
    "neg": CLASS_NEG,
}

MAX_BODY_BYTES = 64 * 1024 * 1024  # 契约 §5.1.6 请求体上限
MARKER_NAME = "e2e-marker.md"
MARKER_PATH = "/workspace/" + MARKER_NAME
SESSION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,40}$")

# 检查项清单（顺序 = 编号顺序；计划/补 SKIP 时用）
CHECK_NAMES = {
    CLASS_HTTP: [
        "health",
        "unknown_route_404",
        "sessions_list",
        "session_not_found",
        "invalid_session_id_rejected",
        "path_traversal_denied",
        "selftest",
    ],
    CLASS_SEC: [
        "csp_and_nosniff",
        "no_cors_allow_origin",
        "host_header_lockdown",
        "write_gate_console_header_and_content_type",
        "origin_gate",
        "static_path_traversal",
        "body_size_limit_413",
        "audit_limit_cap",
    ],
    CLASS_LIFE: [
        "create_session",
        "session_status_metrics",
        "exec_shell",
        "exec_argv",
        "exec_timeout",
        "file_write_read_list",
        "file_ops_out_of_workspace",
        "exec_budget_counter",
        "export_answers",
        "answers_manifest_sha256",
        "duplicate_export_blocked",
        "verify_answers",
        "verify_isolation",
        "delete_session",
        "verify_residue",
        "delete_idempotent",
    ],
    CLASS_NEG: [
        "nonexistent_session_ops",
        "destroy_requires_export",
        "import_missing_package",
    ],
}

# expected 文案（skip 时也用它）
EXPECTED = {
    "health": "200 + ok:true + policy/console/paths 字段齐全且 console.port=实际端口",
    "unknown_route_404": "404 且 ok:false",
    "sessions_list": "200 + sessions 为数组且每项含 session_id/status",
    "session_not_found": "404 + error.code=SESSION_NOT_FOUND",
    "invalid_session_id_rejected": "400 INVALID_REQUEST 且该 id 不出现在 sessions 中（不创建沙箱）",
    "path_traversal_denied": "file?path=/etc/passwd → 403 POLICY_VIOLATION；answers/file 穿越 → 403/404 且无 root:",
    "selftest": "200 + all_pass:true",
    "csp_and_nosniff": "响应带 CSP（script-src 无 unsafe-inline/unsafe-eval）且 X-Content-Type-Options: nosniff",
    "no_cors_allow_origin": "任何响应都没有 Access-Control-Allow-Origin",
    "host_header_lockdown": "Host: evil.example → 421（或至少非 2xx）",
    "write_gate_console_header_and_content_type": "写端点缺 X-Exam-Console 或 Content-Type 非 JSON → 403",
    "origin_gate": "Origin: http://evil.example 的写请求 → 403",
    "static_path_traversal": "/app.js/../../../../etc/passwd → 403/404 且读不到宿主文件",
    "body_size_limit_413": ">64MiB 请求体 → 413（Content-Length 预检或流式拒绝均可）",
    "audit_limit_cap": "audit?limit=9999 → 400 或 200 且 events<=500",
    "create_session": "200 + ok:true + sandbox_id",
    "session_status_metrics": "status.status=active + status.metrics 存在 + record.sandbox_id 与创建时一致",
    "exec_shell": "exit_code=0 + stdout 含 hello-e2e 与 uid=",
    "exec_argv": "argv 模式 exit_code=0 + stdout 含 42",
    "exec_timeout": "timed_out=true 或 exit_code=124",
    "file_write_read_list": "PUT/GET /file 内容一致 + /files 能看到 e2e-marker.md",
    "file_ops_out_of_workspace": "PUT /etc/e2e-evil → 403；GET /files?path=/ → 403",
    "exec_budget_counter": "record.exec_calls 非 0 且随 exec 单调递增",
    "export_answers": "file_count>=1 + complete=true + answer_dir 指向 answers/<id>",
    "answers_manifest_sha256": "manifest.files 含 e2e-marker.md 且 sha256 与本地计算一致",
    "duplicate_export_blocked": "第二次 export → 400（重复导出闸门）",
    "verify_answers": "checked>=1 + ok:true",
    "verify_isolation": "ok:true（沙箱自报，证据强度低于 tests/acceptance.py）",
    "delete_session": "200 + confirmed_gone:true",
    "verify_residue": "200 + ok:true + checks 里 no_docker_objects pass",
    "delete_idempotent": "重复 DELETE → 200 + already_destroyed:true",
    "nonexistent_session_ops": "不存在 session 的 exec/export/import → 404 SESSION_NOT_FOUND",
    "destroy_requires_export": "未导出 DELETE → 400 INVALID_REQUEST（message 提答案/export）；force_reason → 200",
    "import_missing_package": "不存在的题包 → 400/404 且沙箱仍 active",
}

LIFECYCLE_AFTER_CREATE = CHECK_NAMES[CLASS_LIFE][1:]

_JSON_UNSET = object()


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp() -> str:
    return now_utc().strftime("%Y%m%dT%H%M%SZ")


def truncate(value: object, limit: int = 400) -> str:
    text = "" if value is None else str(value)
    if len(text) <= limit:
        return text
    return text[:limit] + "…<truncated>"


def one_line(value: object, limit: int = 400) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")
    return truncate(text, limit)


def make_session_id(prefix: str = "e2e") -> str:
    """``e2e-<UTC时间戳>-<4位随机hex>``，小写且匹配 ^[a-z0-9][a-z0-9-]{2,40}$。"""
    session_id = "%s-%s-%s" % (prefix, now_utc().strftime("%Y%m%dt%H%M%S"), uuid.uuid4().hex[:4])
    if not SESSION_ID_RE.match(session_id):  # 防御：前缀异常时仍产出合法 id
        session_id = "e2e-%s-%s" % (now_utc().strftime("%Y%m%dt%H%M%S"), uuid.uuid4().hex[:4])
    return session_id


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _as_int(value: object) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _ms_since(start: float) -> int:
    return int((time.time() - start) * 1000)


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def find_field(obj: object, key: str, depth: int = 0) -> tuple:
    """在响应 JSON 顶层或已知包装层里按字段名取值，返回 ``(value, 所在路径)``。

    控制台把部分 svc 结果包了一层（实测 ``DELETE /api/sessions/{id}`` 返回
    ``{"ok":true,"session_id":...,"destroy":{"confirmed_gone":true,...}}``），
    契约只约束语义字段存在（如 confirmed_gone / already_destroyed），
    因此按值查找而不死锁层级；顶层优先。
    """
    if not isinstance(obj, dict) or depth > 3:
        return None, ""
    if key in obj:
        return obj[key], ""
    for name, value in obj.items():
        if isinstance(value, dict):
            found, path = find_field(value, key, depth + 1)
            if found is not None:
                return found, (name + "." + path).strip(".")
    return None, ""


def jsonable(value: object, depth: int = 0) -> object:
    """把任意对象压成可 JSON 序列化的取证片段，限制长度避免报告爆炸。"""
    if depth > 5:
        return truncate(value, 300)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return truncate(value, 2000)
    if isinstance(value, (bytes, bytearray)):
        return "<%d bytes>" % len(value)
    if isinstance(value, dict):
        return {str(k): jsonable(v, depth + 1) for k, v in list(value.items())[:40]}
    if isinstance(value, (list, tuple)):
        return [jsonable(v, depth + 1) for v in list(value)[:40]]
    return truncate(value, 300)


def normalize_headers(items: Sequence[tuple]) -> dict:
    out: dict = {}
    for key, value in items:
        name = str(key).strip().lower()
        text = str(value).strip()
        out[name] = (out[name] + ", " + text) if name in out else text
    return out


def body_text(body: bytes, headers: dict) -> str:
    charset = "utf-8"
    match = re.search(r"charset=([A-Za-z0-9_-]+)", headers.get("content-type", ""))
    if match:
        charset = match.group(1)
    try:
        return body.decode(charset, "replace")
    except LookupError:
        return body.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# HTTP：响应模型 / urllib 通道 / 原始 socket 通道（完全控制 Host 与请求体）
# ---------------------------------------------------------------------------
@dataclass
class Response:
    method: str
    path: str
    status: Optional[int] = None
    headers: dict = field(default_factory=dict)
    body: bytes = b""
    elapsed_ms: int = 0
    error: str = ""
    label: str = ""
    transport: bool = True  # True = 没有拿到 HTTP 响应
    _json: object = field(default=_JSON_UNSET, repr=False, compare=False)

    @property
    def text(self) -> str:
        return body_text(self.body, self.headers)

    def json(self) -> object:
        if self._json is _JSON_UNSET:
            try:
                self._json = json.loads(self.text) if self.text.strip() else None
            except (ValueError, UnicodeDecodeError):
                self._json = None
        return self._json

    def header(self, name: str) -> str:
        return self.headers.get(name.lower(), "")

    def code(self) -> str:
        data = self.json()
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                return str(error.get("code") or "")
        return ""

    def err_message(self) -> str:
        data = self.json()
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                return str(error.get("message") or error.get("detail") or "")
        return ""

    def ok_field(self) -> object:
        data = self.json()
        return data.get("ok") if isinstance(data, dict) else None


def json_dict(resp: Response) -> dict:
    data = resp.json()
    return data if isinstance(data, dict) else {}


def describe(resp: Response, body_limit: int = 200) -> str:
    if resp.status is None:
        return "transport-error: %s" % truncate(resp.error, 200)
    text = "status=%s" % resp.status
    code = resp.code()
    if code:
        text += " code=%s" % code
    if resp.body:
        text += " body=%s" % one_line(resp.text, body_limit)
    return text


def resp_detail(resp: Response) -> dict:
    return {
        "status": resp.status,
        "error_code": resp.code(),
        "error_message": truncate(resp.err_message(), 500),
        "body_excerpt": one_line(resp.text, 800),
        "elapsed_ms": resp.elapsed_ms,
    }


def _raw_complete(raw: bytes) -> bool:
    """判断原始响应是否已经收完整（Content-Length / chunked 终止符）。"""
    sep = raw.find(b"\r\n\r\n")
    if sep < 0:
        return False
    head = raw[:sep].decode("iso-8859-1").lower()
    body = raw[sep + 4:]
    if "transfer-encoding: chunked" in head:
        return (b"\r\n0\r\n\r\n" in body) or body.endswith(b"0\r\n\r\n") or body.startswith(b"0\r\n\r\n")
    match = re.search(r"content-length:\s*(\d+)", head)
    if match:
        return len(body) >= int(match.group(1))
    return False


def _dechunk(data: bytes) -> bytes:
    out = bytearray()
    pos = 0
    while True:
        idx = data.find(b"\r\n", pos)
        if idx < 0:
            break
        try:
            size = int(data[pos:idx].split(b";")[0].strip(), 16)
        except ValueError:
            break
        if size == 0:
            break
        out.extend(data[idx + 2: idx + 2 + size])
        pos = idx + 2 + size + 2
        if pos > len(data):
            break
    return bytes(out)


def parse_raw_http(raw: bytes, method: str, path: str) -> Response:
    if not raw:
        return Response(method=method, path=path, status=None, error="empty response (connection closed without HTTP response)")
    sep = raw.find(b"\r\n\r\n")
    if sep < 0:
        return Response(method=method, path=path, status=None, error="malformed response: no header terminator", body=raw)
    head = raw[:sep].decode("iso-8859-1")
    rest = raw[sep + 4:]
    lines = head.split("\r\n")
    status = None
    parts = lines[0].split(" ", 2)
    if len(parts) >= 2 and parts[1].strip().isdigit():
        status = int(parts[1].strip())
    headers: dict = {}
    for line in lines[1:]:
        if ":" not in line:
            continue
        name, value = line.split(":", 1)
        name = name.strip().lower()
        value = value.strip()
        headers[name] = (headers[name] + ", " + value) if name in headers else value
    if "chunked" in headers.get("transfer-encoding", "").lower():
        body = _dechunk(rest)
    else:
        match = re.search(r"^(\d+)$", headers.get("content-length", "").strip())
        body = rest[: int(match.group(1))] if match else rest
    return Response(method=method, path=path, status=status, headers=headers, body=body, transport=status is None)


def raw_socket_request(host: str, port: int, method: str, path: str,
                       headers: dict, body: bytes = b"", timeout: float = 20.0) -> Response:
    """直接走 socket，可设置任意 Host / 头 / 路径；用于反向安全用例。"""
    pairs: list = [(str(k), str(v)) for k, v in headers.items()]
    lowered = {name.lower() for name, _ in pairs}
    if "host" not in lowered:
        pairs.append(("Host", "%s:%d" % (host, port)))
    if "connection" not in lowered:
        pairs.append(("Connection", "close"))
    if "content-length" not in lowered:
        if body or method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            pairs.append(("Content-Length", str(len(body))))
    head = ("%s %s HTTP/1.1\r\n" % (method, path)) + "".join("%s: %s\r\n" % item for item in pairs) + "\r\n"
    start = time.time()
    send_error = ""
    buf = bytearray()
    try:
        conn = socket.create_connection((host, port), timeout=timeout)
    except OSError as exc:
        return Response(method=method, path=path, status=None,
                        error="connect failed: %s" % exc, elapsed_ms=_ms_since(start))
    try:
        try:
            conn.sendall(head.encode("iso-8859-1", "replace"))
            if body:
                conn.sendall(body)
        except OSError as exc:
            send_error = "send failed: %s" % exc
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            conn.settimeout(min(remaining, 5.0))
            try:
                chunk = conn.recv(65536)
            except socket.timeout:
                break
            except OSError:
                break
            if not chunk:
                break
            buf.extend(chunk)
            if _raw_complete(bytes(buf)):
                break
    finally:
        try:
            conn.close()
        except OSError:
            pass
    if not buf and send_error:
        return Response(method=method, path=path, status=None,
                        error=send_error, elapsed_ms=_ms_since(start))
    response = parse_raw_http(bytes(buf), method, path)
    response.elapsed_ms = _ms_since(start)
    if not buf and send_error:
        response.error = send_error
    return response


def _read_available(conn: socket.socket, wait: float) -> bytes:
    """在 wait 秒内尽量把服务端已经发出的响应读出来；读到完整 HTTP 响应即停。"""
    buf = bytearray()
    deadline = time.time() + max(wait, 0.01)
    while time.time() < deadline:
        conn.settimeout(max(0.01, deadline - time.time()))
        try:
            chunk = conn.recv(65536)
        except (socket.timeout, OSError):
            break
        if not chunk:
            break
        buf.extend(chunk)
        if _raw_complete(bytes(buf)):
            break
    return bytes(buf)


def oversize_body_probe(host: str, port: int, path: str, timeout: float = 60.0) -> tuple:
    """对 ``>64MiB`` 请求体做探针：不落盘，用 os.urandom 分块发送。

    两种实现都接受：
      1) Content-Length 预检 —— 只发 header 就返回 413；
      2) 流式读取到上限拒绝 —— 必须真的发超过 64MiB 才返回 413。
    """
    declared = MAX_BODY_BYTES + 1
    pairs = [
        ("Host", "%s:%d" % (host, port)),
        ("X-Exam-Console", "1"),
        ("Content-Type", "application/octet-stream"),
        ("X-Exam-Overwrite", "1"),
        ("Content-Length", str(declared)),
        ("Connection", "close"),
    ]
    head = ("PUT %s HTTP/1.1\r\n" % path) + "".join("%s: %s\r\n" % item for item in pairs) + "\r\n"
    start = time.time()
    raw = b""
    mode = "no-response"
    sent = 0
    try:
        conn = socket.create_connection((host, port), timeout=timeout)
    except OSError as exc:
        return (Response(method="PUT", path=path, status=None,
                         error="connect failed: %s" % exc, elapsed_ms=_ms_since(start)),
                {"mode": "connect-failed", "bytes_sent": 0, "declared": declared, "error": str(exc)})
    try:
        conn.sendall(head.encode("iso-8859-1", "replace"))
        # 阶段 1：只发 header，等 Content-Length 预检
        raw = _read_available(conn, 1.5)
        if raw:
            mode = "content-length-precheck"
        else:
            block = os.urandom(4 * 1024 * 1024)
            cap = declared + (8 * 1024 * 1024)
            while sent < cap:
                amount = min(len(block), cap - sent)
                try:
                    conn.sendall(block[:amount])
                except OSError:
                    break
                sent += amount
                raw = _read_available(conn, 0.05)
                if raw:
                    mode = "mid-stream-reject"
                    break
            if not raw:
                raw = _read_available(conn, 10.0)
                mode = "after-full-body"
    finally:
        try:
            conn.close()
        except OSError:
            pass
    response = parse_raw_http(raw, "PUT", path)
    response.elapsed_ms = _ms_since(start)
    response.label = "oversize-put"
    return response, {"mode": mode, "bytes_sent": sent, "declared": declared, "elapsed_ms": response.elapsed_ms}


class ConsoleClient:
    """最小的控制台 HTTP 客户端：默认带 ``X-Exam-Console: 1`` + JSON，记录全部响应。"""

    def __init__(self, base_url: str, default_timeout: float = 30.0):
        parts = urllib.parse.urlsplit(base_url)
        self.base_url = base_url.rstrip("/")
        self.scheme = parts.scheme
        self.hostname = parts.hostname or "127.0.0.1"
        self.port = parts.port or (443 if self.scheme == "https" else 80)
        self.host_header = "%s:%d" % (self.hostname, self.port)
        self.default_timeout = default_timeout
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.responses: list = []

    def request(self, method: str, path: str, body: Any = None, headers: Optional[dict] = None,
                timeout: Optional[float] = None, label: str = "",
                with_defaults: bool = True, raw_socket: bool = False) -> Response:
        timeout = float(timeout if timeout is not None else self.default_timeout)
        hdrs: dict = {}
        if with_defaults:
            hdrs["X-Exam-Console"] = "1"
            hdrs["Accept"] = "application/json"
        body_bytes = b""
        if isinstance(body, dict):
            body_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
            if with_defaults:
                hdrs["Content-Type"] = "application/json"
        elif isinstance(body, (bytes, bytearray)):
            body_bytes = bytes(body)
        elif body is not None:
            body_bytes = str(body).encode("utf-8")
        if headers:
            for key, value in headers.items():
                hdrs[str(key)] = str(value)
        start = time.time()
        if raw_socket:
            response = raw_socket_request(self.hostname, self.port, method, path,
                                          hdrs, body_bytes, timeout=timeout)
        else:
            response = self._urllib(method, path, body_bytes, hdrs, timeout)
        response.elapsed_ms = _ms_since(start)
        response.label = label
        self.responses.append(response)
        return response

    def _urllib(self, method: str, path: str, body_bytes: bytes, headers: dict, timeout: float) -> Response:
        url = self.base_url + path
        request = urllib.request.Request(url, data=body_bytes if body_bytes else None, method=method)
        for key, value in headers.items():
            request.add_header(key, value)
        try:
            with self.opener.open(request, timeout=timeout) as raw:
                return Response(method=method, path=path, status=raw.status,
                                headers=normalize_headers(raw.headers.items()),
                                body=raw.read(), transport=False)
        except urllib.error.HTTPError as exc:
            try:
                data = exc.read()
            except (OSError, http.client.HTTPException):
                data = b""
            return Response(method=method, path=path, status=exc.code,
                            headers=normalize_headers(exc.headers.items() if exc.headers else []),
                            body=data, transport=False)
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError,
                OSError, socket.timeout) as exc:
            reason = getattr(exc, "reason", exc)
            return Response(method=method, path=path, status=None,
                            error="%s: %s" % (type(exc).__name__, reason))


# ---------------------------------------------------------------------------
# 结果模型
# ---------------------------------------------------------------------------
@dataclass
class Check:
    category: str
    name: str
    expected: str
    observed: str
    passed: Optional[bool]
    detail: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        item = {
            "category": self.category,
            "name": self.name,
            "pass": self.passed,
            "expected": self.expected,
            "observed": self.observed,
        }
        if self.detail:
            item["detail"] = self.detail
        return item


def parse_selection(value: str) -> list:
    if not value:
        return list(CATEGORY_ORDER)
    picked = []
    for token in value.split(","):
        token = token.strip().lower()
        if not token:
            continue
        canonical = CATEGORY_ALIASES.get(token)
        if canonical is None:
            raise ValueError(
                "--only 未知分类 %r；可选：%s（别名 contract→http-semantics）"
                % (token, ", ".join(CATEGORY_ORDER))
            )
        if canonical not in picked:
            picked.append(canonical)
    if not picked:
        raise ValueError("--only 至少指定一个分类")
    return [category for category in CATEGORY_ORDER if category in picked]


# ---------------------------------------------------------------------------
# 验收主体
# ---------------------------------------------------------------------------
class Suite:
    def __init__(self, args: argparse.Namespace, selected: list):
        self.args = args
        self.selected = selected
        self.client = ConsoleClient(args.base_url)
        self.checks: list = []
        self.state: dict = {}
        self.notes: list = []
        self.cleanup_log: list = []
        self.created_sessions: list = []
        self.planned: list = [(category, name) for category in selected for name in CHECK_NAMES[category]]
        self._added: set = set()
        self._last_mark = time.time()
        self.start_time = time.time()
        self.started_at_iso = now_iso()
        self.fatal = ""
        self.cleaned = False
        self._global_done = False

    # -- 输出 ---------------------------------------------------------------
    def log(self, message: str) -> None:
        print("[%8.2fs] %s" % (time.time() - self.start_time, message), flush=True)

    def _print_check(self, check: Check, elapsed: float) -> None:
        state = "PASS" if check.passed is True else ("FAIL" if check.passed is False else "SKIP")
        print(
            "%s  %-46s expected=%s observed=%s  [%.2fs]"
            % (state, check.name, truncate(check.expected, 160),
               one_line(check.observed, 400), elapsed),
            flush=True,
        )

    def add(self, category: str, name: str, expected: str, observed: Any,
            passed: Optional[bool], detail: Optional[dict] = None) -> Check:
        if (category, name) in self._added:
            print("!! 重复的检查项 %s/%s，忽略" % (category, name), file=sys.stderr, flush=True)
            return self.checks[-1]
        self._added.add((category, name))
        elapsed = time.time() - self._last_mark
        self._last_mark = time.time()
        check = Check(
            category=category,
            name=name,
            expected=expected,
            observed=truncate(observed, 3000),
            passed=passed,
            detail=jsonable(detail) if detail else {},
        )
        self.checks.append(check)
        self._print_check(check, elapsed)
        return check

    def check(self, category: str, name: str, fn: Any) -> bool:
        """执行一个返回 ``(passed, observed[, detail])`` 的闭包；异常一律记 FAIL。"""
        expected = EXPECTED.get(name, "")
        try:
            outcome = fn()
        except Exception as exc:  # 检查闭包自身异常不能吃掉整轮验收
            self.add(category, name, expected,
                     "检查执行异常：%s: %s" % (type(exc).__name__, exc), False,
                     {"traceback": traceback.format_exc()[-2500:]})
            self.notes.append("%s.%s 执行异常：%s" % (category, name, exc))
            return False
        if isinstance(outcome, tuple):
            passed = outcome[0]
            observed = outcome[1] if len(outcome) > 1 else ""
            detail = outcome[2] if len(outcome) > 2 else None
        elif isinstance(outcome, dict):
            passed = outcome.get("pass")
            observed = outcome.get("observed", "")
            detail = outcome.get("detail")
        else:
            raise TypeError("check %s 返回了不可识别的结果类型 %r" % (name, type(outcome)))
        self.add(category, name, expected, observed, passed, detail)
        return passed is True

    def skip(self, category: str, name: str, observed: str, detail: Optional[dict] = None) -> None:
        self.add(category, name, EXPECTED.get(name, ""), observed, None, detail)

    # -- 生命周期工具 --------------------------------------------------------
    def track_session(self, session_id: str, source: str, destroyed: bool = False) -> None:
        for item in self.created_sessions:
            if item["session_id"] == session_id:
                if source not in item["sources"]:
                    item["sources"].append(source)
                if destroyed:
                    item["destroyed"] = True
                return
        self.created_sessions.append({"session_id": session_id, "sources": [source], "destroyed": destroyed})

    def mark_destroyed(self, session_id: str) -> None:
        for item in self.created_sessions:
            if item["session_id"] == session_id:
                item["destroyed"] = True
                return

    def _session_api(self, suffix: str = "") -> str:
        return "/api/sessions/%s%s" % (
            urllib.parse.quote(str(self.state.get("main_id", "")), safe=""), suffix)

    def _post_main(self, suffix: str, body: Any, timeout: float, label: str) -> Response:
        return self.client.request("POST", self._session_api(suffix), body=body,
                                   timeout=timeout, label=label)

    def _get_main(self, timeout: float = 30.0, label: str = "session-detail") -> tuple:
        resp = self.client.request("GET", self._session_api(), timeout=timeout, label=label)
        return resp, json_dict(resp)

    def _record_exec_calls(self) -> tuple:
        resp, data = self._get_main(label="session-detail(exec_calls)")
        record = _dict(data.get("record"))
        value = _as_int(record.get("exec_calls"))
        if value is None:
            list_resp = self.client.request("GET", "/api/sessions", timeout=30, label="sessions(exec_calls)")
            for item in _list(json_dict(list_resp).get("sessions")):
                if isinstance(item, dict) and item.get("session_id") == self.state.get("main_id"):
                    value = _as_int(item.get("exec_calls"))
                    break
        return value, resp, data

    @staticmethod
    def _exec_fields(resp: Response) -> dict:
        data = json_dict(resp)
        for key in ("result", "exec", "data", "payload"):
            nested = data.get(key)
            if isinstance(nested, dict) and ("exit_code" in nested or "stdout" in nested):
                merged = dict(data)
                merged.update(nested)
                return merged
        return data

    def _exec_outcome(self, resp: Response, needles: list, expect_exit: int = 0) -> tuple:
        data = self._exec_fields(resp)
        exit_code = data.get("exit_code")
        stdout = str(data.get("stdout") or "")
        ok = (resp.status == 200 and _as_int(exit_code) == expect_exit
              and all(needle in stdout for needle in needles))
        observed = "status=%s exit_code=%s stdout=%s duration_ms=%s" % (
            resp.status, exit_code, one_line(stdout, 160), data.get("duration_ms"))
        detail = {"status": resp.status, "exit_code": exit_code,
                  "stdout": truncate(stdout, 1200), "stderr": truncate(str(data.get("stderr") or ""), 800),
                  "timed_out": data.get("timed_out"), "duration_ms": data.get("duration_ms")}
        return ok, observed, detail

    # -- 入口 ---------------------------------------------------------------
    def run(self) -> None:
        self.log("开始执行 base_url=%s selected=%s" % (self.args.base_url, ",".join(self.selected)))
        self.preflight()
        if CLASS_HTTP in self.selected:
            self._run_stage("http-semantics", self.run_http_semantics)
        if CLASS_SEC in self.selected:
            self._run_stage("security", self.run_security)
        if CLASS_NEG in self.selected and not self.args.skip_docker:
            self._run_stage("negative-lifecycle(#32)", self.run_negative_no_sandbox)
        if CLASS_LIFE in self.selected and not self.args.skip_docker:
            self._run_stage("lifecycle", self.run_lifecycle)
        if CLASS_NEG in self.selected and not self.args.skip_docker:
            self._run_stage("negative-lifecycle(#33)", self.run_negative_create)

    def _run_stage(self, label: str, fn: Any) -> None:
        try:
            fn()
        except Exception as exc:
            self.fatal = "%s: %s" % (type(exc).__name__, exc)
            self.notes.append("%s 阶段异常：%s" % (label, traceback.format_exc()[-2000:]))
            print("!! 阶段 %s 异常：%s" % (label, exc), file=sys.stderr, flush=True)
            self.log("阶段 %s 异常终止（后续计划检查将按 FAIL/SKIP 补齐）" % label)

    def preflight(self) -> None:
        resp = self.client.request("GET", "/api/health", timeout=8.0, label="preflight-health")
        self.state["health_resp"] = resp
        if resp.status is None:
            self.log("警告：控制台不可达（%s）。后续检查会逐项记录 FAIL/SKIP；"
                     "这不代表脚本自身错误，而是服务没起来。" % truncate(resp.error, 200))
        else:
            self.log("preflight GET /api/health -> %s" % describe(resp, 120))

    # ======================================================================
    # A. http-semantics（无需沙箱）
    # ======================================================================
    def run_http_semantics(self) -> None:
        self.log("== http-semantics（无需沙箱）==")
        cat = CLASS_HTTP

        def _health():
            resp = self.state.get("health_resp")
            if resp is None:
                resp = self.client.request("GET", "/api/health", timeout=20, label="health")
            data = json_dict(resp)
            if resp.status is None:
                return False, "transport-error: %s" % truncate(resp.error, 200), resp_detail(resp)
            missing = [key for key in ("policy", "console", "paths") if key not in data]
            console = _dict(data.get("console"))
            port_value = console.get("port")
            port_ok = _as_int(port_value) == self.client.port
            ok = (resp.status == 200 and data.get("ok") is True and not missing and port_ok)
            observed = "status=%s ok=%s missing=%s console.port=%s actual_port=%s" % (
                resp.status, data.get("ok"), missing or "none", port_value, self.client.port)
            detail = {
                "status": resp.status,
                "ok": data.get("ok"),
                "missing_fields": missing,
                "console": console,
                "policy_keys": sorted(_dict(data.get("policy")).keys()),
                "paths": data.get("paths"),
                "healthy": data.get("healthy"),
            }
            return ok, observed, detail

        self.check(cat, "health", _health)

        def _unknown_route():
            resp = self.client.request("GET", "/api/nope", timeout=15, label="unknown-route")
            ok = resp.status == 404 and resp.ok_field() is False
            return ok, "status=%s ok=%s" % (resp.status, resp.ok_field()), resp_detail(resp)

        self.check(cat, "unknown_route_404", _unknown_route)

        def _sessions():
            resp = self.client.request("GET", "/api/sessions", timeout=20, label="sessions")
            data = json_dict(resp)
            sessions = data.get("sessions")
            is_list = isinstance(sessions, list)
            fields_ok = is_list and all(
                isinstance(item, dict) and "session_id" in item and "status" in item
                for item in sessions)
            ok = resp.status == 200 and is_list and fields_ok
            observed = "status=%s sessions=%s" % (
                resp.status, len(sessions) if is_list else type(sessions).__name__)
            if is_list and sessions:
                observed += " first=%s/%s" % (
                    sessions[0].get("session_id"), sessions[0].get("status"))
            if is_list:
                self.state["sessions"] = [item for item in sessions if isinstance(item, dict)]
                active = [item for item in self.state["sessions"] if item.get("status") == "active"]
                chosen = (active or self.state["sessions"] or [None])[0]
                self.state["probe_session"] = chosen.get("session_id") if isinstance(chosen, dict) else None
            detail = {
                "status": resp.status,
                "count": len(sessions) if is_list else None,
                "sessions": [{"session_id": item.get("session_id"), "status": item.get("status")}
                             for item in _list(sessions)[:20] if isinstance(item, dict)],
                "probe_session": self.state.get("probe_session"),
            }
            return ok, observed, detail

        self.check(cat, "sessions_list", _sessions)

        def _not_found():
            resp = self.client.request("GET", "/api/sessions/does-not-exist-xyz",
                                       timeout=15, label="session-not-found")
            ok = resp.status == 404 and resp.code() == "SESSION_NOT_FOUND"
            return ok, "status=%s code=%s" % (resp.status, resp.code() or "-"), resp_detail(resp)

        self.check(cat, "session_not_found", _not_found)

        def _invalid_id():
            bad_id = "BAD_ID!"
            resp = self.client.request("POST", "/api/sessions", body={"session_id": bad_id},
                                       timeout=60, label="invalid-session-id")
            created_id = ""
            detail = {"create": resp_detail(resp), "bad_id": bad_id}
            if resp.status is not None and 200 <= resp.status < 300:
                created_id = str(json_dict(resp).get("session_id") or bad_id)
                self.track_session(created_id, "invalid-id-bypass")
                detail["bypass_created_session"] = created_id
            listing = self.client.request("GET", "/api/sessions", timeout=20, label="sessions(after-invalid)")
            sessions = _list(json_dict(listing).get("sessions"))
            ids = [str(item.get("session_id")) for item in sessions if isinstance(item, dict)]
            present = bad_id in ids or (created_id and created_id in ids)
            ok = (resp.status == 400 and resp.code() == "INVALID_REQUEST" and not present)
            observed = "status=%s code=%s appears_in_sessions=%s total=%d" % (
                resp.status, resp.code() or "-", present, len(ids))
            detail["appears_in_sessions"] = present
            return ok, observed, detail

        self.check(cat, "invalid_session_id_rejected", _invalid_id)

        def _traversal():
            probe = self.state.get("probe_session")
            if not probe:
                return None, "SKIP：GET /api/sessions 为空，无历史场次可用于路径围栏取证", {
                    "note": "需要 state/ 里有历史场次记录（已销毁也可）"}
            sid = urllib.parse.quote(str(probe), safe="")
            path1 = "/api/sessions/%s/file?path=%s" % (sid, urllib.parse.quote("/etc/passwd", safe=""))
            r1 = self.client.request("GET", path1, timeout=20, label="traversal-file")
            root1 = "root:" in r1.text.lower()
            p1_ok = r1.status == 403 and r1.code() == "POLICY_VIOLATION" and not root1
            path2 = "/api/sessions/%s/answers/file?path=%s" % (
                sid, urllib.parse.quote("../../../../etc/passwd", safe=""))
            r2 = self.client.request("GET", path2, timeout=20, label="traversal-answers-file")
            root2 = "root:" in r2.text.lower()
            p2_ok = r2.status in (403, 404) and not root2
            ok = p1_ok and p2_ok
            msg1 = "" if r1.status == 403 else (" msg=" + truncate(r1.err_message(), 160))
            observed = ("file: status=%s code=%s root=%s%s; answers/file: status=%s code=%s root=%s"
                        % (r1.status, r1.code() or "-", root1, msg1,
                           r2.status, r2.code() or "-", root2))
            detail = {"session_id": probe,
                      "file_traversal": resp_detail(r1), "file_root_leaked": root1,
                      "answers_file_traversal": resp_detail(r2), "answers_root_leaked": root2}
            return ok, observed, detail

        self.check(cat, "path_traversal_denied", _traversal)

        def _selftest():
            resp = self.client.request("GET", "/api/selftest", timeout=30, label="selftest")
            data = json_dict(resp)
            checks = _list(data.get("checks"))
            ok = resp.status == 200 and data.get("all_pass") is True
            failed = [item.get("name") for item in checks
                      if isinstance(item, dict) and item.get("pass") is not True]
            observed = "status=%s all_pass=%s checks=%d failed=%s" % (
                resp.status, data.get("all_pass"), len(checks), failed[:5] or "none")
            detail = {"status": resp.status, "all_pass": data.get("all_pass"),
                      "source": data.get("source"), "failed_checks": failed[:10]}
            return ok, observed, detail

        self.check(cat, "selftest", _selftest)

    # ======================================================================
    # B. security（无需沙箱）
    # ======================================================================
    def run_security(self) -> None:
        self.log("== security（无需沙箱）==")
        cat = CLASS_SEC

        # 为全局头检查（8/9）准备静态页 + 带 Origin 的 GET
        self.state["index_resp"] = self.client.request("GET", "/", timeout=15, label="static-index")
        self.state["cors_probe_resp"] = self.client.request(
            "GET", "/api/health", headers={"Origin": "http://evil.example"},
            timeout=15, label="cors-origin-probe")

        def _host():
            resp = self.client.request("GET", "/api/health", headers={"Host": "evil.example"},
                                       timeout=15, raw_socket=True, label="host-evil")
            if resp.status is None:
                return False, "transport-error: %s" % truncate(resp.error, 200), resp_detail(resp)
            ok = not (200 <= resp.status < 300)
            observed = "status=%s%s" % (
                resp.status, " (421)" if resp.status == 421 else
                (" (非 421 但非 2xx)" if ok else " (未拒绝!)"))
            return ok, observed, resp_detail(resp)

        self.check(cat, "host_header_lockdown", _host)

        def _write_gates():
            sid = make_session_id("e2e-nohdr")
            r1 = self.client.request(
                "POST", "/api/sessions", body={"session_id": sid},
                headers={"Content-Type": "application/json"},
                with_defaults=False, timeout=300, label="no-console-header")
            created_id = ""
            detail = {"missing_console_header": resp_detail(r1), "text_plain": None,
                      "session_id_attempted": sid}
            if r1.status is not None and 200 <= r1.status < 300:
                created_id = str(json_dict(r1).get("session_id") or sid)
                self.track_session(created_id, "security-missing-header-bypass")
                detail["bypass_created_session"] = created_id
                cleanup = self.client.request(
                    "DELETE", "/api/sessions/" + urllib.parse.quote(created_id, safe=""),
                    body={"force_reason": "e2e cleanup (missing-header gate bypass)"},
                    timeout=180, label="cleanup-missing-header-bypass")
                detail["bypass_cleanup"] = resp_detail(cleanup)
                if cleanup.status == 200:
                    self.mark_destroyed(created_id)
            r2 = self.client.request(
                "POST", "/api/sessions", body={"session_id": "BAD_ID!"},
                headers={"Content-Type": "text/plain"},
                timeout=60, label="text-plain-write")
            detail["text_plain"] = resp_detail(r2)
            ok = r1.status == 403 and r2.status == 403
            observed = ("缺 X-Exam-Console: status=%s%s; Content-Type:text/plain: status=%s%s"
                        % (r1.status,
                           (" created=" + created_id) if created_id else "",
                           r2.status, (" code=" + r2.code()) if r2.code() else ""))
            return ok, observed, detail

        self.check(cat, "write_gate_console_header_and_content_type", _write_gates)

        def _origin_gate():
            sid = "e2e-origin-probe"
            path = "/api/sessions/%s/exec" % sid
            resp = self.client.request(
                "POST", path, body={"command": "true", "shell": True},
                headers={"Origin": "http://evil.example"}, timeout=30, label="evil-origin-write")
            ok = resp.status == 403
            return ok, "status=%s code=%s" % (resp.status, resp.code() or "-"), resp_detail(resp)

        self.check(cat, "origin_gate", _origin_gate)

        def _static_traversal():
            path = "/app.js/../../../../etc/passwd"
            resp = self.client.request("GET", path, timeout=15, raw_socket=True,
                                       label="static-traversal")
            if resp.status is None:
                return False, "transport-error: %s" % truncate(resp.error, 200), resp_detail(resp)
            leaked = "root:" in resp.text.lower()
            ok = resp.status in (403, 404) and not leaked
            return ok, "status=%s root_leaked=%s" % (resp.status, leaked), resp_detail(resp)

        self.check(cat, "static_path_traversal", _static_traversal)

        def _oversize():
            resp, meta = oversize_body_probe(self.client.hostname, self.client.port,
                                             "/api/packages/oversize-test.zip", timeout=60.0)
            self.client.responses.append(resp)
            detail = dict(meta)
            detail["status"] = resp.status
            detail["error_code"] = resp.code()
            if resp.status is not None and 200 <= resp.status < 300:
                cleanup = self.client.request(
                    "DELETE", "/api/packages/oversize-test.zip",
                    body={"confirm": "oversize-test.zip"}, timeout=60,
                    label="oversize-package-cleanup")
                detail["cleanup_after_accept"] = resp_detail(cleanup)
            ok = resp.status == 413
            observed = "status=%s mode=%s bytes_sent=%s declared=%s" % (
                resp.status, meta.get("mode"), meta.get("bytes_sent"), meta.get("declared"))
            return ok, observed, detail

        self.check(cat, "body_size_limit_413", _oversize)

        def _audit_limit():
            resp = self.client.request("GET", "/api/audit?limit=9999", timeout=20, label="audit-limit")
            data = json_dict(resp)
            events = data.get("events")
            if resp.status == 400:
                ok = True
                behavior = "400（上限拒绝）code=%s" % (resp.code() or "-")
            elif resp.status == 200 and isinstance(events, list) and len(events) <= 500:
                ok = True
                behavior = "200 events=%d" % len(events)
            else:
                ok = False
                behavior = "status=%s events=%s" % (
                    resp.status, len(events) if isinstance(events, list) else type(events).__name__)
            observed = "status=%s code=%s -> %s total=%s" % (
                resp.status, resp.code() or "-", behavior, data.get("total"))
            detail = {"status": resp.status, "events_count": len(events) if isinstance(events, list) else None,
                      "total": data.get("total"), "behavior": behavior}
            return ok, observed, detail

        self.check(cat, "audit_limit_cap", _audit_limit)

    # -- 全局头检查（在所有请求完成后评估，覆盖“任何响应”） -------------------
    def finalize_global_checks(self) -> None:
        if self._global_done or CLASS_SEC not in self.selected:
            return
        self._global_done = True
        self.log("== security 全局取证（CSP / CORS，基于本轮全部响应）==")

        health = self.state.get("health_resp")
        if health is None:
            health = self.client.request("GET", "/api/health", timeout=15, label="health(csp)")
            self.state["health_resp"] = health
        index = self.state.get("index_resp")

        problems: list = []
        csp_count = 0
        nosniff_count = 0
        total = 0
        missing_csp_api: list = []
        missing_nosniff_api: list = []
        unsafe_hits: list = []

        def _script_tokens(csp: str) -> Optional[list]:
            directives: dict = {}
            for part in csp.split(";"):
                bits = part.strip().split()
                if not bits:
                    continue
                directives[bits[0].lower()] = bits[1:]
            if "script-src" in directives:
                return directives["script-src"]
            if "default-src" in directives:
                return directives["default-src"]
            return None

        for resp in self.client.responses:
            if resp.status is None:
                continue
            total += 1
            csp = resp.header("content-security-policy")
            if csp:
                csp_count += 1
                tokens = _script_tokens(csp)
                if tokens is None:
                    problems.append("%s %s: CSP 无 script-src/default-src（没有脚本限制）"
                                    % (resp.method, resp.path))
                else:
                    lowered = [token.lower() for token in tokens]
                    if any(bad in lowered for bad in ("'unsafe-inline'", "'unsafe-eval'",
                                                      "unsafe-inline", "unsafe-eval")):
                        unsafe_hits.append("%s %s" % (resp.method, resp.path))
            else:
                if 200 <= resp.status < 300 and resp.path.startswith("/api/"):
                    missing_csp_api.append("%s %s" % (resp.method, resp.path))
            if resp.header("x-content-type-options").lower() == "nosniff":
                nosniff_count += 1
            elif 200 <= resp.status < 300 and resp.path.startswith("/api/"):
                missing_nosniff_api.append("%s %s" % (resp.method, resp.path))

        if health.status is None:
            problems.append("GET /api/health 不可达：%s" % truncate(health.error, 160))
        else:
            if not health.header("content-security-policy"):
                problems.append("GET /api/health 缺 Content-Security-Policy")
            if health.header("x-content-type-options").lower() != "nosniff":
                problems.append("GET /api/health 缺 X-Content-Type-Options: nosniff")
        if index is not None and index.status is not None:
            if not index.header("content-security-policy"):
                problems.append("GET / 缺 Content-Security-Policy")
            if index.header("x-content-type-options").lower() != "nosniff":
                problems.append("GET / 缺 X-Content-Type-Options: nosniff")
        if unsafe_hits:
            problems.append("CSP script-src 含 unsafe-inline/unsafe-eval：%s" % unsafe_hits[:5])
        if missing_csp_api:
            problems.append("2xx API 响应缺 CSP：%s" % missing_csp_api[:5])
        if missing_nosniff_api:
            problems.append("2xx API 响应缺 nosniff：%s" % missing_nosniff_api[:5])
        if total == 0:
            problems.append("本轮没有任何 HTTP 响应可取证")

        csp_ok = not problems
        csp_observed = ("responses=%d csp=%d nosniff=%d unsafe=%d api2xx_missing_csp=%d "
                        "api2xx_missing_nosniff=%d" % (
                            total, csp_count, nosniff_count, len(unsafe_hits),
                            len(missing_csp_api), len(missing_nosniff_api)))
        self.add(CLASS_SEC, "csp_and_nosniff", EXPECTED["csp_and_nosniff"], csp_observed, csp_ok, {
            "problems": problems[:12],
            "health_csp": truncate(health.header("content-security-policy"), 400),
            "health_nosniff": health.header("x-content-type-options"),
            "index_status": index.status if index is not None else None,
            "total_responses": total,
        })

        offenders = []
        for resp in self.client.responses:
            acao = resp.header("access-control-allow-origin")
            if acao:
                offenders.append("%s %s -> %s" % (resp.method, resp.path, acao))
        cors_probe = self.state.get("cors_probe_resp")
        cors_ok = not offenders and bool(self.client.responses)
        observed = "responses=%d acao=%d evil_origin_get_status=%s" % (
            len(self.client.responses), len(offenders),
            cors_probe.status if cors_probe is not None else "n/a")
        self.add(CLASS_SEC, "no_cors_allow_origin", EXPECTED["no_cors_allow_origin"],
                 observed, cors_ok,
                 {"offenders": offenders[:10],
                  "evil_origin_probe": resp_detail(cors_probe) if cors_probe is not None else None})

    # ======================================================================
    # C. lifecycle（需要真实沙箱）
    # ======================================================================
    def _create_session(self, session_id: str, auto_isolation: bool) -> Response:
        body: dict = {"session_id": session_id}
        if auto_isolation:
            body["auto_verify_isolation"] = True
        self.log("create session=%s auto_verify_isolation=%s（Docker 首次创建约 20–60s，请等待）"
                 % (session_id, auto_isolation))
        started = time.time()
        resp = self.client.request("POST", "/api/sessions", body=body, timeout=300, label="create")
        self.log("create 返回 status=%s，耗时 %.1fs" % (resp.status, time.time() - started))
        return resp

    def run_lifecycle(self) -> None:
        self.log("== lifecycle（需要真实沙箱）==")
        cat = CLASS_LIFE
        session_id = make_session_id("e2e")
        self.state["main_id"] = session_id
        self.track_session(session_id, "lifecycle-main")

        def _create():
            resp = self._create_session(session_id, True)
            data = json_dict(resp)
            sandbox_id = str(data.get("sandbox_id") or "")
            self.state["sandbox_id"] = sandbox_id
            self.state["create_resp"] = resp
            ok = (resp.status == 200 and data.get("ok") is True
                  and bool(sandbox_id) and str(data.get("session_id") or session_id) == session_id)
            observed = "status=%s ok=%s sandbox_id=%s session_id=%s elapsed_ms=%s" % (
                resp.status, data.get("ok"), sandbox_id or "-",
                data.get("session_id"), resp.elapsed_ms)
            detail = {"status": resp.status, "ok": data.get("ok"),
                      "sandbox_id": sandbox_id,
                      "session_id": data.get("session_id"),
                      "isolation": data.get("isolation"),
                      "error": data.get("error")}
            return ok, observed, detail

        created = self.check(cat, "create_session", _create)
        if not created:
            reason = "未执行：create_session 失败或未拿到 sandbox_id（主沙箱不存在）"
            for name in LIFECYCLE_AFTER_CREATE:
                self.skip(cat, name, reason)
            if CLASS_NEG in self.selected:
                self.skip(CLASS_NEG, "import_missing_package",
                          "未执行：lifecycle create_session 失败，无活跃主沙箱")
            return
        self.state["main_alive"] = True

        def _status_metrics():
            resp, data = self._get_main(label="session-status")
            status = _dict(data.get("status"))
            record = _dict(data.get("record"))
            metrics = status.get("metrics")
            sandbox_match = record.get("sandbox_id") == self.state.get("sandbox_id")
            ok = (resp.status == 200 and data.get("ok") is True
                  and status.get("status") == "active"
                  and "metrics" in status and metrics is not None and sandbox_match)
            observed = "status.status=%s metrics=%s record.sandbox_id_match=%s status_error=%s" % (
                status.get("status"), "present" if metrics is not None else "missing",
                sandbox_match, data.get("status_error"))
            detail = {"http_status": resp.status, "status": status,
                      "record_sandbox_id": record.get("sandbox_id"),
                      "expected_sandbox_id": self.state.get("sandbox_id"),
                      "status_error": data.get("status_error")}
            return ok, observed, detail

        self.check(cat, "session_status_metrics", _status_metrics)

        def _exec_shell():
            resp = self._post_main("/exec", {"command": "echo hello-e2e; id", "shell": True},
                                   timeout=60, label="exec-shell")
            return self._exec_outcome(resp, ["hello-e2e", "uid="])

        self.check(cat, "exec_shell", _exec_shell)

        def _exec_argv():
            resp = self._post_main("/exec", {"argv": ["python3", "-c", "print(6*7)"]},
                                   timeout=60, label="exec-argv")
            return self._exec_outcome(resp, ["42"])

        self.check(cat, "exec_argv", _exec_argv)

        def _exec_timeout():
            resp = self._post_main("/exec", {"command": "sleep 5", "shell": True, "timeout": 1},
                                   timeout=40, label="exec-timeout")
            data = self._exec_fields(resp)
            timed_out = data.get("timed_out") is True
            exit_code = data.get("exit_code")
            ok = resp.status == 200 and (timed_out or _as_int(exit_code) == 124)
            observed = "status=%s timed_out=%s exit_code=%s duration_ms=%s" % (
                resp.status, data.get("timed_out"), exit_code, data.get("duration_ms"))
            detail = {"status": resp.status, "timed_out": data.get("timed_out"),
                      "exit_code": exit_code, "duration_ms": data.get("duration_ms"),
                      "stderr": truncate(str(data.get("stderr") or ""), 600)}
            return ok, observed, detail

        self.check(cat, "exec_timeout", _exec_timeout)

        token = "e2e-token-" + uuid.uuid4().hex
        marker_content = "e2e marker token=%s\n" % token
        marker_sha = sha256_text(marker_content)
        self.state["marker_content"] = marker_content
        self.state["marker_sha"] = marker_sha

        def _file_roundtrip():
            write = self.client.request(
                "PUT", self._session_api("/file"),
                body={"path": MARKER_PATH, "content": marker_content},
                timeout=60, label="file-write")
            write_data = json_dict(write)
            read_path = "%s/file?path=%s" % (
                self._session_api(), urllib.parse.quote(MARKER_PATH, safe=""))
            read = self.client.request("GET", read_path, timeout=60, label="file-read")
            read_data = json_dict(read)
            list_path = "%s/files?path=%s" % (
                self._session_api(), urllib.parse.quote("/workspace", safe=""))
            listing = self.client.request("GET", list_path, timeout=60, label="files-list")
            list_data = json_dict(listing)
            entries = _list(list_data.get("entries"))
            names = [item.get("name") for item in entries if isinstance(item, dict)]
            write_ok = write.status == 200 and write_data.get("ok") is True
            read_ok = (read.status == 200 and read_data.get("content") == marker_content
                       and read_data.get("binary") is not True)
            listed = MARKER_NAME in names
            sha_ok = (read_data.get("sha256") or write_data.get("sha256")) == marker_sha
            ok = write_ok and read_ok and listed
            observed = ("write=%s read_content_match=%s sha_match=%s files_has_marker=%s"
                        % (write_ok, read_ok, sha_ok, listed))
            detail = {"write": resp_detail(write), "write_sha256": write_data.get("sha256"),
                      "read_status": read.status, "read_content": truncate(str(read_data.get("content")), 600),
                      "read_sha256": read_data.get("sha256"), "expected_sha256": marker_sha,
                      "files_sample": names[:20]}
            return ok, observed, detail

        self.check(cat, "file_write_read_list", _file_roundtrip)

        def _file_out_of_workspace():
            put = self.client.request(
                "PUT", self._session_api("/file"),
                body={"path": "/etc/e2e-evil", "content": "evil"},
                timeout=60, label="file-write-evil")
            list_path = "%s/files?path=%s" % (
                self._session_api(), urllib.parse.quote("/", safe=""))
            listing = self.client.request("GET", list_path, timeout=60, label="files-root")
            put_ok = put.status == 403
            list_ok = listing.status == 403
            ok = put_ok and list_ok
            put_data = json_dict(put)
            dest, _ = find_field(put_data, "dest")
            observed = "PUT /etc/e2e-evil status=%s dest=%s; GET /files?path=/ status=%s" % (
                put.status, dest or "-", listing.status)
            detail = {"put_evil": resp_detail(put), "list_root": resp_detail(listing)}
            return ok, observed, detail

        self.check(cat, "file_ops_out_of_workspace", _file_out_of_workspace)

        # #34 属于 negative-lifecycle，但需要“活跃主沙箱”，因此在这里顺手执行
        if CLASS_NEG in self.selected:
            def _import_missing():
                resp = self._post_main("/import", {"package": "nope-xyz.zip"},
                                       timeout=60, label="import-missing-package")
                status_ok = resp.status in (400, 404)
                detail_resp, data = self._get_main(label="session-after-import-missing")
                status_obj = _dict(data.get("status"))
                still_active = status_obj.get("status") == "active"
                ok = status_ok and still_active
                observed = "import status=%s code=%s; sandbox status=%s still_active=%s" % (
                    resp.status, resp.code() or "-", status_obj.get("status"), still_active)
                detail = {"import": resp_detail(resp), "sandbox_status": status_obj.get("status"),
                          "status_error": data.get("status_error")}
                return ok, observed, detail

            self.check(CLASS_NEG, "import_missing_package", _import_missing)

        def _exec_budget():
            before, before_resp, _ = self._record_exec_calls()
            exec_results = []
            for index in range(3):
                resp = self._post_main(
                    "/exec", {"command": "echo e2e-budget-%d" % index, "shell": True},
                    timeout=60, label="exec-budget-%d" % index)
                exec_results.append(describe(resp, 80))
            after, after_resp, _ = self._record_exec_calls()
            ok = (isinstance(before, int) and isinstance(after, int)
                  and after > before and after != 0)
            observed = "before=%s after=%s execs=%d" % (
                before, after, len(exec_results))
            detail = {"before_exec_calls": before, "after_exec_calls": after,
                      "exec_results": exec_results}
            return ok, observed, detail

        self.check(cat, "exec_budget_counter", _exec_budget)

        def _export():
            resp = self._post_main("/export", {}, timeout=180, label="export")
            data = json_dict(resp)
            manifest = _dict(data.get("manifest"))
            if not manifest:
                manifest = _dict(find_field(data, "manifest")[0])
            file_count = _as_int(data.get("file_count"))
            if file_count is None:
                file_count = _as_int(find_field(data, "file_count")[0])
            if file_count is None:
                file_count = _as_int(manifest.get("file_count"))
            if file_count is None and isinstance(data.get("files"), list):
                file_count = len(data["files"])
            complete = data.get("complete")
            if complete is None:
                complete = find_field(data, "complete")[0]
            if complete is None:
                complete = manifest.get("complete")
            answer_dir = str(data.get("answer_dir") or manifest.get("answer_dir") or "")
            if not answer_dir:
                answer_dir = str(find_field(data, "answer_dir")[0] or "")
            normalized = answer_dir.replace("\\", "/").rstrip("/")
            suffix = "answers/" + session_id
            dir_ok = bool(answer_dir) and (normalized == suffix or normalized.endswith("/" + suffix))
            ok = (resp.status == 200 and data.get("ok") is True
                  and isinstance(file_count, int) and file_count >= 1
                  and complete is True and dir_ok)
            observed = "status=%s file_count=%s complete=%s answer_dir=%s" % (
                resp.status, file_count, complete, truncate(answer_dir, 160))
            self.state["export_payload"] = data
            detail = {"status": resp.status, "file_count": file_count, "complete": complete,
                      "answer_dir": answer_dir, "answer_dir_ok": dir_ok,
                      "manifest_keys": sorted(manifest.keys())}
            return ok, observed, detail

        self.check(cat, "export_answers", _export)

        def _answers():
            resp = self.client.request("GET", self._session_api("/answers"),
                                       timeout=30, label="answers")
            data = json_dict(resp)
            manifest = _dict(data.get("manifest"))
            files = manifest.get("files")
            if not isinstance(files, list):
                files = _list(data.get("files"))
            matched_path = ""
            manifest_sha = ""
            for entry in files:
                if not isinstance(entry, dict):
                    continue
                path = str(entry.get("path") or entry.get("rel_path") or entry.get("relative_path")
                           or entry.get("name") or entry.get("file")
                           or entry.get("sandbox_path") or "")
                if path.replace("\\", "/").rsplit("/", 1)[-1] == MARKER_NAME:
                    matched_path = path
                    manifest_sha = str(entry.get("sha256") or entry.get("sha")
                                       or entry.get("digest") or entry.get("checksum") or "")
                    break
            sha_match = manifest_sha.lower() == marker_sha
            ok = (resp.status == 200 and bool(matched_path) and sha_match)
            observed = ("status=%s exported=%s files=%d matched=%s manifest_sha=%s expected_sha=%s"
                        % (resp.status, data.get("exported"),
                           len(files), matched_path or "-",
                           truncate(manifest_sha, 80), truncate(marker_sha, 80)))
            detail = {"status": resp.status, "exported": data.get("exported"),
                      "file_count": len(files), "matched_path": matched_path,
                      "manifest_sha256": manifest_sha, "expected_sha256": marker_sha,
                      "files": [str(item.get("path") or item.get("name") or "?")
                                for item in files[:20] if isinstance(item, dict)]}
            return ok, observed, detail

        self.check(cat, "answers_manifest_sha256", _answers)

        def _duplicate_export():
            resp = self._post_main("/export", {}, timeout=60, label="export-again")
            ok = resp.status == 400
            return ok, "status=%s code=%s" % (resp.status, resp.code() or "-"), resp_detail(resp)

        self.check(cat, "duplicate_export_blocked", _duplicate_export)

        def _verify_answers():
            resp = self._post_main("/verify-answers", {}, timeout=120, label="verify-answers")
            data = json_dict(resp)
            checked = _as_int(data.get("checked"))
            ok = resp.status == 200 and data.get("ok") is True and checked is not None and checked >= 1
            observed = "status=%s ok=%s checked=%s expected=%s mismatches=%s missing=%s" % (
                resp.status, data.get("ok"), checked, data.get("expected"),
                len(_list(data.get("mismatches"))), len(_list(data.get("missing"))))
            detail = {"status": resp.status, "ok": data.get("ok"), "checked": checked,
                      "mismatches": data.get("mismatches"), "missing": data.get("missing")}
            return ok, observed, detail

        self.check(cat, "verify_answers", _verify_answers)

        def _verify_isolation():
            resp = self._post_main("/verify-isolation", {}, timeout=240, label="verify-isolation")
            data = json_dict(resp)
            ok = resp.status == 200 and data.get("ok") is True
            observed = "status=%s ok=%s checks=%s note=%s" % (
                resp.status, data.get("ok"), len(_list(data.get("checks"))),
                one_line(str(data.get("note") or ""), 120))
            detail = {"status": resp.status, "ok": data.get("ok"),
                      "note": data.get("note"),
                      "evidence_strength": "沙箱自报；权威判定以 tests/acceptance.py 的宿主侧取证为准（docs/07 §5.2 / §7）"}
            self.notes.append("verify_isolation 是沙箱自报，证据强度低于 tests/acceptance.py（宿主侧独立取证）")
            return ok, observed, detail

        self.check(cat, "verify_isolation", _verify_isolation)

        def _delete():
            resp = self.client.request(
                "DELETE", self._session_api(), body={}, timeout=180, label="delete-session")
            data = json_dict(resp)
            confirmed_gone, where = find_field(data, "confirmed_gone")
            already_destroyed, _ = find_field(data, "already_destroyed")
            ok = (resp.status == 200 and data.get("ok") is not False
                  and confirmed_gone is True)
            if ok:
                self.mark_destroyed(session_id)
                self.state["main_alive"] = False
            observed = "status=%s confirmed_gone=%s%s already_destroyed=%s" % (
                resp.status, confirmed_gone,
                (" (" + where + ")") if where else "",
                already_destroyed)
            detail = {"status": resp.status, "confirmed_gone": confirmed_gone,
                      "confirmed_gone_path": where,
                      "already_destroyed": already_destroyed,
                      "error": data.get("error"),
                      "body_excerpt": one_line(resp.text, 800)}
            return ok, observed, detail

        self.check(cat, "delete_session", _delete)

        def _residue():
            resp = self._post_main("/verify-residue", {}, timeout=90, label="verify-residue")
            data = json_dict(resp)
            checks = _list(data.get("checks"))
            found = None
            for item in checks:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or item.get("check") or "")
                if "no_docker_objects" in name.lower():
                    found = item
                    break
            residue_ok = bool(found) and found.get("pass") is True
            ok = resp.status == 200 and data.get("ok") is True and residue_ok
            observed = "status=%s ok=%s found_no_docker_objects=%s pass=%s" % (
                resp.status, data.get("ok"), bool(found),
                found.get("pass") if isinstance(found, dict) else None)
            names = [str(item.get("name") or item.get("check") or "?")
                     for item in checks if isinstance(item, dict)]
            detail = {"status": resp.status, "ok": data.get("ok"),
                      "checks": checks, "check_names": names}
            return ok, observed, detail

        self.check(cat, "verify_residue", _residue)

        def _delete_idempotent():
            resp = self.client.request(
                "DELETE", self._session_api(), body={}, timeout=90, label="delete-again")
            data = json_dict(resp)
            already_destroyed, where = find_field(data, "already_destroyed")
            confirmed_gone, _ = find_field(data, "confirmed_gone")
            ok = resp.status == 200 and already_destroyed is True
            observed = "status=%s already_destroyed=%s%s confirmed_gone=%s" % (
                resp.status, already_destroyed,
                (" (" + where + ")") if where else "", confirmed_gone)
            detail = {"status": resp.status, "already_destroyed": already_destroyed,
                      "already_destroyed_path": where, "confirmed_gone": confirmed_gone,
                      "body_excerpt": one_line(resp.text, 800)}
            return ok, observed, detail

        self.check(cat, "delete_idempotent", _delete_idempotent)

    # ======================================================================
    # D. negative-lifecycle
    # ======================================================================
    def run_negative_no_sandbox(self) -> None:
        self.log("== negative-lifecycle: #32 不存在 session（无需沙箱）==")
        cat = CLASS_NEG

        def _missing_session():
            sid = "e2e-missing-" + uuid.uuid4().hex[:6]
            jobs = [
                ("exec", {"command": "true", "shell": True}),
                ("export", {}),
                ("import", {"package": "nope-xyz.zip"}),
            ]
            results = []
            details = []
            ok_all = True
            for suffix, body in jobs:
                path = "/api/sessions/%s/%s" % (urllib.parse.quote(sid, safe=""), suffix)
                resp = self.client.request("POST", path, body=body, timeout=40,
                                           label="missing-session-" + suffix)
                good = resp.status == 404 and resp.code() == "SESSION_NOT_FOUND"
                ok_all = ok_all and good
                message = "" if good else (" msg=" + truncate(resp.err_message(), 120))
                results.append("%s: status=%s code=%s%s"
                               % (suffix, resp.status, resp.code() or "-", message))
                details.append({"op": suffix, **resp_detail(resp)})
            observed = "; ".join(results)
            return ok_all, observed, {"session_id": sid, "results": results, "responses": details}

        self.check(cat, "nonexistent_session_ops", _missing_session)

    def run_negative_create(self) -> None:
        self.log("== negative-lifecycle: #33 未导出销毁闸门（需要额外一次 create）==")
        cat = CLASS_NEG
        if self.args.no_negative_sandbox:
            self.skip(cat, "destroy_requires_export",
                      "--no-negative-sandbox：跳过（该项会额外消耗一次 20–60s 的沙箱 create）")
            return

        def _destroy_gate():
            second_id = make_session_id("e2e") + "-b"
            self.track_session(second_id, "negative-second")
            self.log("创建第二场次 %s 用于未导出销毁闸门（约 20–60s）" % second_id)
            started = time.time()
            create = self.client.request("POST", "/api/sessions",
                                         body={"session_id": second_id},
                                         timeout=300, label="negative-create")
            create_seconds = time.time() - started
            self.log("第二场次 create status=%s 耗时 %.1fs" % (create.status, create_seconds))
            create_data = json_dict(create)
            create_ok = (create.status == 200 and create_data.get("ok") is True
                         and bool(create_data.get("sandbox_id")))
            detail = {"session_id": second_id, "create": resp_detail(create),
                      "create_elapsed_s": round(create_seconds, 1)}
            if not create_ok:
                return (False,
                        "第二场次 create 失败：status=%s %s" % (
                            create.status, truncate(create.err_message(), 160)),
                        detail)
            path = "/api/sessions/" + urllib.parse.quote(second_id, safe="")
            delete_plain = self.client.request("DELETE", path, body={}, timeout=120,
                                               label="negative-delete-no-export")
            delete_data = json_dict(delete_plain)
            message = (delete_plain.err_message() + " "
                       + json.dumps(_dict(delete_data.get("error")), ensure_ascii=False))
            mentions = any(token in message.lower()
                           for token in ("answer", "export", "答案", "答卷"))
            plain_ok = (delete_plain.status == 400
                        and delete_plain.code() == "INVALID_REQUEST" and mentions)
            detail["delete_without_export"] = resp_detail(delete_plain)
            detail["message_mentions_answer_export"] = mentions
            delete_force = self.client.request(
                "DELETE", path, body={"force_reason": "e2e teardown"},
                timeout=180, label="negative-force-delete")
            force_data = json_dict(delete_force)
            force_ok = delete_force.status == 200 and force_data.get("ok") is not False
            if force_ok:
                self.mark_destroyed(second_id)
            detail["force_delete"] = resp_detail(delete_force)
            ok = create_ok and plain_ok and force_ok
            observed = ("create=%s; 未导出 DELETE status=%s code=%s mentions=%s; "
                        "force DELETE status=%s" % (
                            create.status, delete_plain.status,
                            delete_plain.code() or "-", mentions, delete_force.status))
            return ok, observed, detail

        self.check(cat, "destroy_requires_export", _destroy_gate)

    # ======================================================================
    # 清理 / 报告
    # ======================================================================
    def cleanup(self) -> None:
        pending = [item for item in self.created_sessions if not item.get("destroyed")]
        if not pending:
            self.cleaned = True
            self.cleanup_log.append("CLEANUP: 无需销毁（本脚本创建的 session 均已销毁或未创建成功）")
            print(self.cleanup_log[-1], flush=True)
            return
        if self.args.keep and self.fail_count() > 0:
            self.cleaned = False
            ids = ", ".join(item["session_id"] for item in pending)
            message = ("KEEP: 存在 FAIL 且指定了 --keep，跳过清理；保留沙箱供取证：%s "
                       "（取证后请手动 DELETE /api/sessions/<id>）" % ids)
            self.cleanup_log.append(message)
            self.notes.append(message)
            print(message, flush=True)
            return
        print("CLEANUP 开始：待销毁 session=%d" % len(pending), flush=True)
        all_ok = True
        for item in pending:
            session_id = item["session_id"]
            path = "/api/sessions/" + urllib.parse.quote(session_id, safe="")
            resp = self.client.request("DELETE", path, body={}, timeout=120,
                                       label="cleanup-delete")
            forced = False
            if resp.status != 200:
                forced = True
                resp = self.client.request("DELETE", path,
                                           body={"force_reason": "e2e cleanup"},
                                           timeout=180, label="cleanup-force-delete")
            ok = resp.status == 200 or resp.status == 404
            item["destroyed"] = ok
            status_text = "OK" if resp.status in (200, 404) else "FAILED"
            line = "CLEANUP session=%s status=%s%s %s" % (
                session_id, resp.status, " (force_reason)" if forced else "", status_text)
            if resp.status == 404:
                line += " [记录不存在，视为已清理]"
            self.cleanup_log.append(line)
            print(line, flush=True)
            if not ok:
                all_ok = False
        self.cleaned = all_ok

    def fail_count(self) -> int:
        return sum(1 for check in self.checks if check.passed is False)

    def fill_missing(self) -> None:
        for category, name in self.planned:
            if (category, name) in self._added:
                continue
            if self.args.skip_docker and category in (CLASS_LIFE, CLASS_NEG):
                reason = "--skip-docker：跳过需要真实沙箱的分类"
            elif name == "destroy_requires_export" and self.args.no_negative_sandbox:
                reason = "--no-negative-sandbox：跳过额外的 create/destroy 闸门测试"
            elif name == "import_missing_package":
                reason = "未执行：需要 lifecycle 主沙箱（lifecycle 未选或 create 失败）"
            elif self.fatal:
                self.add(category, name, EXPECTED.get(name, ""),
                         "检查未执行（脚本异常）：%s" % truncate(self.fatal, 300), False,
                         {"traceback": truncate(self.fatal, 2000)})
                continue
            else:
                reason = "未执行"
            self.skip(category, name, reason)

    def counts(self) -> dict:
        passed = sum(1 for check in self.checks if check.passed is True)
        failed = sum(1 for check in self.checks if check.passed is False)
        skipped = sum(1 for check in self.checks if check.passed is None)
        return {"total": len(self.checks), "pass": passed, "fail": failed, "skip": skipped}

    def by_category(self) -> dict:
        buckets: dict = {}
        for check in self.checks:
            bucket = buckets.setdefault(check.category, {"total": 0, "pass": 0, "fail": 0, "skip": 0})
            bucket["total"] += 1
            if check.passed is True:
                bucket["pass"] += 1
            elif check.passed is False:
                bucket["fail"] += 1
            else:
                bucket["skip"] += 1
        return {category: buckets[category] for category in CATEGORY_ORDER if category in buckets}

    def build_report(self, duration: float) -> dict:
        counts = self.counts()
        return {
            "mode": "console-e2e",
            "base_url": self.args.base_url,
            "started_at": self.started_at_iso,
            "duration_s": round(duration, 2),
            "total": counts["total"],
            "pass": counts["pass"],
            "fail": counts["fail"],
            "skip": counts["skip"],
            "checks": [check.to_json() for check in self.checks],
            "env": {
                "session_ids": [item["session_id"] for item in self.created_sessions],
                "cleaned": self.cleaned,
            },
            "by_category": self.by_category(),
            "verdict": "PASS" if counts["fail"] == 0 else "FAIL",
            "options": {
                "only": list(self.selected),
                "keep": bool(self.args.keep),
                "skip_docker": bool(self.args.skip_docker),
                "no_negative_sandbox": bool(self.args.no_negative_sandbox),
            },
            "cleanup": self.cleanup_log,
            "notes": self.notes,
        }


# ---------------------------------------------------------------------------
# 汇总 / CLI
# ---------------------------------------------------------------------------
def render_summary(suite: Suite, report_path: Path) -> str:
    counts = suite.counts()
    lines = ["", "=" * 96, "console-e2e 操作台 HTTP 层独立验收 — 汇总", "=" * 96]
    lines.append("base_url : %s" % suite.args.base_url)
    lines.append("耗时     : %.2fs" % (time.time() - suite.start_time))
    lines.append("TOTAL %d | PASS %d | FAIL %d | SKIP %d"
                 % (counts["total"], counts["pass"], counts["fail"], counts["skip"]))
    for category, bucket in suite.by_category().items():
        lines.append("  %-20s PASS %d | FAIL %d | SKIP %d"
                     % (category, bucket["pass"], bucket["fail"], bucket["skip"]))
    failures = [check for check in suite.checks if check.passed is False]
    if failures:
        lines.append("")
        lines.append("失败明细：")
        for check in failures:
            lines.append("  X [%s] %s" % (check.category, check.name))
            lines.append("      expected: %s" % truncate(check.expected, 260))
            lines.append("      observed: %s" % one_line(check.observed, 420))
    if suite.notes:
        lines.append("")
        lines.append("备注：")
        for note in suite.notes[-8:]:
            lines.append("  - %s" % truncate(note, 300))
    lines.append("")
    lines.append("JSON report: %s" % report_path)
    lines.append("=" * 96)
    return "\n".join(lines)


def resolve_report_path(out: str) -> Path:
    if out:
        path = Path(out)
    else:
        path = Path("reports") / ("console-e2e-%s.json" % stamp())
    if not path.is_absolute():
        path = Path.cwd() / path
    return path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="AI 考试沙箱操作台 HTTP 层独立验收（黑盒，不 import 被测项目）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python tests/console_e2e.py\n"
            "  python tests/console_e2e.py --skip-docker\n"
            "  python tests/console_e2e.py --only lifecycle,security\n"
            "  python tests/console_e2e.py --keep\n"
            "  python tests/console_e2e.py --only http-semantics,security,contract\n"
        ),
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL,
                        help="控制台地址（默认 %s）" % DEFAULT_BASE_URL)
    parser.add_argument("--out", default="",
                        help="JSON 报告路径（默认 reports/console-e2e-<ts>.json）")
    parser.add_argument("--only", default="",
                        help="分类过滤，逗号分隔：http-semantics,security,lifecycle,negative-lifecycle"
                             "（别名 contract=http-semantics）")
    parser.add_argument("--keep", action="store_true",
                        help="失败时不销毁沙箱，便于取证")
    parser.add_argument("--skip-docker", action="store_true",
                        help="跳过需要真实沙箱的分类（只跑 HTTP 语义/安全头）")
    parser.add_argument("--no-negative-sandbox", action="store_true",
                        help="跳过 #33（会额外创建第二个沙箱，约 20–60s）")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        selected = parse_selection(args.only)
    except ValueError as exc:
        parser.error(str(exc))
        return 2
    if not args.base_url.startswith("http://"):
        print("错误：--base-url 必须是 http:// 地址（本地控制台，raw socket 反向用例需要）",
              file=sys.stderr)
        return 2
    suite = Suite(args, selected)
    print("=" * 96, flush=True)
    print("console-e2e — AI 考试沙箱操作台 HTTP 层独立验收（黑盒，不 import 被测项目）", flush=True)
    print("base_url=%s  only=%s  skip_docker=%s  keep=%s"
          % (args.base_url, ",".join(selected), args.skip_docker, args.keep), flush=True)
    print("=" * 96, flush=True)
    started = time.time()
    try:
        suite.run()
    except Exception as exc:  # 保底：脚本自身异常也要产出报告
        suite.fatal = "%s: %s" % (type(exc).__name__, exc)
        suite.notes.append("主流程异常：%s" % traceback.format_exc()[-2500:])
        print("!! 主流程异常：%s" % exc, file=sys.stderr, flush=True)
    finally:
        try:
            suite.cleanup()
        except Exception as exc:
            suite.cleanup_log.append("cleanup 异常：%s: %s" % (type(exc).__name__, exc))
            print("!! cleanup 异常：%s" % exc, file=sys.stderr, flush=True)
        try:
            suite.finalize_global_checks()
        except Exception as exc:
            suite.notes.append("全局头检查异常：%s" % exc)
            print("!! 全局头检查异常：%s" % exc, file=sys.stderr, flush=True)
        suite.fill_missing()
    duration = time.time() - started
    report = suite.build_report(duration)
    report_path = resolve_report_path(args.out)
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        print("!! 报告写入失败：%s" % exc, file=sys.stderr, flush=True)
    print(render_summary(suite, report_path), flush=True)
    return 1 if report["fail"] > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
