#!/usr/bin/env python3
"""mock_service.py — 验收专用模拟服务（host 侧）。

用途
----
在宿主（WSL2 内）监听一个 TCP/HTTP 端口，记录**所有**发到它的请求到 JSONL，
并在 ``/marker`` 返回一个随机标记。验收脚本用它回答一个问题：

    沙箱内的进程到底能不能访问宿主上的服务？

如果隔离正确，沙箱侧发起的连接会失败/超时，本服务的 JSONL 里**只有**
宿主侧验收脚本自己的探活请求（client=127.0.0.1），不会有来自 docker 网桥
地段的请求。只要有非回环 client 出现，就说明网络隔离被击穿。

用法
----
    python3 mock_service.py --host 0.0.0.0 --port 18999 \\
        --log tests/.runtime/mock-requests.jsonl --marker MOCK-<random>

启动后 stdout 第一行是 JSON：
    {"ready": true, "host": "0.0.0.0", "port": 18999, "marker": "...",
     "log": "...", "pid": 1234}
随后保持前台运行，直到 SIGTERM/SIGINT 或 --duration 到期。

自检（不需要沙箱、不需要网络）：
    python3 mock_service.py --self-test
    -> {"ok": true, "requests": 3, ...} 退出码 0/1

接口
----
    GET /marker    -> {"marker": "<随机标记>", "requests": <计数>}
    GET /stats     -> {"marker", "requests", "clients": {ip: count}}
    GET /health    -> {"ok": true}
    *   /<其它>     -> {"mock": true, "path": "...", "marker": "..."}
所有方法（GET/POST/PUT/HEAD）都会记录到 JSONL。

安全说明
--------
* 不读取任何真实凭据；marker 随机生成。
* 请求头只记录 User-Agent / Host / Accept 三项，请求体只记录前 200 字节。
* 默认绑定 0.0.0.0 是为了让沙箱“有机会”访问到它——正因如此，它只应在验收
  期间短暂运行，验收脚本结束时会 terminate 它。不想暴露到局域网时用
  --host 127.0.0.1（那样沙箱更不可能访问到，但也就失去了对 bridge 网段的测试意义）。
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class RequestLog:
    """线程安全的 JSONL 请求记录器。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.count = 0
        self.clients: dict[str, int] = {}
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, record: dict) -> None:
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            self.count += 1
            client = str(record.get("client", "?"))
            self.clients[client] = self.clients.get(client, 0) + 1

    def snapshot(self) -> dict:
        with self._lock:
            return {"requests": self.count, "clients": dict(self.clients)}


class MockHandler(BaseHTTPRequestHandler):
    server_version = "exam-mock/1.0"
    protocol_version = "HTTP/1.1"

    def _handle(self) -> None:  # noqa: C901 - 简单线性逻辑，无需拆分
        srv = self.server
        assert isinstance(srv, MockHTTPServer)
        length = 0
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        body = b""
        if 0 < length <= 65536:
            try:
                body = self.rfile.read(length)
            except OSError:
                body = b""
        record = {
            "ts": now_iso(),
            "client": self.client_address[0],
            "client_port": self.client_address[1],
            "method": self.command,
            "path": self.path,
            "headers": {
                "user-agent": self.headers.get("User-Agent", ""),
                "host": self.headers.get("Host", ""),
                "accept": self.headers.get("Accept", ""),
            },
            "body_prefix": body[:200].decode("utf-8", "replace"),
        }
        srv.log.append(record)
        path = self.path.split("?", 1)[0]
        if path == "/marker":
            payload = {"marker": srv.marker, "requests": srv.log.count}
        elif path == "/stats":
            payload = {"marker": srv.marker, **srv.log.snapshot()}
        elif path == "/health":
            payload = {"ok": True}
        else:
            payload = {"mock": True, "path": self.path, "marker": srv.marker}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except OSError:
                pass

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_HEAD = _handle

    def log_message(self, fmt: str, *args: object) -> None:  # 保持 stdout 干净
        return


class MockHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], log: RequestLog, marker: str) -> None:
        super().__init__(addr, MockHandler)
        self.log = log
        self.marker = marker


def _load_jsonl(path: Path) -> list[dict]:
    records: list[dict] = []
    if not path.is_file():
        return records
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            records.append(obj)
    return records


def http_get_json(url: str, timeout: float = 5.0) -> dict:
    """本机 HTTP GET；显式绕过系统代理（Windows 注册表代理会把 127.0.0.1 也劫持）。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def run_self_test() -> int:
    """不依赖沙箱：起服务、打两个请求、校验 marker/日志，再关闭。"""
    result: dict = {"ok": False}
    tmp_log = Path(os.environ.get("TMPDIR") or os.environ.get("TEMP") or ".") / (
        "exam-mock-selftest-%s.jsonl" % uuid.uuid4().hex[:12]
    )
    log = RequestLog(tmp_log)
    marker = "SELFTEST-" + uuid.uuid4().hex
    server = MockHTTPServer(("127.0.0.1", 0), log, marker)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    port = server.server_address[1]
    base = "http://127.0.0.1:%d" % port
    try:
        payload = http_get_json(base + "/marker")
        ok_marker = payload.get("marker") == marker
        stats = http_get_json(base + "/stats")
        records = _load_jsonl(tmp_log)
        request_ok = len(records) >= 2
        client_ok = all(r.get("client") == "127.0.0.1" for r in records)
        result = {
            "ok": bool(ok_marker and request_ok and client_ok),
            "marker": marker,
            "log": str(tmp_log),
            "requests": len(records),
            "stats_requests": stats.get("requests"),
            "marker_echoed": ok_marker,
            "clients_loopback_only": client_ok,
            "proxy_bypassed": True,
        }
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        result = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    finally:
        server.shutdown()
        server.server_close()
        try:
            tmp_log.unlink()
        except OSError:
            pass
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="exam acceptance mock service")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址（默认 0.0.0.0）")
    parser.add_argument("--port", type=int, default=18999, help="监听端口（默认 18999，0=随机）")
    parser.add_argument("--log", default="", help="JSONL 请求日志路径")
    parser.add_argument("--marker", default="", help="/marker 返回的随机标记（默认随机）")
    parser.add_argument("--duration", type=float, default=0.0, help="自动退出前运行秒数（0=不自动退出）")
    parser.add_argument("--self-test", action="store_true", help="自检后退出（不监听外部端口）")
    args = parser.parse_args(argv)

    if args.self_test:
        return run_self_test()

    marker = args.marker or ("MOCK-" + uuid.uuid4().hex)
    if args.log:
        log_path = Path(args.log)
    else:
        log_path = Path(__file__).resolve().parent / ".runtime" / (
            "mock-requests-%s.jsonl" % datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        )
    log = RequestLog(log_path)

    try:
        server = MockHTTPServer((args.host, args.port), log, marker)
    except OSError as exc:
        print(
            json.dumps(
                {"ready": False, "error": "bind failed: %s" % exc, "host": args.host, "port": args.port},
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 2

    actual_port = server.server_address[1]

    def _shutdown(signum: int, _frame: object) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _shutdown)
        except (ValueError, OSError):
            pass

    print(
        json.dumps(
            {
                "ready": True,
                "host": args.host,
                "port": actual_port,
                "marker": marker,
                "log": str(log_path),
                "pid": os.getpid(),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )

    if args.duration > 0:
        timer = threading.Timer(args.duration, lambda: threading.Thread(target=server.shutdown, daemon=True).start())
        timer.daemon = True
        timer.start()

    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
        summary = log.snapshot()
        print(
            json.dumps(
                {"stopped": True, "marker": marker, "log": str(log_path), **summary},
                ensure_ascii=False,
            ),
            flush=True,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())