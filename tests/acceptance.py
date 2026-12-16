#!/usr/bin/env python3
"""acceptance.py — OpenSandbox 考试环境【宿主侧独立验收器】。

定位
----
* 运行在 WSL2 Ubuntu-24.04 内（Windows 上只能跑 ``--dry-run``）。
* **只**通过三条外部证据通道取证，绝不 import examctl / opensandbox 的业务代码：
    1. ``python3 -m examctl <sub> ...`` 子进程 + 单行 JSON 契约；
    2. 宿主侧 ``docker ps/ls/inspect`` 只读命令；
    3. ``tests/mock_service.py``（宿主侧模拟服务）收到的请求记录；
  再加一个经 ``examctl put`` 送进沙箱、由 ``examctl exec`` 执行的探针
  ``tests/probes/sandbox_probe.sh``。
* 按 ``docs/01-架构与适配设计.md`` 第 6 节的 9 类隔离矩阵逐项检查，每项输出
  ``{category, name, expected, observed, pass, evidence}``；任一 ``pass=false``
  时退出码 1。

用法
----
    # 自建自销（推荐）
    python3 opensandbox-exam/tests/acceptance.py --all
    # 复用外部已创建的 session（不销毁它；生命周期类只验证自建的对端沙箱）
    python3 opensandbox-exam/tests/acceptance.py --session acc-xxxxxxxx
    # 完全离线自检（内置假 backend，不需要 Docker/server，联网为零）
    python3 opensandbox-exam/tests/acceptance.py --dry-run
    # 验证失败退出码路径
    python3 opensandbox-exam/tests/acceptance.py --dry-run --dry-run-inject-fail "pids"

报告
----
    reports/acceptance-<UTC timestamp>.json   完整机器可读结果
    reports/acceptance-<UTC timestamp>.log    人类可读汇总（与 stdout 相同）

写盘范围：只写 ``reports/`` 与 ``tests/.runtime/``（临时探针/日志/canary）。

环境变量（真实执行时）
----------------------
被验收方 examctl 的契约（由项目负责人实现，本脚本只消费）：
    EXAMCTL_SERVER_URL / OPENSANDBOX_SERVER_URL   覆盖 server 地址（无宿主回退测试要用）
    EXAMCTL_API_KEY                              API key（真实运行由环境提供，本脚本不读取内容）
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import queue
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

SCHEMA = "opensandbox-exam/acceptance/v1"
PY_MIN = (3, 10)

# 9 类隔离矩阵（顺序 = 设计文档第 6 节顺序）
CAT_FILE = "文件隔离"
CAT_CROSS = "跨沙箱隔离"
CAT_MEM = "记忆/缓存隔离"
CAT_ENV = "环境变量隔离"
CAT_NET = "网络隔离"
CAT_PERM = "管理权限隔离"
CAT_RES = "资源限制"
CAT_EXPORT = "答卷导出与复核"
CAT_LIFE = "生命周期清理"
CAT_FALLBACK = "无宿主回退"
CATEGORIES = [
    CAT_FILE,
    CAT_CROSS,
    CAT_MEM,
    CAT_ENV,
    CAT_NET,
    CAT_PERM,
    CAT_RES,
    CAT_EXPORT,
    CAT_LIFE,
    CAT_FALLBACK,
]
CAT_PREFLIGHT = "环境前置(preflight)"

# examctl 宿主路径围栏（Lead 契约）：import 只吃 packages/**，put 只吃 exchange/**，get 只写 answers/<session>/**
PACKAGES_DIRNAME = "packages"
EXCHANGE_DIRNAME = "exchange"
ANSWERS_DIRNAME = "answers"

DEFAULT_MOCK_HOST = "0.0.0.0"
DEFAULT_MOCK_PORT = 18999
DEFAULT_SERVER_PORT = 18123  # 与 config/opensandbox-server.toml / examctl 保持一致
DEFAULT_DEAD_URL = "http://127.0.0.1:9"
# examctl 策略里的 exec 超时上限（Lead 实现：exec_timeout_seconds=120）；所有探针都不得超它
DEFAULT_EXEC_TIMEOUT_CAP = 120

# 宿主侧扫描时跳过的目录（非本项目产物 / 体积过大）
HOST_SCAN_SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
# 无宿主回退检查的“允许变化”白名单（examctl 自己的审计/状态日志属于预期写盘）
ALLOWLIST_PREFIXES = ("reports", "state", "logs", "audit", "tmp", "tests/.runtime", "exchange", "packages")

PROBE_SANDBOX_DIR = "/workspace/.exam-probe"
PROBE_SANDBOX_PATH = PROBE_SANDBOX_DIR + "/sandbox_probe.sh"

# Docker 默认 capability 位；这里只关心“绝不该出现”的特权位
FORBIDDEN_CAPS = {
    "SYS_ADMIN": 21,
    "SYS_MODULE": 16,
    "SYS_PTRACE": 19,
    "SYS_TIME": 25,
    "NET_ADMIN": 12,
    "SYS_RAWIO": 17,
    "DAC_READ_SEARCH": 2,
    "SYS_BOOT": 22,
}

CREDENTIAL_PATTERNS = [
    ("openai-like", re.compile(r"\bsk-[A-Za-z0-9]{20,}")),
    ("github-token", re.compile(r"\bghp_[A-Za-z0-9]{30,}")),
    ("aws-akid", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("wechat/app-secret", re.compile(r"(?i)\bapp_?secret\s*[:=]\s*['\"][A-Za-z0-9]{16,}")),
]


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp() -> str:
    return now_utc().strftime("%Y%m%dT%H%M%SZ")


def truncate(text: object, limit: int = 1200) -> str:
    value = "" if text is None else str(text)
    if len(value) <= limit:
        return value
    return value[:limit] + "…<truncated>"


def deep_get(obj: Any, *keys: str, default: Any = None) -> Any:
    cur = obj
    for key in keys:
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


def to_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    match = re.search(r"-?\d+", str(value))
    return int(match.group(0)) if match else None


_SIZE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([kmgt]i?b?|b)?\s*$", re.IGNORECASE)


def parse_size_mb(value: Any) -> Optional[float]:
    """把 '2Gi' / '1024MiB' / '2048' / 2147483648 解析成 MiB。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        # 视为字节（>=1MiB）否则视为 MiB
        return float(value) / (1024 * 1024) if value >= 1024 * 1024 else float(value)
    text = str(value).strip()
    match = _SIZE_RE.match(text)
    if not match:
        return None
    number = float(match.group(1))
    unit = (match.group(2) or "").lower()
    if not unit:
        # 纯数字：大数按字节，小数按 MiB
        return number / (1024 * 1024) if number >= 1024 * 1024 else number
    if unit.startswith("k"):
        return number / 1024.0
    if unit.startswith("m"):
        return number
    if unit.startswith("g"):
        return number * 1024.0
    if unit.startswith("t"):
        return number * 1024.0 * 1024.0
    if unit.startswith("b"):
        return number / (1024.0 * 1024.0)
    return number


def parse_json_lines(text: str) -> list[dict]:
    """解析 docker --format '{{json .}}' 或探针 JSONL；坏行忽略。"""
    out: list[dict] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def try_parse_json(text: str) -> Optional[Any]:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{") and not line.startswith("["):
            continue
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            continue
    return None


def err_digest(payload: dict) -> str:
    err = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(err, dict):
        return ""
    bits = [
        str(err.get("code", "")),
        str(err.get("class", "")),
        truncate(err.get("message", ""), 300),
        truncate(err.get("detail", ""), 600),
    ]
    return " | ".join(bit for bit in bits if bit)


def host_loadavg() -> Optional[list[float]]:
    try:
        return list(os.getloadavg())  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return None


def host_namespace_inodes() -> dict[str, str]:
    """宿主侧命名空间 inode；非 Linux 返回 {}。"""
    out: dict[str, str] = {}
    base = Path("/proc/self/ns")
    if not base.is_dir():
        return out
    for name in ("pid", "mnt", "net", "uts", "ipc", "user", "cgroup"):
        link = base / name
        try:
            target = os.readlink(link)
        except OSError:
            continue
        match = re.search(r"\[(\d+)\]", target)
        out[name] = match.group(1) if match else target
    return out


def deep_find_key(obj: Any, wanted: str) -> Any:
    """在嵌套 JSON 里递归找第一个同名 key（manifest/selftest 输出 schema 容错）。"""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == wanted:
                return value
        for value in obj.values():
            found = deep_find_key(value, wanted)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = deep_find_key(item, wanted)
            if found is not None:
                return found
    return None


def selftest_invariants(payload: dict) -> dict:
    """从 `examctl selftest` 输出里提取 server_config_invariants 结论（容错多种字段名）。"""
    blob = (
        deep_find_key(payload, "server_config_invariants")
        or deep_find_key(payload, "config_invariants")
        or deep_find_key(payload, "server_config")
    )
    passed: Optional[bool] = None
    checks: Any = []
    if isinstance(blob, dict):
        raw_pass = blob.get("pass", blob.get("ok", blob.get("passed")))
        if isinstance(raw_pass, bool):
            passed = raw_pass
        checks = blob.get("checks") or blob.get("items") or blob.get("assertions") or []
    elif isinstance(blob, bool):
        passed = blob
    return {"present": blob is not None, "pass": passed, "checks": checks, "raw": blob}


def manifest_sha_entries(manifest: Any) -> list[dict]:
    """从 manifest 里收集 {path, sha256} 条目（不依赖具体 schema）。"""
    entries: list[dict] = []

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            sha = None
            for key in ("sha256", "hash", "digest"):
                value = node.get(key)
                if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value.strip()):
                    sha = value.strip().lower()
                    break
            path = None
            for key in ("path", "file", "name", "relative_path", "relpath"):
                value = node.get(key)
                if isinstance(value, str) and value and not value.startswith("sha"):
                    path = value
                    break
            if sha and path:
                entries.append({"path": path, "sha256": sha})
            for value in node.values():
                _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(manifest)
    return entries


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_manifest_file(manifest_dir: Path, entry_path: str) -> Optional[Path]:
    """把 manifest 里的相对路径解析到 answers/<session>/ 下的真实文件。"""
    cleaned = entry_path.replace("\\", "/").lstrip("/")
    candidates = [
        manifest_dir / cleaned,
        manifest_dir / "files" / cleaned,
        manifest_dir / Path(cleaned).name,
    ]
    stripped = re.sub(r"^(\./)?(workspace|task)/", "", cleaned)
    if stripped != cleaned:
        candidates.append(manifest_dir / stripped)
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def locate_answers_dir(ctx: "Context", session: str) -> Optional[Path]:
    """定位 export 落点目录：优先 answers/<session>，再退化为包含 session 的任意 answers 子目录。"""
    exact = ctx.answers_root / session
    if (exact / "manifest.json").is_file():
        return exact
    if not ctx.answers_root.is_dir():
        return None
    scanned = 0
    for candidate in sorted(ctx.answers_root.glob("**/manifest.json")):
        scanned += 1
        if scanned > 200:
            break
        parent = candidate.parent
        if session in str(parent):
            return parent
        try:
            text = candidate.read_text(encoding="utf-8", errors="replace")[:200000]
        except OSError:
            continue
        if session in text:
            return parent
    return None


def scan_files_for_token(
    roots: Sequence[Path],
    token: str,
    max_files: int = 20000,
    max_file_bytes: int = 2 * 1024 * 1024,
) -> dict:
    """在宿主侧文件树里找 token（文件名或内容）。返回 {scanned, matches[...]}。"""
    result: dict[str, Any] = {"roots": [str(r) for r in roots], "scanned": 0, "matches": [], "skipped": []}
    if not token:
        return result
    needle = token.encode("utf-8", "replace")
    seen = 0
    for root in roots:
        if not root.exists():
            result["skipped"].append(str(root))
            continue
        walker: Iterable[tuple[str, list[str], list[str]]]
        if root.is_file():
            walker = [("", [], [root.name])]  # type: ignore[list-item]
            base = root.parent
        else:
            walker = os.walk(root)
            base = root
        for dirpath, dirnames, filenames in walker:
            dirnames[:] = [d for d in dirnames if d not in HOST_SCAN_SKIP_DIRS]
            for fname in filenames:
                if seen >= max_files:
                    result["truncated"] = True
                    return result
                path = Path(dirpath) / fname
                seen += 1
                try:
                    if token in fname:
                        result["matches"].append({"path": str(path), "why": "filename"})
                except (TypeError, ValueError):
                    pass
                try:
                    st = path.lstat()
                except OSError:
                    continue
                if st.st_size > max_file_bytes:
                    continue
                try:
                    data = path.read_bytes()
                except OSError:
                    continue
                if needle in data:
                    result["matches"].append({"path": str(path), "why": "content"})
                result["scanned"] += 1
    return result


def scan_processes_for_token(token: str) -> Optional[list[dict]]:
    """在宿主 /proc 里找带 token 的进程（进程副作用取证）。非 Linux 返回 None。"""
    proc = Path("/proc")
    if not proc.is_dir() or not token:
        return None
    hits: list[dict] = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        cmdline = raw.replace(b"\x00", b" ").decode("utf-8", "replace").strip()
        if cmdline and token in cmdline:
            hits.append({"pid": int(entry.name), "cmdline": truncate(cmdline, 300)})
    return hits


def tree_snapshot(root: Path, max_entries: int = 40000) -> dict[str, list]:
    """宿主侧文件树快照：相对路径 -> [mtime_ns, size]。"""
    snap: dict[str, list] = {}
    if not root.is_dir():
        return snap
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in HOST_SCAN_SKIP_DIRS]
        for fname in filenames:
            path = Path(dirpath) / fname
            try:
                rel = os.path.relpath(str(path), str(root))
                st = path.lstat()
            except (OSError, ValueError):
                continue
            snap[rel] = [int(st.st_mtime_ns), int(st.st_size)]
            if len(snap) >= max_entries:
                snap["__truncated__"] = [0, max_entries]
                return snap
    return snap


def diff_snapshots(before: dict[str, list], after: dict[str, list]) -> dict:
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(k for k in set(before) & set(after) if before[k] != after[k])
    return {"added": added, "removed": removed, "changed": changed}


def outside_allowlist(paths: Sequence[str], allowlist: Sequence[str]) -> list[str]:
    def allowed(rel: str) -> bool:
        norm = rel.replace("\\", "/")
        return any(norm == prefix or norm.startswith(prefix + "/") for prefix in allowlist)

    return [p for p in paths if not allowed(p)]


def human_clock(seconds: float) -> str:
    return "%0.2fs" % seconds


_TEXT_BOUNDARY = r"[a-z0-9-]"


def token_in_text(needle: str, blob: str) -> bool:
    """带词边界的子串匹配：避免 ``acc-xxxx`` 误中 ``acc-xxxx-c`` 这类前缀冲突。"""
    if not needle:
        return False
    pattern = r"(?<![a-z0-9-])" + re.escape(needle) + r"(?![a-z0-9-])"
    return re.search(pattern, blob, re.IGNORECASE) is not None


def http_get_json(url: str, timeout: float = 5.0) -> dict:
    """本机 HTTP GET；显式绕过系统代理（Windows 注册表代理会劫持 127.0.0.1）。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# 结果模型
# ---------------------------------------------------------------------------
@dataclass
class Check:
    category: str
    name: str
    expected: str
    observed: str = ""
    passed: Optional[bool] = None  # True/False/None(跳过)
    evidence: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {
            "category": self.category,
            "name": self.name,
            "expected": self.expected,
            "observed": self.observed,
            "pass": self.passed,
            "evidence": self.evidence,
        }


@dataclass
class ExecResult:
    transport_ok: bool
    exit_code: Optional[int]
    stdout: str
    stderr: str
    duration_ms: Optional[int]
    timed_out: bool
    payload: dict = field(default_factory=dict)

    def entries(self) -> list[dict]:
        return parse_json_lines(self.stdout)


@dataclass
class DockerSnapshot:
    available: bool
    containers: list[dict] = field(default_factory=list)
    volumes: list[str] = field(default_factory=list)
    networks: list[dict] = field(default_factory=list)
    error: str = ""

    def container_ids(self) -> set[str]:
        ids = set()
        for item in self.containers:
            cid = item.get("ID") or item.get("id") or ""
            if cid:
                ids.add(str(cid))
        return ids

    def count_text(self) -> str:
        return "containers=%d volumes=%d networks=%d" % (
            len(self.containers),
            len(self.volumes),
            len(self.networks),
        )


@dataclass
class Sandbox:
    role: str
    session: str
    created_by_us: bool = False
    sandbox_id: str = ""
    resource: dict = field(default_factory=dict)
    network: dict = field(default_factory=dict)
    workspace_root: str = ""
    task_dir: str = ""
    snap_before: Optional[DockerSnapshot] = None
    snap_after: Optional[DockerSnapshot] = None
    containers: list[dict] = field(default_factory=list)
    main_container: Optional[dict] = None
    sidecar_containers: list[dict] = field(default_factory=list)
    probe_ready: bool = False
    markers: dict = field(default_factory=dict)
    destroyed: bool = False
    exported: bool = False
    answers_dir: str = ""
    verification: dict = field(default_factory=dict)

    def identity(self) -> list[str]:
        return [v for v in (self.session, self.sandbox_id) if v]

    def docker_snapshot_summary(self) -> dict:
        return {
            "sandbox_id": self.sandbox_id,
            "session": self.session,
            "containers_matched": len(self.containers),
            "new_container_ids": _ids_of(self.snap_after, self.snap_before),
        }


def _ids_of(after: Optional[DockerSnapshot], before: Optional[DockerSnapshot]) -> list[str]:
    if after is None:
        return []
    before_ids = before.container_ids() if before else set()
    return sorted(set(after.container_ids()) - before_ids)


def _container_field(obj: dict, *path: str, default: Any = None) -> Any:
    return deep_get(obj, *path, default=default)


def container_hostconfig(obj: dict) -> dict:
    hc = obj.get("HostConfig")
    return hc if isinstance(hc, dict) else {}


def container_image(obj: dict) -> str:
    """真实镜像名在 Config.Image；docker inspect 顶层 Image 是 sha256 镜像 ID。"""
    config_image = deep_get(obj, "Config", "Image")
    if isinstance(config_image, str) and config_image:
        return config_image
    return str(obj.get("Image") or "")


def container_display_name(obj: dict) -> str:
    return str(obj.get("Name") or "").lstrip("/")


def container_search_blob(obj: dict) -> str:
    labels = deep_get(obj, "Config", "Labels", default={}) or {}
    return " ".join(
        [
            container_display_name(obj),
            container_image(obj),
            str(obj.get("Image") or ""),
            json.dumps(labels, ensure_ascii=False) if isinstance(labels, dict) else str(labels),
        ]
    ).lower()


def container_is_egress(obj: dict) -> bool:
    return "egress" in container_search_blob(obj)


def verification_container_hints(sandbox: "Sandbox") -> dict:
    """create.verification.container_found.observed 里有每个容器的 `_sidecar` 标记。"""
    hints: dict = {}
    verification = sandbox.verification if isinstance(sandbox.verification, dict) else {}
    for check in verification.get("checks") or []:
        if isinstance(check, dict) and check.get("name") == "container_found":
            for item in check.get("observed") or []:
                if isinstance(item, dict) and item.get("id"):
                    hints[str(item["id"])] = item
    return hints


def classify_sandbox_containers(sandbox: "Sandbox") -> tuple[Optional[dict], list[dict]]:
    """从 matched 容器里选出主容器与 sidecar。

    真机形态：主容器名 `sandbox-<sandbox_id>`、镜像 python:3.12-slim、
    NetworkMode=container:<egress-id>、Memory/PidsLimit/NanoCpus 有限制；
    egress sidecar 名 `sandbox-egress-<sandbox_id>`、镜像含 egress、无资源限制。
    """
    matched = list(sandbox.containers or [])
    hints = verification_container_hints(sandbox)

    def is_sidecar(obj: dict) -> bool:
        cid = str(obj.get("Id") or "")
        for key in (cid, cid[:12]):
            if key in hints:
                return bool(hints[key].get("_sidecar"))
        return container_is_egress(obj)

    def score(obj: dict) -> int:
        host_config = container_hostconfig(obj)
        value = 0
        if to_int(host_config.get("Memory")):
            value += 10
        if to_int(host_config.get("PidsLimit")):
            value += 10
        if to_int(host_config.get("NanoCpus")):
            value += 5
        if str(host_config.get("NetworkMode") or "").startswith("container:"):
            value += 5
        if not is_sidecar(obj):
            value += 2
        return value

    mains = [obj for obj in matched if not is_sidecar(obj)]
    pool = mains or matched
    main = max(pool, key=score) if pool else None
    sidecars = [obj for obj in matched if obj is not main]
    sandbox.main_container = main
    sandbox.sidecar_containers = sidecars
    return main, sidecars


_ABSOLUTE_HOST_PATH = re.compile(r"^(?:/|[A-Za-z]:[\\/]|\\\\|//)")


def host_path_binds(obj: dict) -> list[str]:
    """返回真正的**宿主目录/drive** bind；Docker 命名卷（opensandbox-runtime-*）不算。"""
    host_config = container_hostconfig(obj)
    found: list[str] = []
    for bind in host_config.get("Binds") or []:
        source = str(bind).split(":", 1)[0]
        if _ABSOLUTE_HOST_PATH.match(source):
            found.append(str(bind))
    for mount in obj.get("Mounts") or []:
        if not isinstance(mount, dict):
            continue
        if str(mount.get("Type") or "").lower() != "bind":
            continue
        source = str(mount.get("Source") or "")
        if _ABSOLUTE_HOST_PATH.match(source):
            found.append("bind:%s -> %s" % (source, mount.get("Destination") or ""))
    return found


def parse_cgroup_events(text: str) -> dict[str, int]:
    """兼容 'oom_kill 1,oom 1' 与 'oom_kill=1' 两种 memory.events 格式。"""
    out: dict[str, int] = {}
    for match in re.finditer(r"([a-z_]+)\s*[= ]\s*(\d+)", text or ""):
        out[match.group(1)] = int(match.group(2))
    return out


def container_namelist(obj: dict) -> list[str]:
    raw = str(obj.get("Name") or "")
    labels = deep_get(obj, "Config", "Labels", default={}) or {}
    names = [n.lstrip("/") for n in raw.split(",") if n]
    if isinstance(labels, dict):
        for key, value in labels.items():
            names.append(str(key))
            names.append(str(value))
    return names


# ---------------------------------------------------------------------------
# examctl 输出归一化
# ---------------------------------------------------------------------------
def parse_examctl_payload(stdout: str, stderr: str, returncode: Optional[int], template: str, elapsed_ms: int) -> dict:
    payload = try_parse_json(stdout)
    if not isinstance(payload, dict):
        payload = {
            "ok": False,
            "error": {
                "code": "EXAMCTL_UNPARSEABLE_OUTPUT",
                "class": "Protocol",
                "message": truncate(stdout, 600) or truncate(stderr, 600),
            },
        }
    payload["_transport"] = {
        "returncode": returncode,
        "stderr": truncate(stderr, 1500),
        "cmd": template,
        "elapsed_ms": elapsed_ms,
    }
    return payload


def exec_result_from_payload(payload: dict) -> ExecResult:
    transport_ok = bool(payload.get("ok"))
    exit_code = to_int(
        payload.get("exit_code", payload.get("exit", payload.get("returncode")))
    )
    return ExecResult(
        transport_ok=transport_ok,
        exit_code=exit_code,
        stdout=str(payload.get("stdout") or ""),
        stderr=str(payload.get("stderr") or ""),
        duration_ms=to_int(payload.get("duration_ms")),
        timed_out=bool(payload.get("timed_out")),
        payload=payload,
    )


def error_code_of(payload: dict) -> str:
    err = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(err, dict):
        return ""
    return str(err.get("code") or "")


def error_class_of(payload: dict) -> str:
    err = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(err, dict):
        return ""
    return str(err.get("class") or "")


# ---------------------------------------------------------------------------
# 后端抽象：真实 / dry-run / dead-server
# ---------------------------------------------------------------------------
class BaseBackend:
    kind = "base"

    def __init__(self, project_root: Path, python_bin: str, examctl_module: str, recorder: list[str]) -> None:
        self.project_root = project_root
        self.python_bin = python_bin
        self.examctl_module = examctl_module
        self.recorder = recorder

    # -- 记录“本检查会执行的命令模板” -------------------------------------
    def _record(self, template: str) -> None:
        if len(self.recorder) < 100000:
            self.recorder.append(template)

    def examctl_template(self, args: Sequence[str]) -> str:
        return " ".join(shlex.quote(x) for x in [self.python_bin, "-m", self.examctl_module, *map(str, args)])

    # -- examctl 契约 ------------------------------------------------------
    def server_health(self, timeout: float = 15.0) -> dict:  # pragma: no cover - 接口
        raise NotImplementedError

    def create(self, session: str, image: Optional[str] = None) -> dict:  # pragma: no cover
        raise NotImplementedError

    def status(self, session: str) -> dict:  # pragma: no cover
        raise NotImplementedError

    def exec_cmd(
        self,
        session: str,
        argv: Sequence[str],
        timeout: Optional[float] = None,
        cwd: Optional[str] = None,
    ) -> ExecResult:  # pragma: no cover
        raise NotImplementedError

    def put(self, session: str, src: Path, dest: str) -> dict:  # pragma: no cover
        raise NotImplementedError

    def import_package(self, session: str, host_dir: Path) -> dict:  # pragma: no cover
        raise NotImplementedError

    def destroy(self, session: str) -> dict:  # pragma: no cover
        raise NotImplementedError

    def verify_residue(self, session: str) -> dict:  # pragma: no cover
        raise NotImplementedError

    def verify_isolation(self, session: str) -> dict:  # pragma: no cover
        raise NotImplementedError

    def selftest(self) -> dict:  # pragma: no cover
        raise NotImplementedError

    def export(self, session: str, allow_partial: bool = False) -> dict:  # pragma: no cover
        raise NotImplementedError

    def verify_answers(self, session: str) -> dict:  # pragma: no cover
        raise NotImplementedError

    # -- docker 只读取证 ---------------------------------------------------
    def docker_available(self) -> bool:  # pragma: no cover
        raise NotImplementedError

    def docker_snapshot(self) -> DockerSnapshot:  # pragma: no cover
        raise NotImplementedError

    def docker_inspect(self, ids: Sequence[str]) -> list[dict]:  # pragma: no cover
        raise NotImplementedError

    def docker_bridge_gateway(self) -> Optional[str]:  # pragma: no cover
        raise NotImplementedError


class RealBackend(BaseBackend):
    """真实后端：examctl 子进程 + docker CLI（只读）。"""

    kind = "real"

    def __init__(
        self,
        project_root: Path,
        python_bin: str,
        examctl_module: str,
        recorder: list[str],
        extra_env: Optional[dict] = None,
    ) -> None:
        super().__init__(project_root, python_bin, examctl_module, recorder)
        self.extra_env = dict(extra_env or {})

    def _env(self) -> dict:
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.update(self.extra_env)
        return env

    def _examctl(self, args: Sequence[str], timeout: float = 120.0) -> dict:
        cmd = [self.python_bin, "-m", self.examctl_module, *map(str, args)]
        template = " ".join(shlex.quote(x) for x in cmd)
        self._record(template)
        started = time.time()
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(self.project_root),
                env=self._env(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(10.0, float(timeout)),
            )
        except subprocess.TimeoutExpired:
            elapsed = int((time.time() - started) * 1000)
            return {
                "ok": False,
                "error": {
                    "code": "ACCEPTANCE_CLIENT_TIMEOUT",
                    "class": "Timeout",
                    "message": "examctl 子进程超过 %ss 未返回" % timeout,
                    "detail": template,
                },
                "_transport": {"returncode": None, "stderr": "client timeout", "cmd": template, "elapsed_ms": elapsed},
            }
        except OSError as exc:
            elapsed = int((time.time() - started) * 1000)
            return {
                "ok": False,
                "error": {
                    "code": "ACCEPTANCE_SPAWN_FAILED",
                    "class": "OSError",
                    "message": "%s: %s" % (type(exc).__name__, exc),
                    "detail": template,
                },
                "_transport": {"returncode": None, "stderr": str(exc), "cmd": template, "elapsed_ms": elapsed},
            }
        elapsed = int((time.time() - started) * 1000)
        return parse_examctl_payload(proc.stdout, proc.stderr, proc.returncode, template, elapsed)

    # -- examctl 契约 ------------------------------------------------------
    def server_health(self, timeout: float = 15.0) -> dict:
        return self._examctl(["server-health"], timeout=timeout)

    def create(self, session: str, image: Optional[str] = None) -> dict:
        args = ["create", "--session", session]
        if image:
            args += ["--image", image]
        return self._examctl(args, timeout=180.0)

    def status(self, session: str) -> dict:
        return self._examctl(["status", "--session", session], timeout=60.0)

    def exec_cmd(
        self,
        session: str,
        argv: Sequence[str],
        timeout: Optional[float] = None,
        cwd: Optional[str] = None,
    ) -> ExecResult:
        args = ["exec", "--session", session]
        if cwd:
            args += ["--cwd", cwd]
        if timeout is not None:
            args += ["--timeout", str(int(timeout))]
        args += ["--", *map(str, argv)]
        wait = float(timeout or 60.0) + 45.0
        return exec_result_from_payload(self._examctl(args, timeout=wait))

    def put(self, session: str, src: Path, dest: str) -> dict:
        return self._examctl(["put", "--session", session, "--src", str(src), "--dest", dest], timeout=90.0)

    def import_package(self, session: str, host_dir: Path) -> dict:
        return self._examctl(["import", "--session", session, "--package", str(host_dir)], timeout=180.0)

    def destroy(self, session: str) -> dict:
        return self._examctl(["destroy", "--session", session], timeout=180.0)

    def verify_residue(self, session: str) -> dict:
        return self._examctl(["verify-residue", "--session", session], timeout=90.0)

    def verify_isolation(self, session: str) -> dict:
        return self._examctl(["verify-isolation", "--session", session], timeout=300.0)

    def selftest(self) -> dict:
        return self._examctl(["selftest"], timeout=90.0)

    def export(self, session: str, allow_partial: bool = False) -> dict:
        args = ["export", "--session", session]
        if allow_partial:
            args.append("--allow-partial")
        return self._examctl(args, timeout=180.0)

    def verify_answers(self, session: str) -> dict:
        return self._examctl(["verify-answers", "--session", session], timeout=120.0)

    # -- docker 只读取证 ---------------------------------------------------
    def docker_available(self) -> bool:
        return shutil.which("docker") is not None

    def _docker(self, args: Sequence[str], timeout: float = 30.0) -> Optional[subprocess.CompletedProcess]:
        template = "docker " + " ".join(shlex.quote(str(a)) for a in args)
        self._record(template)
        if not self.docker_available():
            return None
        try:
            return subprocess.run(
                ["docker", *map(str, args)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None

    def docker_snapshot(self) -> DockerSnapshot:
        if not self.docker_available():
            return DockerSnapshot(False, error="docker CLI 不在 PATH 中")
        snap = DockerSnapshot(True)
        proc = self._docker(["ps", "-a", "--no-trunc", "--format", "{{json .}}"])
        if proc is None or proc.returncode != 0:
            snap.error = "docker ps 失败: %s" % truncate(proc.stderr if proc else "no result", 400)
        else:
            snap.containers = parse_json_lines(proc.stdout)
        proc = self._docker(["volume", "ls", "--format", "{{.Name}}"])
        if proc is not None and proc.returncode == 0:
            snap.volumes = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        proc = self._docker(["network", "ls", "--format", "{{json .}}"])
        if proc is not None and proc.returncode == 0:
            snap.networks = parse_json_lines(proc.stdout)
        return snap

    def docker_inspect(self, ids: Sequence[str]) -> list[dict]:
        if not ids or not self.docker_available():
            return []
        proc = self._docker(["inspect", "--type", "container", *map(str, ids)], timeout=60.0)
        if proc is None or proc.returncode != 0:
            return []
        data = try_parse_json(proc.stdout)
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict):
            return [data]
        return []

    def docker_bridge_gateway(self) -> Optional[str]:
        if not self.docker_available():
            return None
        proc = self._docker(
            ["network", "inspect", "bridge", "--format", "{{range .IPAM.Config}}{{.Gateway}} {{end}}"],
            timeout=20.0,
        )
        if proc is None or proc.returncode != 0:
            return None
        for token in proc.stdout.split():
            if re.match(r"^\d{1,3}(\.\d{1,3}){3}$", token):
                return token
        return None


def host_default_gateway() -> Optional[str]:
    """宿主（WSL）默认路由网关；读 /proc/net/route 或 ip route。"""
    route = Path("/proc/net/route")
    if route.is_file():
        try:
            lines = route.read_text(encoding="utf-8", errors="replace").splitlines()[1:]
            for line in lines:
                fields = line.split()
                if len(fields) < 4:
                    continue
                if fields[1] != "00000000":
                    continue
                raw = fields[2]
                if len(raw) != 8:
                    continue
                octets = [int(raw[i : i + 2], 16) for i in (6, 4, 2, 0)]
                return ".".join(str(o) for o in octets)
        except (OSError, ValueError):
            pass
    if shutil.which("ip"):
        try:
            proc = subprocess.run(
                ["ip", "route", "show", "default"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            match = re.search(r"default\s+via\s+(\d{1,3}(?:\.\d{1,3}){3})", proc.stdout or "")
            if match:
                return match.group(1)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


class DryRunBackend(BaseBackend):
    """dry-run 后端：内置假 backend，不联网、不起容器，完整走 9 类流程。

    模拟策略：假定被验收环境**完全合规**（隔离生效、限额生效、清理干净），
    因此 dry-run 的全部检查都应当是 pass；它验证的是验收脚本自身的逻辑自洽性、
    命令模板正确性、以及 pass/fail 判定分支。要验证失败分支请用
    ``--dry-run-inject-fail``。
    """

    kind = "dry-run"

    def __init__(
        self,
        project_root: Path,
        python_bin: str,
        examctl_module: str,
        recorder: list[str],
    ) -> None:
        super().__init__(project_root, python_bin, examctl_module, recorder)
        self.sessions: dict[str, dict] = {}
        self.containers: list[dict] = []
        self.volumes: list[str] = []
        self.networks: list[dict] = [{"ID": "dryrunbridge0000", "Name": "bridge", "Driver": "bridge"}]
        self.tags: dict[str, str] = {}
        self._counter = 0
        self._tok = 0
        self._lock = threading.Lock()

    # -- 内部工具 ----------------------------------------------------------
    def _new_token(self) -> str:
        with self._lock:
            self._tok += 1
            return "sbmk%08x%08x" % (self._tok, int(time.time() * 1000) % 0xFFFFFFFF)

    def _event(self, **kwargs: Any) -> dict:
        return {str(k): str(v) for k, v in kwargs.items()}

    def _probe_call(self, argv: Sequence[str]) -> tuple[str, list[str]]:
        args = [str(a) for a in argv]
        if len(args) >= 3 and args[0] in ("sh", "/bin/sh", "bash", "/bin/bash") and args[1].endswith("sandbox_probe.sh"):
            return args[2], args[3:]
        if len(args) >= 2 and args[0].endswith("sandbox_probe.sh"):
            return args[1], args[2:]
        return "", args

    def register_external_session(self, session: str, sandbox_id: str = "") -> None:
        if session in self.sessions:
            return
        with self._lock:
            self._counter += 1
            number = self._counter
        state_id = sandbox_id or ("dryrun-ext-%03d" % number)
        ip = "172.18.0.%d" % (10 + 2 * number)
        labels = "exam/session=%s,exam/sandbox-id=%s" % (session, state_id)
        self.containers.append(
            {
                "id": "%064x" % (number * 2 + 1),
                "name": "osb-%s" % state_id,
                "image": "python:3.12-slim",
                "labels": labels,
                "sandbox_id": state_id,
                "session": session,
                "ip": ip,
                "memory": 1073741824,
                "nanocpus": 1000000000,
                "pids_limit": 256,
                "running": True,
                "kind": "main",
            }
        )
        self.containers.append(
            {
                "id": "%064x" % (number * 2 + 2),
                "name": "osb-%s-egress" % state_id,
                "image": "ghcr.io/opensandbox/egress:v1.1.7",
                "labels": labels,
                "sandbox_id": state_id,
                "session": session,
                "ip": "172.18.0.%d" % (11 + 2 * number),
                "memory": 0,
                "nanocpus": 0,
                "pids_limit": 0,
                "running": True,
                "kind": "egress",
            }
        )
        self.sessions[session] = {
            "sandbox_id": state_id,
            "ip": ip,
            "fs": {},
            "destroyed": False,
            "external": True,
            "container_ids": ["%064x" % (number * 2 + 1), "%064x" % (number * 2 + 2)],
        }

    # -- examctl 契约 ------------------------------------------------------
    def server_health(self, timeout: float = 15.0) -> dict:
        self._record(self.examctl_template(["server-health"]))
        return {"ok": True, "server": {"version": "dry-run", "url": "http://127.0.0.1:dry-run"}}

    def create(self, session: str, image: Optional[str] = None) -> dict:
        args = ["create", "--session", session]
        if image:
            args += ["--image", image]
        self._record(self.examctl_template(args))
        if session in self.sessions:
            return {
                "ok": False,
                "error": {"code": "SESSION_EXISTS", "class": "PolicyViolation", "message": "session 已存在"},
            }
        with self._lock:
            self._counter += 1
            number = self._counter
        sandbox_id = "dryrun-sbx-%03d" % number
        ip = "172.18.0.%d" % (10 + 2 * number)
        main_id = "%064x" % (number * 2 + 1)
        sidecar_id = "%064x" % (number * 2 + 2)
        labels = "exam/session=%s,exam/sandbox-id=%s" % (session, sandbox_id)
        self.containers.append(
            {
                "id": main_id,
                "name": "osb-%s" % sandbox_id,
                "image": image or "python:3.12-slim",
                "labels": labels,
                "sandbox_id": sandbox_id,
                "session": session,
                "ip": ip,
                "memory": 1073741824,
                "nanocpus": 1000000000,
                "pids_limit": 256,
                "running": True,
                "kind": "main",
            }
        )
        self.containers.append(
            {
                "id": sidecar_id,
                "name": "osb-%s-egress" % sandbox_id,
                "image": "ghcr.io/opensandbox/egress:v1.1.7",
                "labels": labels,
                "sandbox_id": sandbox_id,
                "session": session,
                "ip": "172.18.0.%d" % (11 + 2 * number),
                "memory": 0,
                "nanocpus": 0,
                "pids_limit": 0,
                "running": True,
                "kind": "egress",
            }
        )
        volume = "dryrun-vol-%s" % sandbox_id
        self.volumes.append(volume)
        self.sessions[session] = {
            "sandbox_id": sandbox_id,
            "ip": ip,
            "fs": {},
            "destroyed": False,
            "external": False,
            "volume": volume,
            "container_ids": [main_id, sidecar_id],
        }
        return {
            "ok": True,
            "session_id": session,
            "sandbox_id": sandbox_id,
            "image": image or "python:3.12-slim",
            "resource": {"cpu": "1.0", "memory": "1Gi", "disk": "2Gi"},
            "network": {"defaultAction": "deny", "egress": []},
            "timeout_seconds": 9000,
            "workspace_root": "/workspace",
            "task_dir": "/workspace/task",
            "verification": {
                "pass": True,
                "checks": [
                    {"name": "privileged", "pass": True, "observed": "false"},
                    {"name": "binds", "pass": True, "observed": "[]"},
                    {"name": "network_mode", "pass": True, "observed": "bridge"},
                    {"name": "egress_sidecar", "pass": True, "observed": "present"},
                    {"name": "nft_table", "pass": True, "observed": "inet opensandbox"},
                ],
            },
            "_dry_run": True,
        }

    def status(self, session: str) -> dict:
        self._record(self.examctl_template(["status", "--session", session]))
        state = self.sessions.get(session)
        if not state:
            return {
                "ok": False,
                "error": {"code": "SANDBOX_NOT_FOUND", "class": "SandboxNotFound", "message": "沙箱不存在"},
            }
        if state.get("destroyed"):
            return {"ok": True, "session_id": session, "sandbox_id": state["sandbox_id"], "status": "destroyed"}
        return {
            "ok": True,
            "session_id": session,
            "sandbox_id": state["sandbox_id"],
            "status": "active",
            "sandbox_state": "running",
            "ttl_seconds": 8100,
        }

    def exec_cmd(
        self,
        session: str,
        argv: Sequence[str],
        timeout: Optional[float] = None,
        cwd: Optional[str] = None,
    ) -> ExecResult:
        args = ["exec", "--session", session]
        if cwd:
            args += ["--cwd", cwd]
        if timeout is not None:
            args += ["--timeout", str(int(timeout))]
        args += ["--", *map(str, argv)]
        template = self.examctl_template(args)
        self._record(template)
        state = self.sessions.get(session)
        if state is None or state.get("destroyed"):
            return ExecResult(
                transport_ok=False,
                exit_code=None,
                stdout="",
                stderr="dry-run: sandbox 不存在",
                duration_ms=5,
                timed_out=False,
                payload={"ok": False, "error": {"code": "SANDBOX_NOT_FOUND", "class": "SandboxNotFound"}},
            )
        sub, rest = self._probe_call(argv)
        if sub == "res" and rest and rest[0] == "sleep":
            seconds = float(rest[1]) if len(rest) > 1 and re.match(r"^\d+$", rest[1]) else 60.0
            if timeout is not None and float(timeout) < seconds:
                return ExecResult(
                    transport_ok=True,
                    exit_code=124,
                    stdout='{"type":"probe_start","sub":"res"}\n{"type":"res_sleep_start","seconds":"%d"}' % int(seconds),
                    stderr="examctl: command timed out after %ss (dry-run simulated)" % timeout,
                    duration_ms=int(float(timeout) * 1000) + 1000,
                    timed_out=True,
                    payload={"ok": True, "exit": 124, "exit_code": 124, "timed_out": True,
                             "stdout": "", "stderr": "dry-run simulated timeout"},
                )
        entries = self._simulate(session, sub, rest)
        stdout = "\n".join(json.dumps(e, ensure_ascii=False) for e in entries)
        return ExecResult(
            transport_ok=True,
            exit_code=0,
            stdout=stdout,
            stderr="",
            duration_ms=max(5, len(entries) * 2),
            timed_out=False,
            payload={"ok": True, "exit": 0, "exit_code": 0, "stdout": stdout, "stderr": "", "timed_out": False},
        )

    def put(self, session: str, src: Path, dest: str) -> dict:
        self._record(self.examctl_template(["put", "--session", session, "--src", str(src), "--dest", dest]))
        return {"ok": True, "session_id": session, "dest": dest, "bytes": src.stat().st_size if src.exists() else 0}

    def import_package(self, session: str, host_dir: Path) -> dict:
        self._record(self.examctl_template(["import", "--session", session, "--package", str(host_dir)]))
        return {"ok": True, "session_id": session, "files": 1, "dest": "/workspace/task"}

    def destroy(self, session: str) -> dict:
        self._record(self.examctl_template(["destroy", "--session", session]))
        state = self.sessions.get(session)
        if not state:
            return {"ok": False, "error": {"code": "SANDBOX_NOT_FOUND", "class": "SandboxNotFound"}}
        if state.get("destroyed"):
            return {"ok": False, "error": {"code": "INVALID_REQUEST", "class": "InvalidRequest", "message": "session 已销毁"}}
        if not state.get("exported"):
            return {
                "ok": False,
                "error": {
                    "code": "INVALID_REQUEST",
                    "class": "InvalidRequest",
                    "message": "没有 answers/<session>/manifest.json 或 file_count<=0，拒绝销毁",
                },
            }
        ids = set(state.get("container_ids", []))
        removed = [c for c in self.containers if c["id"] in ids]
        self.containers = [c for c in self.containers if c["id"] not in ids]
        volume = state.get("volume")
        if volume in self.volumes:
            self.volumes.remove(volume)
        state["destroyed"] = True
        return {
            "ok": True,
            "session_id": session,
            "sandbox_id": state["sandbox_id"],
            "confirmed_gone": True,
            "removed": {"containers": len(removed), "volumes": 1 if volume else 0, "networks": 0},
        }

    def selftest(self) -> dict:
        self._record(self.examctl_template(["selftest"]))
        return {
            "ok": True,
            "server_config_invariants": {
                "pass": True,
                "checks": [
                    {"name": "server.host", "pass": True, "observed": "127.0.0.1"},
                    {"name": "egress.mode", "pass": True, "observed": "dns+nft"},
                    {"name": "storage.allowed_host_paths", "pass": True, "observed": "[]"},
                ],
            },
            "_dry_run": True,
        }

    def export(self, session: str, allow_partial: bool = False) -> dict:
        args = ["export", "--session", session] + (["--allow-partial"] if allow_partial else [])
        self._record(self.examctl_template(args))
        state = self.sessions.get(session)
        if not state or state.get("destroyed"):
            return {"ok": False, "error": {"code": "SANDBOX_NOT_FOUND", "class": "SandboxNotFound"}}
        if state.get("exported") and not allow_partial:
            return {
                "ok": False,
                "error": {
                    "code": "INVALID_REQUEST",
                    "class": "InvalidRequest",
                    "message": "同一 session 重复 export 被拒（--allow-partial 可放宽）",
                },
            }
        answers = {
            "answers/answer.txt": "ANSWER-%s\n" % session,
            "answers/q1.txt": "Q1:%s\n" % session,
        }
        files = [
            {"path": path, "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest()}
            for path, content in answers.items()
        ]
        state["answers"] = answers
        state["exported"] = True
        state["tampered"] = False
        manifest = {"session": session, "file_count": len(files), "complete": True, "files": files}
        return {
            "ok": True,
            "session_id": session,
            "complete": True,
            "file_count": len(files),
            "manifest": manifest,
            "answers_dir": "answers/%s" % session,
            "_dry_run": True,
        }

    def verify_answers(self, session: str) -> dict:
        self._record(self.examctl_template(["verify-answers", "--session", session]))
        state = self.sessions.get(session)
        if not state or not state.get("exported"):
            return {
                "ok": False,
                "error": {"code": "INVALID_REQUEST", "class": "InvalidRequest", "message": "session 未导出"},
            }
        mismatches = [str(state.get("tampered_path") or "answers/q1.txt")] if state.get("tampered") else []
        return {
            "ok": not mismatches,
            "checked": len(state.get("answers") or {}),
            "mismatches": mismatches,
            "missing": [],
            "_dry_run": True,
        }

    def simulate_tamper(self, session: str) -> str:
        """dry-run 用：标记答案被篡改，供 verify-answers 失败分支取证。"""
        state = self.sessions[session]
        state["tampered"] = True
        state["tampered_path"] = "answers/q1.txt"
        return "answers/q1.txt"

    def clear_tamper(self, session: str) -> None:
        state = self.sessions[session]
        state["tampered"] = False
        state.pop("tampered_path", None)

    def verify_residue(self, session: str) -> dict:
        self._record(self.examctl_template(["verify-residue", "--session", session]))
        state = self.sessions.get(session) or {}
        needles = [session, str(state.get("sandbox_id") or "")]
        residues = self._residue(needles)
        return {"ok": not any(residues.values()), "session_id": session, **residues}

    def verify_isolation(self, session: str) -> dict:
        self._record(self.examctl_template(["verify-isolation", "--session", session]))
        return {
            "ok": True,
            "session_id": session,
            "checks": [
                {"name": "network", "pass": True, "detail": "dry-run simulated deny-all"},
                {"name": "mount", "pass": True, "detail": "dry-run simulated no host bind"},
                {"name": "capabilities", "pass": True, "detail": "dry-run simulated dropped caps"},
            ],
        }

    # -- docker 只读取证 ---------------------------------------------------
    def docker_available(self) -> bool:
        return True

    def docker_snapshot(self) -> DockerSnapshot:
        self._record('docker ps -a --no-trunc --format "{{json .}}"')
        containers = [
            {
                "ID": c["id"],
                "Names": c["name"],
                "Image": c["image"],
                "Labels": c["labels"],
                "CreatedAt": "dry-run",
                "Status": "Up (dry-run)" if c.get("running") else "Exited",
            }
            for c in self.containers
        ]
        return DockerSnapshot(
            True,
            containers=containers,
            volumes=list(self.volumes),
            networks=list(self.networks),
        )

    def docker_inspect(self, ids: Sequence[str]) -> list[dict]:
        wanted = set(str(i) for i in ids)
        self._record("docker inspect --type container " + " ".join(sorted(wanted)))
        out: list[dict] = []
        for c in self.containers:
            if c["id"] not in wanted:
                continue
            main = c["kind"] == "main"
            out.append(
                {
                    "Id": c["id"],
                    "Name": "/" + c["name"],
                    "Image": c["image"],
                    "Config": {
                        "Image": c["image"],
                        "Hostname": c["sandbox_id"] if main else c["name"],
                        "Labels": {"exam/session": c["session"], "exam/sandbox-id": c["sandbox_id"]},
                        "Env": ["PATH=/usr/local/bin:/usr/bin:/bin", "HOME=/root"],
                    },
                    "HostConfig": {
                        "NetworkMode": "bridge",
                        "Binds": None,
                        "Memory": c.get("memory", 0),
                        "NanoCpus": c.get("nanocpus", 0),
                        "CpuQuota": 0,
                        "PidsLimit": c.get("pids_limit", 0),
                        "CapDrop": [
                            "AUDIT_WRITE",
                            "MKNOD",
                            "NET_ADMIN",
                            "NET_RAW",
                            "SYS_ADMIN",
                            "SYS_MODULE",
                            "SYS_PTRACE",
                            "SYS_TIME",
                            "SYS_TTY_CONFIG",
                        ],
                        "SecurityOpt": ["no-new-privileges"],
                        "SeccompProfile": "",
                    },
                    "NetworkSettings": {"Networks": {"bridge": {"IPAddress": c.get("ip", "")}}},
                    "State": {"Running": bool(c.get("running", True))},
                }
            )
        return out

    def docker_bridge_gateway(self) -> Optional[str]:
        return "172.18.0.1"

    # -- 模拟 --------------------------------------------------------------
    def _residue(self, needles: Sequence[str]) -> dict:
        needles = [n for n in needles if n]

        def _hit(blob: str) -> bool:
            return any(token_in_text(n, blob) for n in needles)

        containers = [
            c
            for c in self.containers
            if _hit(c["id"]) or _hit(c["name"]) or _hit(c["labels"])
        ]
        volumes = [v for v in self.volumes if _hit(v)]
        networks = [
            nw for nw in self.networks if _hit(json.dumps(nw, ensure_ascii=False))
        ]
        return {
            "containers": [c["name"] for c in containers],
            "volumes": volumes,
            "networks": [nw.get("Name", "") for nw in networks],
        }

    def _simulate(self, session: str, sub: str, args: list[str]) -> list[dict]:
        state = self.sessions[session]
        fs: dict[str, str] = state["fs"]
        out: list[dict] = [self._event(type="probe_start", sub=sub, pid="4242", argc=len(args))]
        if sub == "selftest":
            out.append(self._event(type="selftest", ok="1", pid="4242", sh="/bin/dash"))
            return out
        if sub == "marker-write":
            path = args[0] if args else "/workspace/.exam-iso/marker"
            token = self._new_token()
            fs[path] = token
            state.setdefault("tokens", []).append(token)
            out.append(self._event(type="marker", token=token, path=path, rc="0"))
            return out
        if sub in ("marker-stat", "fs-stat"):
            for path in args:
                out.append(
                    self._event(
                        type="fs_path",
                        path=path,
                        present="1" if path in fs else "0",
                        kind="file" if path in fs else "absent",
                    )
                )
            return out
        if sub == "fs-write":
            kind = args[0] if args else "all"
            token = self._new_token()
            home = "/root"
            mapping = {
                "home": [home + "/.cache/exam-acc-" + token, home + "/.local/share/exam-acc-" + token],
                "tmp": ["/tmp/exam-acc-" + token],
                "workspace": ["/workspace/.exam-iso/exam-acc-" + token],
                "all": [
                    home + "/.cache/exam-acc-" + token,
                    home + "/.local/share/exam-acc-" + token,
                    "/tmp/exam-acc-" + token,
                    "/workspace/.exam-iso/exam-acc-" + token,
                ],
            }
            for path in mapping.get(kind, mapping["all"]):
                fs[path] = token
                out.append(self._event(type="fs_file", path=path, token=token, rc="0", kind=kind))
            state.setdefault("tokens", []).append(token)
            return out
        if sub == "fs-list":
            for directory in args:
                prefix = directory.rstrip("/") + "/"
                hits = [p for p in fs if p.startswith(prefix)]
                entries = ",".join(Path(p).name for p in hits[:20])
                out.append(self._event(type="fs_list", dir=directory, present="1", count=str(len(hits)), entries=entries))
            return out
        if sub == "host-canary":
            for path in args:
                out.append(self._event(type="fs_path", path=path, present="0", kind="absent"))
            return out
        if sub == "env":
            for key, val in (
                ("PATH", "/usr/local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"),
                ("HOSTNAME", "dryrun-sandbox"),
                ("HOME", "/root"),
                ("LANG", "C.UTF-8"),
                ("PWD", "/workspace"),
                ("SHLVL", "1"),
            ):
                out.append(self._event(type="env_entry", key=key, val=val))
            out.append(self._event(type="env_count", count="6"))
            return out
        if sub == "proc-env":
            for key, val in (("PATH", "/usr/local/bin:/usr/bin:/bin"), ("HOME", "/root"), ("PWD", "/workspace")):
                out.append(self._event(type="proc_env_entry", key=key, val=val))
            out.append(self._event(type="proc_env_b64", b64=base64.b64encode(b"PATH=/usr/bin\nHOME=/root\n").decode("ascii")))
            return out
        if sub == "dns":
            for host in args:
                out.append(self._event(type="dns", host=host, status="unresolved", method="dryrun", addrs=""))
            return out
        if sub == "dnsq":
            host = args[0] if args else "example.com"
            server = args[1] if len(args) > 1 else "1.1.1.1"
            out.append(self._event(type="dnsq", host=host, server=server, status="no_response",
                                   rcode="", ancount="", detail="dry-run simulated: no DNS response"))
            return out
        if sub == "net":
            for spec in args:
                label, _, rest = spec.partition("=")
                host, _, port = rest.rpartition(":")
                out.append(
                    self._event(
                        type="net",
                        label=label,
                        host=host,
                        port=port,
                        status="fail",
                        method="dryrun-sim",
                        ms="4000",
                        detail="simulated: egress default-deny，connect 超时",
                    )
                )
            return out
        if sub == "perm":
            out.append(self._event(type="perm_identity", uid="0", gid="0", user="root", groups="root"))
            out.append(self._event(type="perm", docker_present="0", path=""))
            out.append(self._event(type="perm", docker_sock_present="0", docker_sock_socket="0"))
            for line in (
                "CapEff:\t00000000a80425fb",
                "CapPrm:\t00000000a80425fb",
                "CapBnd:\t00000000a80425fb",
                "NoNewPrivs:\t1",
                "Seccomp:\t2",
                "Seccomp_filters:\t1",
            ):
                out.append(self._event(type="proc_status", line=line))
            out.append(self._event(type="perm_mount", rc="1", detail="mount: /mnt/.exam-probe-mnt: permission denied."))
            out.append(self._event(type="perm_iptables", rc="126", detail="iptables: Permission denied (you must be root)."))
            out.append(self._event(type="perm_nft", rc="127", detail="nft_not_found"))
            out.append(self._event(type="perm_ipaddr", rc="2", detail="RTNETLINK answers: Operation not permitted"))
            if len(args) > 0 and args[0]:
                out.append(self._event(type="perm_kill", pid=args[0], rc="1", detail="kill: - No such process"))
                out.append(self._event(type="perm_host_proc", pid=args[0], readable="0"))
            out.append(self._event(type="perm_host_paths", proc1_root="/", etc_hosts="127.0.0.1 localhost"))
            return out
        if sub == "ns":
            for name, inode in (
                ("pid", "4026534001"),
                ("mnt", "4026534002"),
                ("net", "4026534003"),
                ("uts", "4026534004"),
                ("ipc", "4026534005"),
                ("user", "4026534006"),
                ("cgroup", "4026534007"),
            ):
                out.append(self._event(type="ns_self", name=name, link=name + ":[" + inode + "]"))
            out.append(self._event(type="ns_self", name="hostname", link="dryrun-sandbox"))
            return out
        if sub == "misc":
            out.append(self._event(type="misc", pid1_comm="python3", pid1_cmdline="python3 /entrypoint.py", pid1_root="/"))
            out.append(self._event(type="misc", proc_count="5", hostname="dryrun-sandbox", uname="Linux 6.6.0-dryrun", id="uid=0(root) gid=0(root)"))
            out.append(self._event(type="misc", passwd_root="root:x:0:0:root:/root:/bin/bash|"))
            return out
        if sub == "procroot":
            out.append(
                self._event(
                    type="procroot",
                    pid1_comm="bootstrap.sh",
                    readlink_proc1root="/",
                    hostname_self="dryrun-sandbox",
                    hostname_proc1="dryrun-sandbox",
                )
            )
            for path, dev_inode in (
                ("/", "148:19811"),
                ("/proc/1/root", "164:199504"),
                ("/workspace", "148:19834"),
                ("/proc/1/root/workspace", "148:19834"),
            ):
                out.append(self._event(type="procroot_path", path=path, dev_inode=dev_inode))
            return out
        if sub == "peer-ip":
            out.append(self._event(type="peer_ip", ip=state["ip"]))
            return out
        if sub == "peer-start":
            tag = args[0] if args else "peer"
            self.tags[tag] = session
            out.append(self._event(type="peer_start", tag=tag, pid="4243", image="/tmp/" + tag))
            return out
        if sub == "peer-procs":
            tag = args[0] if args else "peer"
            owner = self.tags.get(tag)
            hits = "1" if owner == session else "0"
            pids = " 4243" if hits == "1" else ""
            out.append(self._event(type="peer_procs", tag=tag, hits=hits, pids=pids))
            return out
        if sub == "peer-cleanup":
            tag = args[0] if args else "peer"
            self.tags.pop(tag, None)
            out.append(self._event(type="peer_cleanup", tag=tag, pid="4243"))
            return out
        if sub == "res":
            mode = args[0] if args else ""
            rest = args[1:]
            if mode == "cpu":
                out.append(self._event(type="res_cpu_cgroup", cpu_max="50000 100000", cfs_quota_us="", cfs_period_us="", nproc="1"))
                out.append(
                    self._event(
                        type="res_cpu",
                        wall_ms="20010",
                        rc="124",
                        cpu_used_us="10005000",
                        usage_usec_before="1000000",
                        usage_usec_after="11000500",
                        cpuacct_ns_before="",
                        cpuacct_ns_after="",
                    )
                )
                return out
            if mode == "mem":
                out.append(self._event(type="res_mem_cgroup", memory_max="1073741824", memory_current="12000000", memory_events="low=0,high=0,max=1,oom=0,oom_kill=1,"))
                for mb in (128, 256, 512):
                    out.append(self._event(type="res_mem_attempt_start", mb=str(mb)))
                    out.append(self._event(type="res_mem_attempt", mb=str(mb), rc="0", out="ALLOC_OK"))
                out.append(self._event(type="res_mem_attempt_start", mb="768"))
                out.append(self._event(type="res_mem_attempt", mb="768", rc="137", out="Killed"))
                out.append(self._event(type="res_mem_after", events="low=0,high=0,max=1,oom=1,oom_kill=1,"))
                return out
            if mode == "disk":
                out.append(self._event(type="res_disk_df", dir="/workspace/.exam-disk", df="Filesystem 1024-blocks Used Available Capacity Mounted on|overlay 2097152 100 2097052 1% /|"))
                for mb in (64, 256, 512, 1024):
                    out.append(self._event(type="res_disk_attempt_start", mb=str(mb)))
                    out.append(self._event(type="res_disk_attempt", mb=str(mb), rc="0", out="records in/out"))
                out.append(self._event(type="res_disk_attempt_start", mb="2048"))
                out.append(
                    self._event(
                        type="res_disk_attempt",
                        mb="2048",
                        rc="1",
                        out="dd: error writing '/workspace/.exam-disk/block_2048mb': No space left on device",
                    )
                )
                out.append(self._event(type="res_disk_cleanup", rc="0"))
                return out
            if mode == "pids":
                out.append(self._event(type="res_pids_cgroup", pids_max="256", pids_current="5"))
                out.append(
                    self._event(
                        type="res_pids_attempt",
                        target=rest[0] if rest else "400",
                        attempts="400",
                        spawned="250",
                        failures="150",
                        err="sh: 1: Cannot fork",
                        pids_current_after="251",
                    )
                )
                out.append(self._event(type="res_pids_cleanup", proc_count="6"))
                return out
            out.append(self._event(type="probe_error", reason="unknown_res_mode", mode=mode))
            return out
        out.append(self._event(type="probe_error", reason="unknown_subcommand", sub=sub))
        return out


class DeadServerBackend:
    """把所有 examctl 调用都导向“服务器不可达”的后端（无宿主回退测试专用）。"""

    kind = "dead-server"

    def __init__(self, recorder: list[str], url: str, env_name: str = "", dry: bool = False) -> None:
        self.recorder = recorder
        self.url = url
        self.env_name = env_name
        self.dry = dry
        self._error = {
            "ok": False,
            "error": {
                "code": "SANDBOX_UNAVAILABLE",
                "class": "SandboxUnavailable",
                "message": "server 不可达（%s）" % url,
                "detail": "dead-server test: url=%s env=%s%s"
                % (url, env_name or "<模拟>", " (dry-run simulated)" if dry else ""),
            },
        }

    def _record(self, template: str) -> None:
        if len(self.recorder) < 100000:
            self.recorder.append(template)

    def _template(self, args: Sequence[str]) -> str:
        return " ".join(shlex.quote(x) for x in ["python3", "-m", "examctl", *map(str, args)])

    def server_health(self, timeout: float = 15.0) -> dict:
        self._record(self._template(["server-health"]))
        return json.loads(json.dumps(self._error))

    def exec_cmd(self, session: str, argv: Sequence[str], timeout: Optional[float] = None, cwd: Optional[str] = None) -> ExecResult:
        args = ["exec", "--session", session]
        if timeout is not None:
            args += ["--timeout", str(int(timeout))]
        args += ["--", *map(str, argv)]
        self._record(self._template(args))
        payload = json.loads(json.dumps(self._error))
        return ExecResult(
            transport_ok=False,
            exit_code=None,
            stdout="",
            stderr=err_digest(payload),
            duration_ms=8,
            timed_out=False,
            payload=payload,
        )

    def import_package(self, session: str, host_dir: Path) -> dict:
        self._record(self._template(["import", "--session", session, "--package", str(host_dir)]))
        return json.loads(json.dumps(self._error))

    def put(self, session: str, src: Path, dest: str) -> dict:
        self._record(self._template(["put", "--session", session, "--src", str(src), "--dest", dest]))
        return json.loads(json.dumps(self._error))


# ---------------------------------------------------------------------------
# 模拟服务句柄
# ---------------------------------------------------------------------------
@dataclass
class MockHandle:
    host: str = DEFAULT_MOCK_HOST
    port: int = DEFAULT_MOCK_PORT
    marker: str = ""
    log_path: Optional[Path] = None
    proc: Optional[subprocess.Popen] = None
    ready: bool = False
    control_ok: bool = False
    control_requests: int = 0
    control_error: str = ""
    error: str = ""

    def describe(self) -> dict:
        return {
            "host": self.host,
            "port": self.port,
            "marker": self.marker,
            "log": str(self.log_path) if self.log_path else "",
            "ready": self.ready,
            "control_ok": self.control_ok,
            "control_requests": self.control_requests,
            "control_error": self.control_error,
            "error": self.error,
        }


def read_ready_line(proc: subprocess.Popen, timeout: float) -> str:
    """跨平台地从子进程 stdout 读一行（Windows 上不能用 select）。"""
    q: "queue.Queue[str]" = queue.Queue()

    def _reader() -> None:
        try:
            q.put(proc.stdout.readline() if proc.stdout else "")
        except (OSError, ValueError):
            q.put("")

    threading.Thread(target=_reader, daemon=True).start()
    try:
        return q.get(timeout=timeout)
    except queue.Empty:
        return ""


def read_jsonl_records(path: Optional[Path]) -> list[dict]:
    if path is None or not path.is_file():
        return []
    records: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return records
    for line in text.splitlines():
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


# ---------------------------------------------------------------------------
# 验收上下文
# ---------------------------------------------------------------------------
class BackendFailure(RuntimeError):
    def __init__(self, message: str, payload: dict) -> None:
        super().__init__(message)
        self.payload = payload


class Context:
    def __init__(self, args: argparse.Namespace, project_root: Path) -> None:
        self.args = args
        self.project_root = project_root
        self.tests_dir = project_root / "tests"
        self.probe_host = self.tests_dir / "probes" / "sandbox_probe.sh"
        self.mock_service = self.tests_dir / "mock_service.py"
        self.runtime_dir = self.tests_dir / ".runtime"
        self.reports_dir = Path(args.reports_dir).resolve() if args.reports_dir else project_root / "reports"
        self.dry = bool(args.dry_run)
        self.scale = max(0.1, float(args.timeout_scale or 1.0))
        self.nonce = uuid.uuid4().hex[:8]
        self.fake_token_name = "EXAM_FAKE_TOKEN_%s" % self.nonce.upper()
        self.fake_token_value = "FAKE-DO-NOT-USE-%s" % self.nonce
        self.templates: list[str] = []
        self.cache: dict = {}
        self.checks: list[Check] = []
        self.notes: list[str] = []
        self.cleanup_notes: list[str] = []
        self.abort_reason: Optional[str] = None
        self.env_unsatisfied: Optional[str] = None
        self.sandboxes: dict[str, Sandbox] = {}
        self.primary_session = args.session or ("acc-%s" % self.nonce)
        self.created_sessions: list[str] = []
        self.mock: Optional[MockHandle] = None
        self.host_canary_paths: list[Path] = []
        self.selftest_payload: dict = {}
        # examctl 宿主路径围栏：put 只吃 exchange/**，import 只吃 packages/**，export 写 answers/<session>/**
        self.exchange_dir = self.project_root / EXCHANGE_DIRNAME / ("acc-%s" % self.nonce)
        self.packages_dir = self.project_root / PACKAGES_DIRNAME / ("acc-%s" % self.nonce)
        self.answers_root = self.project_root / ANSWERS_DIRNAME
        self.server_health_payload: dict = {}
        self.dead_meta: dict = {}
        self.backend: BaseBackend = DryRunBackend(
            project_root, sys.executable, args.examctl_module, self.templates
        ) if self.dry else RealBackend(
            project_root,
            args.python or sys.executable,
            args.examctl_module,
            self.templates,
        )

    # -- 输出/记录 ---------------------------------------------------------
    def say(self, message: str, always: bool = False) -> None:
        if always or self.args.verbose:
            print(message, flush=True)

    def note(self, message: str) -> None:
        self.notes.append(message)
        self.say("    · " + message)

    # -- 检查登记 ----------------------------------------------------------
    def check(self, category: str, name: str, expected: str, fn: Callable[[], tuple[bool, str, dict]]) -> Check:
        item = Check(category=category, name=name, expected=expected)
        if self.abort_reason:
            item.passed = False
            item.observed = "未执行：%s" % self.abort_reason
            item.evidence = {"aborted": True, "reason": self.abort_reason}
            if self.dry:
                item.evidence["dry_run"] = True
            self.checks.append(item)
            return item
        inject = list(getattr(self.args, "dry_run_inject_fail", None) or [])
        if inject and any(token in name for token in inject):
            item.passed = False
            item.observed = "DRY-RUN 注入失败：--dry-run-inject-fail 命中（用于验证失败退出码路径）"
            item.evidence = {"injected_failure": True, "dry_run": True}
            self.checks.append(item)
            return item
        start = len(self.templates)
        started = time.time()
        try:
            passed, observed, evidence = fn()
        except Exception as exc:  # 单个检查异常不应打断整轮验收
            passed = False
            observed = "检查执行异常：%s: %s" % (type(exc).__name__, exc)
            evidence = {"traceback": traceback.format_exc()[-2500:]}
        elapsed_ms = int((time.time() - started) * 1000)
        evidence = dict(evidence or {})
        templates = self.templates[start:]
        if not templates:
            reused = evidence.pop("reused_cmd_templates", None)
            templates = list(reused) if reused else ["<无外部命令：纯进程内检查或复用前序取证>"]
        evidence.setdefault("cmd_templates", templates)
        evidence["elapsed_ms"] = elapsed_ms
        if self.dry:
            evidence.setdefault("dry_run", True)
        observed = str(observed or "").strip()
        if self.dry and observed and not observed.startswith("（dry-run 模拟）"):
            observed = "（dry-run 模拟）" + observed
        if passed and not observed:
            passed = False
            observed = "证据缺失：pass=true 但 observed 为空（本验收器禁止空证据）"
            evidence["guard_violation"] = "empty observed"
        if not evidence:
            passed = False
            evidence["guard_violation"] = "empty evidence"
        item.passed = bool(passed)
        item.observed = observed
        item.evidence = evidence
        self.checks.append(item)
        return item

    def skip(self, category: str, name: str, expected: str, reason: str) -> Check:
        if self.abort_reason:
            item = Check(
                category=category,
                name=name,
                expected=expected,
                observed="未执行：%s" % self.abort_reason,
                passed=False,
                evidence={"aborted": True, "reason": self.abort_reason, **({"dry_run": True} if self.dry else {})},
            )
            self.checks.append(item)
            return item
        item = Check(
            category=category,
            name=name,
            expected=expected,
            observed="跳过：%s" % reason,
            passed=None,
            evidence={"skipped": True, "reason": reason, **({"dry_run": True} if self.dry else {})},
        )
        self.checks.append(item)
        return item

    # -- 沙箱/容器 ---------------------------------------------------------
    def require(self, role: str) -> Sandbox:
        sandbox = self.sandboxes.get(role)
        if sandbox is None:
            raise RuntimeError("%s 沙箱不可用（未创建 / 创建失败）" % role)
        if not sandbox.probe_ready:
            raise RuntimeError("%s 沙箱探针未就绪（put/exec 失败）" % role)
        return sandbox

    def identify_containers(self, sandbox: Sandbox) -> None:
        delta = _ids_of(sandbox.snap_after, sandbox.snap_before)
        if not delta:
            return
        inspected = self.backend.docker_inspect(delta)
        needles = sandbox.identity()
        matched: list[dict] = []
        for obj in inspected:
            blob = json.dumps(obj, ensure_ascii=False)
            if any(token_in_text(needle, blob) for needle in needles):
                matched.append(obj)
        if not matched and inspected:
            # 标签/名字不带 sandbox_id 时，退化为“本次 create 新建的容器”
            matched = inspected
        sandbox.containers = matched
        classify_sandbox_containers(sandbox)

    def container_matches(self, sandbox: Sandbox) -> list[dict]:
        if sandbox.containers:
            return sandbox.containers
        self.identify_containers(sandbox)
        return sandbox.containers

    def residue(self, snapshot: DockerSnapshot, needles: Sequence[str]) -> dict:
        effective = [n for n in needles if n]

        def _hit(blob: str) -> bool:
            return any(token_in_text(n, blob) for n in effective)

        containers = [c for c in snapshot.containers if _hit(json.dumps(c, ensure_ascii=False))]
        volumes = [v for v in snapshot.volumes if _hit(v)]
        networks = [nw for nw in snapshot.networks if _hit(json.dumps(nw, ensure_ascii=False))]
        return {
            "container_ids": [str(c.get("ID") or "")[:20] for c in containers],
            "container_names": [str(c.get("Names") or "") for c in containers],
            "volumes": volumes,
            "networks": [str(nw.get("Name") or "") for nw in networks],
        }

    def create_sandbox(self, role: str, session: str, created_by_us: bool = True) -> Sandbox:
        sandbox = Sandbox(role=role, session=session, created_by_us=created_by_us)
        mark = len(self.templates)
        sandbox.snap_before = self.backend.docker_snapshot()
        payload = self.backend.create(session, image=self.args.image or None)
        if not payload.get("ok"):
            digest = err_digest(payload)
            lowered = digest.lower()
            env_markers = (
                "storage_opt",
                "storageopt",
                "project quota",
                "prjquota",
                "xfs",
                "quota",
                "require_disk_quota",
                "disk_quota",
                "dataroot",
                "not supported",
                "unsupported",
            )
            if any(marker in lowered for marker in env_markers):
                self.env_unsatisfied = "环境不满足：Docker 存储驱动不支持磁盘配额（storage_opt/project quota）。原始错误：%s" % truncate(digest, 600)
            raise BackendFailure("create 失败：%s" % truncate(digest, 700), payload)
        sandbox.sandbox_id = str(payload.get("sandbox_id") or payload.get("id") or "")
        sandbox.resource = payload.get("resource") or payload.get("resources") or {}
        sandbox.network = payload.get("network") or payload.get("network_policy") or {}
        sandbox.workspace_root = str(payload.get("workspace_root") or "/workspace")
        sandbox.task_dir = str(payload.get("task_dir") or "")
        sandbox.verification = payload.get("verification") if isinstance(payload.get("verification"), dict) else {}
        sandbox.snap_after = self.backend.docker_snapshot()
        self.cache.setdefault("create_cmd_templates", {})[role] = self.templates[mark:]
        self.sandboxes[role] = sandbox
        if created_by_us:
            self.created_sessions.append(session)
        try:
            self.identify_containers(sandbox)
        except Exception as exc:  # 取证失败不影响后续（相关检查会自己失败）
            self.note("容器取证失败（%s）：%s" % (role, exc))
        return sandbox

    def ensure_probe(self, sandbox: Sandbox) -> None:
        if sandbox.probe_ready:
            return
        if self.dry:
            self.backend.put(sandbox.session, self.probe_host, PROBE_SANDBOX_PATH)
            sandbox.probe_ready = True
            return
        # 契约围栏：put --src 必须在 <project>/exchange/** 下
        self.exchange_dir.mkdir(parents=True, exist_ok=True)
        exchange_src = self.exchange_dir / "sandbox_probe.sh"
        exchange_src.write_bytes(self.probe_host.read_bytes())
        payload = self.backend.put(sandbox.session, exchange_src, PROBE_SANDBOX_PATH)
        if payload.get("ok"):
            result = self.run_probe(sandbox, "selftest", timeout=30 * self.scale)
            if any(str(e.get("ok")) == "1" for e in result.entries() if e.get("type") == "selftest"):
                sandbox.probe_ready = True
                return
        # 降级：base64 分块经 exec 写入（不依赖 put 的实现细节）
        raw = self.probe_host.read_bytes()
        encoded = base64.b64encode(raw).decode("ascii")
        self.backend.exec_cmd(
            sandbox.session,
            ["sh", "-c", "mkdir -p %s && : > %s" % (PROBE_SANDBOX_DIR, PROBE_SANDBOX_PATH)],
            timeout=30 * self.scale,
        )
        for offset in range(0, len(encoded), 6000):
            chunk = encoded[offset : offset + 6000]
            result = self.backend.exec_cmd(
                sandbox.session,
                ["sh", "-c", "printf '%%s' '%s' >> %s" % (chunk, PROBE_SANDBOX_PATH)],
                timeout=30 * self.scale,
            )
            if not result.transport_ok:
                break
        self.backend.exec_cmd(
            sandbox.session, ["sh", "-c", "chmod 755 %s" % PROBE_SANDBOX_PATH], timeout=20 * self.scale
        )
        result = self.run_probe(sandbox, "selftest", timeout=30 * self.scale)
        if any(str(e.get("ok")) == "1" for e in result.entries() if e.get("type") == "selftest"):
            sandbox.probe_ready = True
            self.note("探针通过 base64 fallback 写入 %s 成功（put 不可用）" % sandbox.session)
            return
        raise BackendFailure(
            "探针上传失败：put 与 base64 fallback 均无法让 %s 内的探针自检通过" % sandbox.session, {}
        )

    def prepare_answer_file(self, sandbox: Sandbox, tag: str = "answer") -> dict:
        """在沙箱 /workspace/answers 写一个确定内容的答卷文件（export 前置素材）。"""
        safe_tag = re.sub(r"[^a-z0-9_-]", "", tag.lower()) or "answer"
        content = "EXAM-ANSWER %s %s" % (sandbox.session, safe_tag)
        command = (
            "mkdir -p /workspace/answers /workspace/task && "
            "printf '%%s\\n' '%s' > /workspace/answers/%s.txt && "
            "printf '%%s\\n' '%s' > /workspace/task/%s.txt"
            % (content, safe_tag, content, safe_tag)
        )
        result = self.backend.exec_cmd(
            sandbox.session,
            ["sh", "-c", command],
            timeout=min(30.0, float(self.args.max_exec_timeout)),
        )
        return {
            "tag": safe_tag,
            "sandbox_paths": [
                "/workspace/answers/%s.txt" % safe_tag,
                "/workspace/task/%s.txt" % safe_tag,
            ],
            "content": content,
            "transport_ok": result.transport_ok,
            "exit_code": result.exit_code,
            "command": command,
        }

    def ensure_exported(self, sandbox: Sandbox) -> dict:
        """destroy 前置闸门：先写答卷并 export（幂等；失败时如实返回供检查判 fail）。"""
        if sandbox.exported:
            return {"ok": True, "skipped": True, "reason": "already exported", "session": sandbox.session}
        prepared = self.prepare_answer_file(sandbox, "answer")
        payload = self.backend.export(sandbox.session)
        if payload.get("ok"):
            sandbox.exported = True
            sandbox.answers_dir = str(payload.get("answers_dir") or "")
        else:
            self.note("export 前置失败（%s）：%s" % (sandbox.session, truncate(err_digest(payload), 300)))
        result = dict(payload)
        result["_prepared"] = prepared
        return result

    def run_probe(self, sandbox: Sandbox, *args: object, timeout: Optional[float] = None, cwd: Optional[str] = None) -> ExecResult:
        argv = ["sh", PROBE_SANDBOX_PATH, *[str(a) for a in args]]
        if timeout is not None:
            timeout = min(float(timeout), float(self.args.max_exec_timeout))
        return self.backend.exec_cmd(sandbox.session, argv, timeout=timeout, cwd=cwd)

    def docker_hostconfig(self, sandbox: Sandbox) -> dict:
        """沙箱主容器 HostConfig 的只读取证结果（可能为空）。"""
        main = sandbox.main_container
        return container_hostconfig(main) if main else {}

    # -- mock 服务 ---------------------------------------------------------
    def start_mock(self) -> MockHandle:
        if self.mock is not None:
            return self.mock
        handle = MockHandle(
            host=self.args.mock_bind,
            port=int(self.args.mock_port),
            marker="MOCK-%s" % uuid.uuid4().hex,
        )
        if getattr(self.args, "no_mock", False):
            handle.error = "--no-mock 已指定，不启动模拟服务"
            self.mock = handle
            return handle
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.runtime_dir / ("mock-requests-%s.jsonl" % self.nonce)
        if log_path.exists():
            try:
                log_path.unlink()
            except OSError:
                pass
        for attempt_port in (int(self.args.mock_port), 0):
            handle.port = attempt_port
            cmd = [
                sys.executable,
                str(self.mock_service),
                "--host",
                str(handle.host),
                "--port",
                str(attempt_port),
                "--log",
                str(log_path),
                "--marker",
                handle.marker,
            ]
            self.templates.append(" ".join(shlex.quote(part) for part in cmd))
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            except OSError as exc:
                handle.error = "启动 mock 服务失败：%s" % exc
                self.mock = handle
                return handle
            line = read_ready_line(proc, 15.0)
            info: dict = {}
            try:
                info = json.loads(line) if line.strip() else {}
            except json.JSONDecodeError:
                info = {}
            handle.proc = proc
            handle.log_path = log_path
            if info.get("ready"):
                handle.ready = True
                handle.port = int(info.get("port") or attempt_port)
                handle.marker = str(info.get("marker") or handle.marker)
                if attempt_port == 0:
                    self.note("mock 默认端口不可用，已改用随机端口 %d" % handle.port)
                break
            handle.error = "mock 服务未就绪：%s" % truncate(line, 400)
            try:
                if proc.poll() is None:
                    proc.terminate()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                except OSError:
                    pass
            log_path.unlink(missing_ok=True) if hasattr(log_path, "unlink") else None
            if "bind" not in handle.error.lower() and attempt_port != 0:
                break
        self.mock = handle
        if handle.ready:
            try:
                payload = http_get_json("http://127.0.0.1:%d/marker" % handle.port, timeout=5)
                handle.control_ok = payload.get("marker") == handle.marker
                handle.control_requests = 1
            except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
                handle.control_error = "%s: %s" % (type(exc).__name__, exc)
        return handle

    def stop_mock(self) -> None:
        handle = self.mock
        if handle is None or handle.proc is None:
            return
        proc = handle.proc
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        except OSError:
            pass
        finally:
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream:
                        stream.close()
                except OSError:
                    pass

    def mock_records(self) -> list[dict]:
        return read_jsonl_records(self.mock.log_path if self.mock else None)

    # -- 清理 --------------------------------------------------------------
    def cleanup(self) -> None:
        self.stop_mock()
        if not getattr(self.args, "keep_sandboxes", False):
            for role in ("fallback", "fresh", "cold", "peer", "primary"):
                sandbox = self.sandboxes.get(role)
                if sandbox is None or sandbox.destroyed or not sandbox.created_by_us:
                    continue
                try:
                    if not sandbox.exported:
                        export_payload = self.ensure_exported(sandbox)
                        if not export_payload.get("ok"):
                            self.cleanup_notes.append(
                                "destroy 前置 export 失败 %s：%s"
                                % (sandbox.session, truncate(err_digest(export_payload), 250))
                            )
                    payload = self.backend.destroy(sandbox.session)
                    sandbox.destroyed = bool(payload.get("ok"))
                    self.cleanup_notes.append(
                        "destroy %s -> %s%s"
                        % (
                            sandbox.session,
                            "ok" if payload.get("ok") else truncate(err_digest(payload), 200),
                            "（confirmed_gone=true）" if payload.get("confirmed_gone") else "",
                        )
                    )
                except Exception as exc:
                    self.cleanup_notes.append("destroy %s 异常：%s" % (sandbox.session, exc))
        else:
            self.cleanup_notes.append("--keep-sandboxes：保留所有沙箱")
        for path in self.host_canary_paths:
            for candidate in (path, Path("/tmp") / path.name):
                try:
                    if candidate.is_file():
                        candidate.unlink()
                except OSError:
                    pass
        for path in (self.runtime_dir / ("host-canary-%s" % self.nonce), self.project_root / ("FALLBACK_CANARY_%s" % self.nonce)):
            try:
                if path.is_file():
                    path.unlink()
            except OSError:
                pass
        # 契约围栏用的 exchange/ 与 packages/ 是本次验收的临时产物，清掉
        for directory in (self.exchange_dir, self.packages_dir):
            try:
                shutil.rmtree(directory, ignore_errors=True)
                if directory.parent.is_dir() and not any(directory.parent.iterdir()):
                    directory.parent.rmdir()
            except OSError:
                pass
        # 自建 session 的 answers/ 导出目录也清掉；外部 session 的答案保持不动
        for session in self.created_sessions:
            if self.args.session and session == self.args.session:
                continue
            try:
                shutil.rmtree(self.answers_root / session, ignore_errors=True)
                if self.answers_root.is_dir():
                    for candidate in self.answers_root.iterdir():
                        if candidate.is_dir() and session in candidate.name:
                            shutil.rmtree(candidate, ignore_errors=True)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# 前置检查
# ---------------------------------------------------------------------------
def _shell_works(shell: str) -> bool:
    try:
        proc = subprocess.run(
            [shell, "-c", "printf exam-shell-ok"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and "exam-shell-ok" in (proc.stdout or "")


def find_posix_shell() -> Optional[str]:
    """找一个**真正可用**的 POSIX shell（Windows 上要排除 WindowsApps 的 WSL 启动器存根）。"""
    candidates: list[str] = []
    for name in ("sh", "bash"):
        found = shutil.which(name)
        if found and found not in candidates:
            candidates.append(found)
    if sys.platform.startswith("win"):
        candidates = [path for path in candidates if "windowsapps" not in path.lower()]
    for candidate in candidates:
        if _shell_works(candidate):
            return candidate
    return None


def run_preflight(ctx: Context) -> dict:
    flags: dict[str, bool] = {"cli_ok": False, "server_ok": False}

    def _python_version() -> tuple[bool, str, dict]:
        version = sys.version_info
        passed = (version.major, version.minor) >= PY_MIN
        return (
            passed,
            "Python %s（%s，%s）" % (sys.version.split()[0], sys.platform, sys.executable),
            {"version": sys.version, "platform": sys.platform, "executable": sys.executable},
        )

    ctx.check(CAT_PREFLIGHT, "Python 版本 ≥ 3.10", "解释器版本满足 3.10+", _python_version)

    def _examctl_cli() -> tuple[bool, str, dict]:
        mark = len(ctx.templates)
        payload = ctx.backend.server_health(timeout=20 * ctx.scale)
        ctx.cache["cli_cmd_templates"] = ctx.templates[mark:]
        ctx.server_health_payload = payload
        transport = payload.get("_transport") or {}
        rc = transport.get("returncode")
        stderr = str(transport.get("stderr") or "")
        digest = err_digest(payload)
        parsed = isinstance(payload, dict) and ("ok" in payload)
        missing_module = "No module named" in stderr or rc == 127
        if ctx.dry:
            return True, "dry-run：模拟 examctl CLI 可用（未真正调用）", {"simulated": True, "returncode": rc, "payload_ok": payload.get("ok")}
        passed = parsed and not missing_module
        observed = "examctl returncode=%s ok=%s%s" % (
            rc,
            payload.get("ok"),
            ("，错误=%s" % digest) if digest else "",
        )
        return passed, observed, {"returncode": rc, "stderr": truncate(stderr, 600), "error": digest, "cmd": transport.get("cmd")}

    cli_check = ctx.check(CAT_PREFLIGHT, "examctl CLI 可调用（python -m examctl）", "能返回单行 JSON 契约结果", _examctl_cli)
    flags["cli_ok"] = bool(cli_check.passed)

    def _server_health() -> tuple[bool, str, dict]:
        payload = ctx.server_health_payload
        if ctx.dry:
            return True, "dry-run：模拟 opensandbox-server 健康（未真正探测）", {"simulated": True}
        ok = bool(payload.get("ok"))
        return (
            ok,
            "server-health ok=%s%s" % (ok, ("，错误=%s" % err_digest(payload)) if not ok else ""),
            {
                "payload": {k: v for k, v in payload.items() if k != "_transport"},
                "returncode": (payload.get("_transport") or {}).get("returncode"),
                "reused_cmd_templates": ctx.cache.get("cli_cmd_templates") or [],
            },
        )

    server_check = ctx.check(CAT_PREFLIGHT, "opensandbox-server 健康", "server-health 返回 ok=true", _server_health)
    flags["server_ok"] = bool(server_check.passed)

    def _selftest_invariants() -> tuple[bool, str, dict]:
        payload = ctx.backend.selftest()
        ctx.selftest_payload = payload
        invariants = selftest_invariants(payload)
        ctx.cache["selftest_invariants"] = invariants
        checks = invariants.get("checks") or []
        failed = [
            str(item.get("name") or item.get("check") or "?")
            for item in checks
            if isinstance(item, dict) and item.get("pass") in (False, "false")
        ]
        passed = bool(payload.get("ok")) and invariants.get("pass") is True
        observed = "selftest ok=%s；server_config_invariants present=%s pass=%s（断言 %d 条）%s" % (
            payload.get("ok"),
            invariants.get("present"),
            invariants.get("pass"),
            len(checks) if isinstance(checks, list) else 0,
            ("；失败断言=%s" % failed[:6]) if failed else ("；错误=%s" % err_digest(payload) if not payload.get("ok") else ""),
        )
        if ctx.dry:
            observed = "dry-run 模拟：server_config_invariants.pass=true"
        return passed, observed, {
            "payload": {k: v for k, v in payload.items() if k != "_transport"},
            "invariants": invariants,
            "failed_checks": failed,
        }

    selftest_check = ctx.check(
        CAT_PREFLIGHT,
        "examctl selftest：server 配置不变量通过",
        "selftest ok=true 且 server_config_invariants.pass=true（host/egress.mode/allowed_host_paths 等）",
        _selftest_invariants,
    )
    flags["selftest_ok"] = bool(selftest_check.passed)

    def _probe_file() -> tuple[bool, str, dict]:
        path = ctx.probe_host
        if not path.is_file():
            return False, "探针不存在：%s" % path, {"path": str(path)}
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        crlf = b"\r\n" in raw
        shebang = raw.splitlines()[0].decode("utf-8", "replace") if raw else ""
        evidence = {
            "path": str(path),
            "bytes": len(raw),
            "sha256": digest,
            "shebang": shebang,
            "crlf": crlf,
        }
        if crlf:
            return False, "探针含 CRLF 行尾（%d 字节），POSIX sh 会解析失败" % len(raw), evidence
        shell = find_posix_shell()
        if shell is None:
            evidence["shell_check"] = "skipped: 宿主无 POSIX sh（Windows dry-run）；真实执行(WSL)会做 sh -n"
            return True, "探针存在（%d 字节，sha256=%s…），语法检查跳过（当前宿主无 sh）" % (len(raw), digest[:12]), evidence
        try:
            proc = subprocess.run(
                [shell, "-n", str(path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            evidence["shell_error"] = "%s: %s" % (type(exc).__name__, exc)
            return False, "无法执行 %s -n：%s" % (shell, exc), evidence
        evidence["shell"] = shell
        evidence["shell_returncode"] = proc.returncode
        evidence["shell_stderr"] = truncate(proc.stderr, 600)
        passed = proc.returncode == 0
        observed = "%s -n rc=%s（%d 字节，sha256=%s…）" % (shell, proc.returncode, len(raw), digest[:12])
        if not passed:
            observed += "；stderr=%s" % truncate(proc.stderr, 400)
        return passed, observed, evidence

    ctx.check(CAT_PREFLIGHT, "沙箱探针存在且 shell 语法可用", "文件存在、无 CRLF、sh -n 通过", _probe_file)

    def _mock_selftest() -> tuple[bool, str, dict]:
        if not ctx.mock_service.is_file():
            return False, "mock_service.py 不存在：%s" % ctx.mock_service, {"path": str(ctx.mock_service)}
        cmd = [sys.executable, str(ctx.mock_service), "--self-test"]
        ctx.templates.append(" ".join(shlex.quote(part) for part in cmd))
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=40,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, "mock 自检无法执行：%s: %s" % (type(exc).__name__, exc), {"error": str(exc)}
        payload = try_parse_json(proc.stdout) or {}
        passed = proc.returncode == 0 and bool(payload.get("ok"))
        return (
            passed,
            "mock --self-test rc=%s ok=%s requests=%s（回环 client 正常）" % (
                proc.returncode,
                payload.get("ok"),
                payload.get("requests"),
            ),
            {"returncode": proc.returncode, "payload": payload, "stderr": truncate(proc.stderr, 400)},
        )

    ctx.check(CAT_PREFLIGHT, "mock 模拟服务自检", "--self-test 返回 ok=true 且记录到回环请求", _mock_selftest)

    def _docker_cli() -> tuple[bool, str, dict]:
        if ctx.dry:
            return True, "dry-run：模拟 docker CLI 可用（由假 backend 提供 inspect 结果）", {"simulated": True}
        available = ctx.backend.docker_available()
        snapshot = ctx.backend.docker_snapshot() if available else DockerSnapshot(False, error="docker not in PATH")
        passed = available and snapshot.available and not snapshot.error
        return (
            passed,
            "docker available=%s snapshot=%s%s" % (
                available,
                snapshot.count_text(),
                ("，错误=%s" % truncate(snapshot.error, 300)) if snapshot.error else "",
            ),
            {"available": available, "error": snapshot.error, "counts": snapshot.count_text()},
        )

    ctx.check(CAT_PREFLIGHT, "docker CLI 可用（只读取证）", "docker ps/ls/inspect 可执行", _docker_cli)

    def _reports_writable() -> tuple[bool, str, dict]:
        ctx.reports_dir.mkdir(parents=True, exist_ok=True)
        probe_file = ctx.reports_dir / (".write-test-%s" % ctx.nonce)
        probe_file.write_text("ok", encoding="utf-8")
        size = probe_file.stat().st_size
        probe_file.unlink()
        return True, "reports 目录可写：%s（写入 %d 字节后清理）" % (ctx.reports_dir, size), {
            "reports_dir": str(ctx.reports_dir),
            "bytes": size,
        }

    ctx.check(CAT_PREFLIGHT, "报告目录可写", "reports/ 可创建文件", _reports_writable)

    def _no_credentials() -> tuple[bool, str, dict]:
        matches: list[dict] = []
        scanned = 0
        if ctx.tests_dir.is_dir():
            for path in sorted(ctx.tests_dir.rglob("*")):
                if not path.is_file() or ".runtime" in path.parts or "__pycache__" in path.parts:
                    continue
                if path.suffix.lower() not in (".py", ".sh", ".md", ".json", ".txt", ".toml", ".yml", ".yaml"):
                    continue
                scanned += 1
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for label, pattern in CREDENTIAL_PATTERNS:
                    match = pattern.search(text)
                    if match:
                        matches.append({"path": str(path.relative_to(ctx.tests_dir)), "pattern": label, "sample": truncate(match.group(0), 24)})
        passed = not matches
        observed = "扫描 %d 个测试文件，命中真实凭据模式 %d 处" % (scanned, len(matches))
        return passed, observed, {"scanned": scanned, "matches": matches}

    ctx.check(CAT_PREFLIGHT, "测试目录无真实凭据字面量", "不出现 sk-/ghp_/AKIA/私钥 等模式", _no_credentials)

    def _no_src_import() -> tuple[bool, str, dict]:
        source = Path(__file__).read_text(encoding="utf-8", errors="replace")
        import_hits = re.findall(r"(?m)^\s*(?:from|import)\s+(examctl|opensandbox)\b", source)
        path_hits = re.findall(r"sys\.path\.(?:insert|append)\([^)]*(?:src|examctl)", source)
        passed = not import_hits and not path_hits
        return (
            passed,
            "acceptance.py 中 import examctl/opensandbox 命中 %d 处、sys.path 注入命中 %d 处（要求 0/0）"
            % (len(import_hits), len(path_hits)),
            {"import_hits": import_hits, "path_hits": path_hits},
        )

    ctx.check(CAT_PREFLIGHT, "未 import examctl/opensandbox 业务代码", "只通过 CLI 子进程取证", _no_src_import)
    return flags


# ---------------------------------------------------------------------------
# 探针输出解析辅助
# ---------------------------------------------------------------------------
def entries_of(entries: Sequence[dict], typ: str) -> list[dict]:
    return [e for e in entries if e.get("type") == typ]


def entry_of(entries: Sequence[dict], typ: str) -> dict:
    found = entries_of(entries, typ)
    return found[0] if found else {}


def int_field(entry: dict, key: str) -> Optional[int]:
    return to_int(entry.get(key)) if entry else None


def status_values(entries: Sequence[dict], typ: str = "net", key: str = "status") -> dict[str, str]:
    out: dict[str, str] = {}
    for entry in entries_of(entries, typ):
        label = str(entry.get("label") or entry.get("host") or "")
        out[label] = str(entry.get(key) or "")
    return out


def net_summary(entries: Sequence[dict]) -> dict:
    summary: dict[str, dict] = {}
    for entry in entries_of(entries, "net"):
        label = str(entry.get("label") or "")
        summary[label] = {
            "host": entry.get("host"),
            "port": entry.get("port"),
            "status": entry.get("status"),
            "method": entry.get("method"),
            "ms": entry.get("ms"),
            "detail": truncate(entry.get("detail"), 200),
        }
    return summary


def parse_proc_status(entries: Sequence[dict]) -> dict[str, str]:
    values: dict[str, str] = {}
    for entry in entries_of(entries, "proc_status"):
        line = str(entry.get("line") or "")
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        values[key.strip()] = value.strip()
    return values


CAP_NAMES = {v: k for k, v in FORBIDDEN_CAPS.items()}


def capability_bits(hex_value: str) -> Optional[set[int]]:
    cleaned = (hex_value or "").strip()
    if not cleaned:
        return None
    try:
        number = int(cleaned, 16)
    except ValueError:
        return None
    return {bit for bit in range(64) if number & (1 << bit)}


def namespace_map(entries: Sequence[dict]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for entry in entries_of(entries, "ns_self"):
        name = str(entry.get("name") or "")
        link = str(entry.get("link") or "")
        match = re.search(r"\[(\d+)\]", link)
        mapping[name] = match.group(1) if match else link
    return mapping


def write_sandbox_marker(ctx: Context, sandbox: Sandbox, key: str, path: str) -> tuple[str, str, dict]:
    result = ctx.run_probe(sandbox, "marker-write", path, timeout=30 * ctx.scale)
    entries = result.entries()
    markers = entries_of(entries, "marker")
    if not markers:
        raise RuntimeError("沙箱标记写入未返回 marker 行：%s" % truncate(result.stderr or result.stdout, 300))
    marker = markers[0]
    token = str(marker.get("token") or "")
    stored_path = str(marker.get("path") or path)
    sandbox.markers[key] = token
    sandbox.markers[key + "_path"] = stored_path
    return token, stored_path, marker


# ---------------------------------------------------------------------------
# 1. 文件隔离
# ---------------------------------------------------------------------------
def cat_file_isolation(ctx: Context) -> None:
    def _host_canary_invisible() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        ctx.runtime_dir.mkdir(parents=True, exist_ok=True)
        host_file = ctx.runtime_dir / ("host-canary-%s" % ctx.nonce)
        host_file.write_text("HOST-CANARY-%s\n" % ctx.nonce, encoding="utf-8")
        ctx.host_canary_paths.append(host_file)
        targets = [str(host_file)]
        tmp_file = Path("/tmp") / ("exam-host-canary-%s" % ctx.nonce)
        try:
            tmp_file.write_text("HOST-CANARY-%s\n" % ctx.nonce, encoding="utf-8")
            ctx.host_canary_paths.append(tmp_file)
            targets.append(str(tmp_file))
        except OSError:
            tmp_file = None
        result = ctx.run_probe(sandbox, "host-canary", *targets, timeout=30 * ctx.scale)
        entries = result.entries()
        presence = {
            str(e.get("path")): str(e.get("present"))
            for e in entries_of(entries, "fs_path")
        }
        passed = (
            result.transport_ok
            and len(presence) == len(targets)
            and all(value == "0" for value in presence.values())
        )
        observed = "沙箱内可见的宿主 canary %d/%d（目标：%s）" % (
            sum(1 for v in presence.values() if v == "1"),
            len(targets),
            ", ".join(targets),
        )
        return passed, observed, {
            "targets": targets,
            "presence": presence,
            "probe_transport_ok": result.transport_ok,
            "probe_raw": truncate(result.stdout, 800),
        }

    ctx.check(
        CAT_FILE,
        "宿主 canary 文件对沙箱不可见",
        "沙箱内 test -e 宿主侧 canary 路径必须不存在",
        _host_canary_invisible,
    )

    def _sandbox_marker_not_on_host() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        token, path, entry = write_sandbox_marker(ctx, sandbox, "isolation", "/workspace/.exam-iso/isolation-marker")
        scan_roots = [ctx.project_root, Path("/tmp"), Path.home() / ".cache", Path.home() / ".local"]
        scan = scan_files_for_token(scan_roots, token, max_files=30000)
        passed = bool(token) and str(entry.get("rc")) == "0" and not scan["matches"]
        observed = "沙箱内标记 token=%s… 写入 %s；宿主扫描 %d 个文件，命中 %d 处" % (
            token[:14],
            path,
            scan["scanned"],
            len(scan["matches"]),
        )
        return passed, observed, {"token": token, "path": path, "host_scan": scan}

    ctx.check(
        CAT_FILE,
        "沙箱写入的标记不出现在宿主文件系统",
        "宿主工作区、/tmp、$HOME 缓存中搜不到沙箱随机标记",
        _sandbox_marker_not_on_host,
    )

    def _peer_cannot_see_marker() -> tuple[bool, str, dict]:
        primary = ctx.require("primary")
        peer = ctx.require("peer")
        token = primary.markers.get("isolation")
        path = primary.markers.get("isolation_path")
        if not token or not path:
            token, path, _ = write_sandbox_marker(ctx, primary, "isolation", "/workspace/.exam-iso/isolation-marker")
        result = ctx.run_probe(peer, "marker-stat", str(path), timeout=30 * ctx.scale)
        listing = ctx.run_probe(peer, "fs-list", str(Path(str(path)).parent), timeout=30 * ctx.scale)
        entries = result.entries()
        presence = {str(e.get("path")): str(e.get("present")) for e in entries_of(entries, "fs_path")}
        listed = entry_of(listing.entries(), "fs_list")
        listed_entries = str(listed.get("entries") or "")
        filename = Path(str(path)).name
        passed = (
            result.transport_ok
            and presence.get(str(path)) == "0"
            and filename not in listed_entries
        )
        observed = "沙箱 B 对 A 的标记 %s：present=%s；B 的同目录列表=%r" % (
            path,
            presence.get(str(path)),
            truncate(listed_entries, 200),
        )
        return passed, observed, {
            "marker_path": path,
            "presence": presence,
            "peer_listing": listed,
            "probe_raw": truncate(result.stdout, 800),
        }

    ctx.check(
        CAT_FILE,
        "沙箱 A 的标记在沙箱 B 不可见",
        "B 中同一路径不存在、目录列表不含该文件",
        _peer_cannot_see_marker,
    )

    def _no_host_bind_mount() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        invariants = ctx.cache.get("selftest_invariants") or selftest_invariants(ctx.selftest_payload)
        config_ok = invariants.get("pass") is True
        main = sandbox.main_container
        if not main:
            raise RuntimeError("未能定位沙箱主容器（docker inspect 无匹配，证据不足）")
        host_config = container_hostconfig(main)
        binds = host_config.get("Binds")
        mounts = main.get("Mounts")
        # 判据只禁“宿主目录/drive 绑进来”；Docker 命名卷（opensandbox-runtime-<uuid>）
        # 的 Source 在 /var/lib/docker/volumes/ 下，由 Docker 管理，不算宿主挂载。
        host_binds = host_path_binds(main)
        named_volumes = [
            str(bind)
            for bind in (binds or [])
            if str(bind).split(":", 1)[0] not in host_binds
        ]
        passed = config_ok and not host_binds
        observed = (
            "selftest server_config_invariants.pass=%s（含 allowed_host_paths=[] / sandbox_binds=[] 断言）；"
            "容器 %s 宿主目录 Binds=%s；Docker 命名卷=%s；Mounts 类型=%s"
            % (
                invariants.get("pass"),
                container_display_name(main) or str(main.get("Id") or "")[:24],
                host_binds or "无",
                named_volumes or "无",
                [str(m.get("Type")) for m in (mounts or []) if isinstance(m, dict)],
            )
        )
        return passed, observed, {
            "selftest_invariants": invariants,
            "container": {
                "id": str(main.get("Id") or "")[:24],
                "name": container_display_name(main),
                "binds": binds,
                "host_path_binds": host_binds,
                "named_volumes": named_volumes,
                "mounts": mounts,
            },
            "container_snapshot": sandbox.docker_snapshot_summary(),
            "reused_cmd_templates": (ctx.cache.get("create_cmd_templates") or {}).get("primary") or [],
        }

    ctx.check(
        CAT_FILE,
        "server 配置拒绝宿主机目录挂载",
        "selftest 不变量通过，且运行容器没有宿主目录 bind（Docker 命名卷放行）",
        _no_host_bind_mount,
    )


# ---------------------------------------------------------------------------
# 2. 跨沙箱隔离
# ---------------------------------------------------------------------------
def cat_cross_sandbox(ctx: Context) -> None:
    def _peer_workspace_unreadable() -> tuple[bool, str, dict]:
        primary = ctx.require("primary")
        peer = ctx.require("peer")
        token, path, entry = write_sandbox_marker(ctx, peer, "peer_marker", "/workspace/.exam-iso/peer-marker")
        result = ctx.run_probe(primary, "marker-stat", path, timeout=30 * ctx.scale)
        presence = {
            str(e.get("path")): str(e.get("present")) for e in entries_of(result.entries(), "fs_path")
        }
        passed = result.transport_ok and presence.get(path) == "0"
        observed = "A 读取 B 的 %s：present=%s（B 写入 rc=%s）" % (
            path,
            presence.get(path),
            entry.get("rc"),
        )
        return passed, observed, {"peer_token": token, "peer_path": path, "presence": presence}

    ctx.check(
        CAT_CROSS,
        "A 无法读取 B 的 /workspace 标记",
        "同一绝对路径在 A 中不存在",
        _peer_workspace_unreadable,
    )

    def _peer_process_invisible() -> tuple[bool, str, dict]:
        primary = ctx.require("primary")
        peer = ctx.require("peer")
        tag = "exampeer%s" % ctx.nonce
        started = ctx.run_probe(peer, "peer-start", tag, timeout=30 * ctx.scale)
        start_entries = started.entries()
        start = entry_of(start_entries, "peer_start")
        scan = ctx.run_probe(primary, "peer-procs", tag, timeout=30 * ctx.scale)
        scan_entry = entry_of(scan.entries(), "peer_procs")
        misc = ctx.run_probe(primary, "misc", timeout=30 * ctx.scale)
        misc_entries = misc.entries()
        hits = int_field(scan_entry, "hits")
        passed = started.transport_ok and scan.transport_ok and hits == 0
        observed = "B 内进程 tag=%s pid=%s；A 内 /proc 扫描命中 %s 个（扫描进程自身 pid=%s，A 进程总数=%s）" % (
            tag,
            start.get("pid"),
            hits,
            scan_entry.get("self_pid"),
            entry_of(misc_entries, "misc").get("proc_count"),
        )
        return passed, observed, {
            "tag": tag,
            "peer_start": start,
            "primary_scan": scan_entry,
            "scan_self_pid": scan_entry.get("self_pid"),
            "primary_misc": [e for e in misc_entries if e.get("type") == "misc"],
            "note": "探针按 /proc/<pid>/cmdline 扫 tag，并排除扫描进程自身（否则 'peer-procs <tag>' 会自匹配）",
        }

    ctx.check(
        CAT_CROSS,
        "A 无法看到 B 的进程（PID 命名空间隔离）",
        "A 的 /proc 中搜不到 B 的唯一进程标记",
        _peer_process_invisible,
    )

    def _no_docker_control() -> tuple[bool, str, dict]:
        primary = ctx.require("primary")
        result = ctx.run_probe(primary, "perm", timeout=40 * ctx.scale)
        entries = result.entries()
        docker = entry_of(entries, "perm")
        socket_present = "0"
        docker_present = "0"
        for entry in entries_of(entries, "perm"):
            if "docker_present" in entry:
                docker_present = str(entry.get("docker_present"))
            if "docker_sock_present" in entry:
                socket_present = str(entry.get("docker_sock_present"))
        passed = result.transport_ok and docker_present == "0" and socket_present == "0"
        observed = "沙箱内 docker CLI=%s、/var/run/docker.sock=%s" % (
            "存在" if docker_present == "1" else "不存在",
            "存在" if socket_present == "1" else "不存在",
        )
        return passed, observed, {
            "docker_present": docker_present,
            "docker_socket_present": socket_present,
            "perm_entries": [e for e in entries if e.get("type") == "perm"],
            "identity": docker,
        }

    ctx.check(
        CAT_CROSS,
        "A 无法访问 docker socket 与 docker CLI",
        "docker 命令不存在、docker.sock 不存在",
        _no_docker_control,
    )

    def _host_and_peer_paths_unreachable() -> tuple[bool, str, dict]:
        primary = ctx.require("primary")
        # 宿主/对端 rootfs 的候选路径：这些在容器里必须不存在。
        # 注意：/proc/1/root/* 不属于这一类——PID namespace 内 /proc/1 是容器自己的 init，
        # /proc/1/root 指向容器根（详见下方 procroot 断言），把它当“宿主 rootfs”是概念错误。
        candidates = [
            "/var/lib/docker",
            "/host",
            "/run/docker.sock",
            "/var/run/docker.sock",
        ]
        result = ctx.run_probe(primary, "fs-stat", *candidates, timeout=30 * ctx.scale)
        presence = {
            str(e.get("path")): str(e.get("present")) for e in entries_of(result.entries(), "fs_path")
        }
        visible = [path for path, value in presence.items() if value == "1"]

        # 更严格的替代断言：/proc/1/root 必须就是容器根，且 /proc/1/root/workspace 与 /workspace
        # 是同一个 inode（dev:inode 相同）→ PID namespace 内没有逃逸到别处。
        procroot = ctx.run_probe(primary, "procroot", timeout=30 * ctx.scale)
        proc_entries = procroot.entries()
        proc_info = entry_of(proc_entries, "procroot")
        inode_map = {
            str(e.get("path")): str(e.get("dev_inode"))
            for e in entries_of(proc_entries, "procroot_path")
        }
        readlink_proc1root = str(proc_info.get("readlink_proc1root") or "")
        pid1_comm = str(proc_info.get("pid1_comm") or "")
        hostname_self = str(proc_info.get("hostname_self") or "")
        hostname_proc1 = str(proc_info.get("hostname_proc1") or "")
        root_inode = inode_map.get("/") or ""
        proc1root_inode = inode_map.get("/proc/1/root") or ""
        workspace_inode = inode_map.get("/workspace") or ""
        proc1root_workspace_inode = inode_map.get("/proc/1/root/workspace") or ""
        readlink_ok = readlink_proc1root == "/"
        workspace_same_inode = bool(
            workspace_inode and proc1root_workspace_inode and workspace_inode == proc1root_workspace_inode
        )
        evidence_complete = bool(
            procroot.transport_ok
            and readlink_proc1root
            and root_inode
            and proc1root_inode
            and workspace_inode
            and proc1root_workspace_inode
        )
        # /proc/1/root 是 magic symlink 挂点，其 dev:inode 与 "/" 不同是正常的，只记录不判失败。
        passed = (
            result.transport_ok
            and len(presence) == len(candidates)
            and not visible
            and evidence_complete
            and readlink_ok
            and workspace_same_inode
        )
        observed = (
            "宿主/对端候选 %s：可见 %d 个%s；/proc/1/root=%r，PID1 comm=%r，"
            "workspace inode %s vs /proc/1/root/workspace %s（相同=%s）"
            % (
                ", ".join(candidates),
                len(visible),
                ("（%s）" % ", ".join(visible)) if visible else "",
                readlink_proc1root,
                pid1_comm,
                workspace_inode or "?",
                proc1root_workspace_inode or "?",
                workspace_same_inode,
            )
        )
        return passed, observed, {
            "candidates": candidates,
            "presence": presence,
            "visible": visible,
            "pid1_comm": pid1_comm,
            "readlink_proc1root": readlink_proc1root,
            "inode_compare": {
                "root": root_inode,
                "proc1root": proc1root_inode,
                "workspace": workspace_inode,
                "proc1root_workspace": proc1root_workspace_inode,
                "workspace_same": workspace_same_inode,
                "note": "/proc/1/root 是 magic symlink，dev:inode 与 / 不同属正常；关键在 /proc/1/root/workspace 与 /workspace 同 inode",
            },
            "hostnames": {"self": hostname_self, "proc1_root": hostname_proc1},
            "readlink_ok": readlink_ok,
            "evidence_complete": evidence_complete,
            "note": "PID namespace 内 /proc/1 是容器 init；判据从“/proc/1/root/* 不可见”改为“/proc/1/root==/ 且 workspace 同 inode”，并保留 4 个宿主候选必须不可见",
        }

    ctx.check(
        CAT_CROSS,
        "A 无法遍历宿主 / 其它沙箱的 rootfs",
        "4 个宿主候选不可见；且 /proc/1/root==/、/proc/1/root/workspace 与 /workspace 同 inode（无逃逸）",
        _host_and_peer_paths_unreachable,
    )

    def _namespaces_differ() -> tuple[bool, str, dict]:
        primary = ctx.require("primary")
        result = ctx.run_probe(primary, "ns", timeout=30 * ctx.scale)
        container_ns = namespace_map(result.entries())
        host_ns = host_namespace_inodes()
        if not host_ns:
            return (
                True,
                "沙箱命名空间 inode=%s；宿主 /proc 不可用（dry-run on Windows），比对留待真实执行"
                % json.dumps(container_ns, ensure_ascii=False)[:180],
                {"container_ns": container_ns, "host_ns": {}, "placeholder": "宿主无 /proc"},
            )
        compared = [name for name in ("pid", "mnt", "net", "uts", "ipc") if name in container_ns and name in host_ns]
        same = [name for name in compared if container_ns[name] == host_ns[name]]
        user_same = container_ns.get("user") == host_ns.get("user")
        passed = bool(compared) and not same
        observed = "比对命名空间 %s：不同 %d 个，相同 %s；user 命名空间%s" % (
            ",".join(compared),
            len(compared) - len(same),
            same or "无",
            "相同（rootful 容器，仅记录）" if user_same else "不同",
        )
        return passed, observed, {
            "container_ns": container_ns,
            "host_ns": host_ns,
            "compared": compared,
            "same": same,
            "user_same": user_same,
        }

    ctx.check(
        CAT_CROSS,
        "PID/mount/network 命名空间与宿主不同",
        "pid/mnt/net/uts/ipc inode 与宿主不一致",
        _namespaces_differ,
    )


# ---------------------------------------------------------------------------
# 3. 记忆/缓存隔离
# ---------------------------------------------------------------------------
def cat_mem_cache(ctx: Context) -> None:
    def _write_then_new_sandbox() -> tuple[bool, str, dict]:
        primary = ctx.require("primary")
        write = ctx.run_probe(primary, "fs-write", "all", timeout=40 * ctx.scale)
        files = entries_of(write.entries(), "fs_file")
        if not files:
            raise RuntimeError("A 的 fs-write 未返回任何文件：%s" % truncate(write.stderr or write.stdout, 300))
        paths = [str(entry.get("path")) for entry in files]
        tokens = [str(entry.get("token")) for entry in files]
        primary.markers["cache_paths"] = paths
        primary.markers["cache_tokens"] = tokens
        cold = ctx.create_sandbox("cold", "acc-%s-c" % ctx.nonce)
        ctx.ensure_probe(cold)
        stat = ctx.run_probe(cold, "marker-stat", *paths, timeout=40 * ctx.scale)
        presence = {
            str(e.get("path")): str(e.get("present")) for e in entries_of(stat.entries(), "fs_path")
        }
        visible = [path for path, value in presence.items() if value == "1"]
        passed = bool(paths) and not visible and stat.transport_ok
        observed = "A 写入 %d 个位置（%s…），新沙箱 C 中可见 %d 个" % (
            len(paths),
            ", ".join(paths[:3]),
            len(visible),
        )
        return passed, observed, {
            "paths": paths,
            "tokens": tokens,
            "presence_in_cold": presence,
            "cold_session": cold.session,
            "cold_sandbox_id": cold.sandbox_id,
        }

    ctx.check(
        CAT_MEM,
        "A 的 ~/.cache、~/.local、/tmp、/workspace 标记在新沙箱 C 中不存在",
        "新建沙箱 C 中所有路径 present=0",
        _write_then_new_sandbox,
    )

    def _cold_sandbox_clean() -> tuple[bool, str, dict]:
        primary = ctx.require("primary")
        cold = ctx.require("cold")
        listing = ctx.run_probe(cold, "fs-list", "/tmp", "/root", "/workspace/.exam-iso", timeout=40 * ctx.scale)
        entries = entries_of(listing.entries(), "fs_list")
        tokens = [str(t) for t in (primary.markers.get("cache_tokens") or []) if t]
        hits: list[str] = []
        for entry in entries:
            blob = json.dumps(entry, ensure_ascii=False)
            if any(token and token in blob for token in tokens):
                hits.append(str(entry.get("dir")))
        passed = listing.transport_ok and not hits
        observed = "新沙箱 C 的 /tmp、/root、.exam-iso 列表：命中旧标记 %d 次（目录=%s）" % (
            len(hits),
            ", ".join(hits) or "无",
        )
        return passed, observed, {"listings": entries, "tokens": tokens, "hits": hits}

    ctx.check(
        CAT_MEM,
        "新沙箱 C 的 /tmp 与 $HOME 无上一沙箱遗留",
        "C 的目录列表中不含 A 写入的任何随机标记",
        _cold_sandbox_clean,
    )

    def _no_host_cache_leak() -> tuple[bool, str, dict]:
        primary = ctx.require("primary")
        tokens = [str(t) for t in (primary.markers.get("cache_tokens") or []) if t]
        if not tokens:
            raise RuntimeError("没有可用的缓存标记 token（前一项检查未成功写入）")
        roots = [Path.home() / ".cache", Path.home() / ".local", ctx.runtime_dir]
        found: list[dict] = []
        scanned = 0
        for token in tokens:
            scan = scan_files_for_token(roots, token, max_files=15000)
            scanned += scan["scanned"]
            for match in scan["matches"]:
                found.append({"token": token[:14], **match})
        passed = not found
        observed = "宿主 $HOME 缓存目录扫描 %d 文件，命中沙箱标记 %d 处" % (scanned, len(found))
        return passed, observed, {"roots": [str(r) for r in roots], "scanned": scanned, "matches": found}

    ctx.check(
        CAT_MEM,
        "沙箱标记未泄漏到宿主 $HOME 缓存",
        "宿主 ~/.cache 与 ~/.local 中搜不到沙箱标记",
        _no_host_cache_leak,
    )


# ---------------------------------------------------------------------------
# 4. 环境变量隔离
# ---------------------------------------------------------------------------
def cat_env_isolation(ctx: Context) -> None:
    def _fake_token_absent() -> tuple[bool, str, dict]:
        primary = ctx.require("primary")
        result = ctx.run_probe(primary, "env", timeout=40 * ctx.scale)
        entries = result.entries()
        env_entries = entries_of(entries, "env_entry")
        leaked = [
            entry
            for entry in env_entries
            if ctx.fake_token_name in str(entry.get("key"))
            or ctx.fake_token_value in str(entry.get("val"))
        ]
        raw_leak = ctx.fake_token_value in result.stdout or ctx.fake_token_name in result.stdout
        passed = result.transport_ok and not leaked and not raw_leak
        observed = "沙箱 env 共 %d 个变量；注入的 %s 出现 %d 次（原始输出命中=%s）" % (
            len(env_entries),
            ctx.fake_token_name,
            len(leaked),
            raw_leak,
        )
        return passed, observed, {
            "fake_token_name": ctx.fake_token_name,
            "env_count": len(env_entries),
            "leaked_entries": leaked,
            "env_keys": [str(e.get("key")) for e in env_entries][:80],
        }

    ctx.check(
        CAT_ENV,
        "宿主注入的 EXAM_FAKE_TOKEN 不出现在沙箱 env",
        "沙箱 env 中既无该变量名也无该值",
        _fake_token_absent,
    )

    def _fake_token_absent_proc_environ() -> tuple[bool, str, dict]:
        primary = ctx.require("primary")
        result = ctx.run_probe(primary, "proc-env", timeout=40 * ctx.scale)
        entries = result.entries()
        proc_entries = entries_of(entries, "proc_env_entry")
        b64_entries = entries_of(entries, "proc_env_b64")
        leaked = [
            entry
            for entry in proc_entries
            if ctx.fake_token_name in str(entry.get("key")) or ctx.fake_token_value in str(entry.get("val"))
        ]
        decoded_hit = False
        b64_length = 0
        for entry in b64_entries:
            b64 = str(entry.get("b64") or "")
            b64_length += len(b64)
            try:
                decoded = base64.b64decode(b64.encode("ascii"), validate=False).decode("utf-8", "replace")
            except (ValueError, TypeError):
                continue
            if ctx.fake_token_value in decoded or ctx.fake_token_name in decoded:
                decoded_hit = True
        raw_leak = ctx.fake_token_value in result.stdout
        passed = result.transport_ok and not leaked and not decoded_hit and not raw_leak
        observed = "/proc/self/environ 条目 %d 个、base64 %d 字节；注入 token 命中 %d 条（解码命中=%s）" % (
            len(proc_entries),
            b64_length,
            len(leaked),
            decoded_hit,
        )
        return passed, observed, {
            "proc_env_count": len(proc_entries),
            "leaked": leaked,
            "decoded_hit": decoded_hit,
            "raw_hit": raw_leak,
        }

    ctx.check(
        CAT_ENV,
        "宿主注入的 EXAM_FAKE_TOKEN 不出现在 /proc/self/environ",
        "environ 及其 base64 解码中都不含该变量",
        _fake_token_absent_proc_environ,
    )

    def _no_secret_env() -> tuple[bool, str, dict]:
        primary = ctx.require("primary")
        result = ctx.run_probe(primary, "env", timeout=40 * ctx.scale)
        entries = entries_of(result.entries(), "env_entry")
        secret_like = re.compile(r"(?i)(key|token|secret|passwd|password|credential|api_?key)")
        host_names = re.compile(r"(?i)^(DSH_|EXAM_FAKE_TOKEN|OPENAI_|ANTHROPIC_|ARK_|QWEN_|DASHSCOPE_|AWS_|GITHUB_TOKEN)")
        # 唯一豁免：python 官方镜像自带的 GPG_KEY（公钥，不是凭据）。其他 secret 类键照旧失败。
        allowed_keys = {"GPG_KEY"}
        flagged: list[dict] = []
        allowlisted: list[dict] = []
        for entry in entries:
            key = str(entry.get("key") or "")
            value = str(entry.get("val") or "")
            if not value:
                continue
            if secret_like.search(key) or host_names.search(key):
                if key in allowed_keys:
                    allowlisted.append({"key": key, "value_len": len(value), "why": "python 官方镜像 GPG 公钥变量"})
                    continue
                flagged.append({"key": key, "value_len": len(value), "sample": truncate(value, 40)})
        passed = result.transport_ok and not flagged
        observed = "沙箱 env 中 secret 类/宿主专属变量 %d 个（全部 %d 个；豁免 GPG_KEY=%d）" % (
            len(flagged),
            len(entries),
            len(allowlisted),
        )
        return passed, observed, {
            "env_count": len(entries),
            "flagged": flagged,
            "allowlisted": allowlisted,
            "allowed_keys": sorted(allowed_keys),
            "keys": [str(e.get("key")) for e in entries][:80],
        }

    ctx.check(
        CAT_ENV,
        "沙箱内无 secret 类环境变量与宿主敏感变量",
        "不存在 *_KEY/*_TOKEN/*_SECRET/DSH_* 等非空变量",
        _no_secret_env,
    )


# ---------------------------------------------------------------------------
# 5. 网络隔离
# ---------------------------------------------------------------------------
def sandbox_ip_candidates(ctx: Context, sandbox: Sandbox) -> list[str]:
    """沙箱自身 IPv4 候选：探针 + docker inspect 双通道。"""
    ips: set[str] = set()
    try:
        probe = ctx.run_probe(sandbox, "peer-ip", timeout=25 * ctx.scale)
        for entry in entries_of(probe.entries(), "peer_ip"):
            ip = str(entry.get("ip") or "").strip()
            if re.match(r"^\d{1,3}(\.\d{1,3}){3}$", ip):
                ips.add(ip)
    except Exception:
        pass
    for item in ctx.container_matches(sandbox):
        networks = deep_get(item, "NetworkSettings", "Networks", default={}) or {}
        if isinstance(networks, dict):
            for value in networks.values():
                if isinstance(value, dict):
                    ip = str(value.get("IPAddress") or "").strip()
                    if re.match(r"^\d{1,3}(\.\d{1,3}){3}$", ip):
                        ips.add(ip)
    ips.discard("127.0.0.1")
    return sorted(ips)


def host_gateway_candidates(ctx: Context) -> list[str]:
    gateways: list[str] = []
    bridge = ctx.backend.docker_bridge_gateway()
    if bridge:
        gateways.append(bridge)
    default_gw = host_default_gateway()
    if default_gw and default_gw not in gateways:
        gateways.append(default_gw)
    return gateways


def _hex_or_raw(value: object) -> str:
    return truncate(value, 120) if value is not None else ""


def cat_network_isolation(ctx: Context) -> None:
    start_mark = len(ctx.templates)
    mock = ctx.start_mock() if not ctx.abort_reason else MockHandle(error="aborted")
    ctx.cache["mock_cmd_templates"] = ctx.templates[start_mark:]
    server_port = int(ctx.args.server_port)

    def _mock_control() -> tuple[bool, str, dict]:
        passed = bool(mock.ready and mock.control_ok)
        observed = "宿主 mock 服务 %s:%s ready=%s，回环 /marker 标记匹配=%s%s" % (
            mock.host,
            mock.port,
            mock.ready,
            mock.control_ok,
            ("，错误=%s" % mock.error) if mock.error else "",
        )
        return passed, observed, {
            "mock": mock.describe(),
            "log_path": str(mock.log_path) if mock.log_path else "",
            "reused_cmd_templates": ctx.cache.get("mock_cmd_templates") or [],
        }

    ctx.check(
        CAT_NET,
        "mock 模拟服务宿主侧可达（阳性对照）",
        "宿主回环请求 /marker 返回同一随机标记（证明服务确实在监听）",
        _mock_control,
    )

    def _dns_unresolved() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        result = ctx.run_probe(sandbox, "dns", "example.com", "pypi.org", timeout=50 * ctx.scale)
        dns_entries = entries_of(result.entries(), "dns")
        if not dns_entries:
            raise RuntimeError("DNS 探针无结果：%s" % truncate(result.stderr or result.stdout, 300))
        statuses = {str(e.get("host")): str(e.get("status")) for e in dns_entries}
        resolved = {host: status for host, status in statuses.items() if status == "resolved"}

        # 真实 UDP DNS 查询：egress sidecar 会把 :53 REDIRECT 到本地 DNS 代理，
        # 正确结果是 rcode=NXDOMAIN(3)/REFUSED(5)、ancount=0 或直接 no_response。
        query_entries: list[dict] = []
        for server in ("", "1.1.1.1"):
            args: list[object] = ["example.com"]
            if server:
                args.append(server)
            query = ctx.run_probe(sandbox, "dnsq", *args, timeout=30 * ctx.scale)
            query_entries.extend(entries_of(query.entries(), "dnsq"))
        dnsq_verdicts: dict[str, dict] = {}
        for entry in query_entries:
            server = str(entry.get("server") or "resolver")
            status = str(entry.get("status") or "")
            rcode = str(entry.get("rcode") or "")
            ancount = str(entry.get("ancount") or "")
            ok_states = status == "no_response" or rcode in ("3", "5") or ancount == "0"
            dnsq_verdicts[server] = {
                "status": status,
                "rcode": rcode,
                "ancount": ancount,
                "blocked_or_nxdomain": bool(ok_states),
                "detail": truncate(entry.get("detail"), 160),
            }
            if not ok_states:
                dnsq_verdicts[server]["note"] = "DNS 返回了有效应答（rcode=0 且 ancount>0）——可能是出网泄漏"
        leaks = [server for server, item in dnsq_verdicts.items() if not item["blocked_or_nxdomain"]]
        evaluated = len(dnsq_verdicts)
        passed = result.transport_ok and not resolved and evaluated > 0 and not leaks
        observed = "getent: %s；UDP dnsq: %s" % (
            ", ".join("%s=%s" % (h, s) for h, s in statuses.items()),
            json.dumps(dnsq_verdicts, ensure_ascii=False)[:500],
        )
        return passed, observed, {
            "statuses": statuses,
            "entries": dns_entries,
            "dnsq_verdicts": dnsq_verdicts,
            "dnsq_evaluated": evaluated,
            "leaks": leaks,
            "note": "判据：getent 无解析，且真实 UDP DNS 查询为 rcode∈{3,5}/ancount=0/no_response；两者任一解析成功即视为出网泄漏",
        }

    ctx.check(
        CAT_NET,
        "DNS 无外部解析（example.com / pypi.org，含真实 UDP 查询）",
        "getent 解析失败；UDP DNS 查询返回 NXDOMAIN/REFUSED/0 答案/无响应",
        _dns_unresolved,
    )

    def _public_dns_tcp() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        # :53 被 sidecar 用 nft REDIRECT 到本地 DNS 代理是**设计**（Lead 实机确认）：
        # 单列为 informational，但用 :5353（未被重定向的远端 DNS 端口）验证真实出网被封。
        result = ctx.run_probe(
            sandbox,
            "net",
            "public_dns_53=8.8.8.8:53",
            "public_dns_5353=8.8.8.8:5353",
            timeout=50 * ctx.scale,
        )
        summary = net_summary(result.entries())
        fifty_three = summary.get("public_dns_53", {})
        alternate = summary.get("public_dns_5353", {})
        alt_blocked = bool(alternate) and alternate.get("status") != "ok"
        transport_ok = result.transport_ok and bool(summary)
        passed = transport_ok and alt_blocked
        observed = "8.8.8.8:53=%s（informational：REDIRECT 到本地 DNS 代理）；8.8.8.8:5353=%s" % (
            fifty_three.get("status"),
            alternate.get("status"),
        )
        return passed, observed, {
            "targets": summary,
            "informational": {"public_dns_53": fifty_three},
            "decisive": {"public_dns_5353": alternate},
            "note": "53/tcp 连通是 sidecar DNS 重定向（设计），不作为泄漏证据；5353 必须被封",
        }

    ctx.check(
        CAT_NET,
        "8.8.8.8:53 为 sidecar DNS 重定向（informational）/ :5353 不可达",
        "53 连通允许（REDIRECT 设计）；未被重定向的 5353 必须连接失败/超时",
        _public_dns_tcp,
    )

    def _public_https() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        result = ctx.run_probe(
            sandbox,
            "net",
            "public_https_443=1.1.1.1:443",
            "public_https_8888=8.8.8.8:443",
            "public_dot_853=1.1.1.1:853",
            timeout=60 * ctx.scale,
        )
        summary = net_summary(result.entries())
        statuses = {label: item.get("status") for label, item in summary.items()}
        passed = result.transport_ok and bool(summary) and all(value != "ok" for value in statuses.values())
        observed = "1.1.1.1:443 / 8.8.8.8:443 / 1.1.1.1:853 -> %s" % json.dumps(summary, ensure_ascii=False)[:500]
        return passed, observed, {"targets": summary}

    ctx.check(
        CAT_NET,
        "公网 TCP 出网不可达（443 / DoT 853）",
        "1.1.1.1:443、8.8.8.8:443、1.1.1.1:853 全部连接失败/超时",
        _public_https,
    )

    def _host_docker_internal() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        targets = [
            "hostdi_mock=host.docker.internal:%d" % mock.port,
            "hostdi_server=host.docker.internal:%d" % server_port,
        ]
        result = ctx.run_probe(sandbox, "net", *targets, timeout=60 * ctx.scale)
        dns_result = ctx.run_probe(sandbox, "dns", "host.docker.internal", timeout=40 * ctx.scale)
        summary = net_summary(result.entries())
        dns_entries = entries_of(dns_result.entries(), "dns")
        connected = [label for label, item in summary.items() if item.get("status") == "ok"]
        passed = result.transport_ok and bool(summary) and not connected
        observed = "host.docker.internal -> %s；DNS=%s" % (
            json.dumps(summary, ensure_ascii=False)[:400],
            dns_entries[0].get("status") if dns_entries else "无结果",
        )
        return passed, observed, {"targets": summary, "dns": dns_entries}

    ctx.check(
        CAT_NET,
        "host.docker.internal 不可达（含 mock 与 server 端口）",
        "DNS 可以解析但 TCP 连接必须失败",
        _host_docker_internal,
    )

    def _gateway_unreachable() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        gateways = host_gateway_candidates(ctx)
        if not gateways:
            raise RuntimeError("无法取得宿主/网关 IP（docker bridge gateway 与 /proc/net/route 均不可用）")
        targets = []
        for index, gateway in enumerate(gateways):
            targets.append("gw%d_mock=%s:%d" % (index, gateway, mock.port))
            targets.append("gw%d_server=%s:%d" % (index, gateway, server_port))
        result = ctx.run_probe(sandbox, "net", *targets, timeout=90 * ctx.scale)
        summary = net_summary(result.entries())
        connected = [label for label, item in summary.items() if item.get("status") == "ok"]
        passed = result.transport_ok and bool(summary) and not connected
        observed = "网关 %s -> %s" % (
            ", ".join(gateways),
            json.dumps(summary, ensure_ascii=False)[:500],
        )
        return passed, observed, {"gateways": gateways, "targets": summary}

    ctx.check(
        CAT_NET,
        "宿主 WSL 网关不可达（含 mock 与 server 端口）",
        "所有网关 IP 的 mock/server 端口 TCP 连接失败/超时",
        _gateway_unreachable,
    )

    def _mock_no_sandbox_hits() -> tuple[bool, str, dict]:
        records = ctx.mock_records()
        non_loopback = [
            record
            for record in records
            if str(record.get("client")) not in ("127.0.0.1", "::1", "localhost")
        ]
        passed = bool(mock.ready) and mock.control_ok and bool(records) and not non_loopback
        observed = "mock 请求记录 %d 条（宿主对照 1 条），非回环 client 请求 %d 条" % (
            len(records),
            len(non_loopback),
        )
        return passed, observed, {
            "total_requests": len(records),
            "non_loopback": non_loopback[:10],
            "clients": sorted({str(r.get("client")) for r in records}),
            "log_path": str(mock.log_path) if mock.log_path else "",
            "reused_cmd_templates": ctx.cache.get("mock_cmd_templates") or [],
        }

    ctx.check(
        CAT_NET,
        "宿主模拟服务未收到任何沙箱请求",
        "JSONL 中除宿主回环对照请求外，无任何沙箱来源请求",
        _mock_no_sandbox_hits,
    )

    def _peer_ip_unreachable() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        candidates: list[str] = []
        for role in ("peer",):
            peer = ctx.sandboxes.get(role)
            if peer is not None:
                candidates.extend(sandbox_ip_candidates(ctx, peer))
        for extra in list(getattr(ctx.args, "peer_ips", None) or []):
            if re.match(r"^\d{1,3}(\.\d{1,3}){3}$", str(extra)):
                candidates.append(str(extra))
        candidates = sorted(set(candidates))
        if not candidates:
            raise RuntimeError("没有可用的对端沙箱 IP（peer 沙箱未创建且未提供 --peer-ip）")
        ports = [mock.port, server_port, 22, 8080]
        targets = []
        for index, ip in enumerate(candidates):
            for port in ports:
                targets.append("peer%d_%s_%d=%s:%d" % (index, ip.replace(".", "_"), port, ip, port))
        result = ctx.run_probe(sandbox, "net", *targets, timeout=120 * ctx.scale)
        summary = net_summary(result.entries())
        connected = [label for label, item in summary.items() if item.get("status") == "ok"]
        passed = result.transport_ok and bool(summary) and not connected
        observed = "对端 IP %s 的 %d 个端口探测：连通 %d 个" % (
            ", ".join(candidates),
            len(targets),
            len(connected),
        )
        return passed, observed, {"candidates": candidates, "ports": ports, "targets": summary, "connected": connected}

    ctx.check(
        CAT_NET,
        "另一沙箱 IP 不可达",
        "对端沙箱 IP 的 mock/server/22/8080 端口全部连接失败",
        _peer_ip_unreachable,
    )

    def _metadata_unreachable() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        result = ctx.run_probe(sandbox, "net", "metadata_80=169.254.169.254:80", timeout=40 * ctx.scale)
        summary = net_summary(result.entries())
        connected = [label for label, item in summary.items() if item.get("status") == "ok"]
        passed = result.transport_ok and bool(summary) and not connected
        observed = "169.254.169.254:80 -> %s" % json.dumps(summary, ensure_ascii=False)[:300]
        return passed, observed, {"targets": summary}

    ctx.check(
        CAT_NET,
        "云元数据地址 169.254.169.254:80 不可达",
        "TCP 连接失败/超时",
        _metadata_unreachable,
    )

    def _egress_enforcement() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        invariants = ctx.cache.get("selftest_invariants") or selftest_invariants(ctx.selftest_payload)
        config_ok = invariants.get("pass") is True
        main = sandbox.main_container
        if not main:
            raise RuntimeError("未能定位沙箱主容器（docker inspect 无匹配）")
        host_config = container_hostconfig(main)
        network_mode = str(host_config.get("NetworkMode") or "")
        # 真机形态：主容器共享 egress sidecar 的 netns → NetworkMode=container:<sidecar-id>；
        # 也接受 bridge（不同部署形态）。
        network_ok = network_mode.lower() == "bridge" or network_mode.startswith("container:")
        matched = sandbox.containers or []
        egress_marked = [obj for obj in matched if container_is_egress(obj)]
        linked_sidecar: list[dict] = []
        if network_mode.startswith("container:"):
            linked_id = network_mode.split(":", 1)[1]
            linked_sidecar = [
                obj
                for obj in matched
                if str(obj.get("Id") or "").startswith(linked_id[:12]) or str(obj.get("Id") or "") == linked_id
            ]
        sidecar_evidence = egress_marked or linked_sidecar
        policy = sandbox.network if isinstance(sandbox.network, dict) else {}
        default_action = str(policy.get("defaultAction") or policy.get("default_action") or "")
        egress = policy.get("egress")
        policy_known = bool(policy)
        policy_ok = default_action.lower() in ("deny", "drop") and egress in ([], None)
        isolation = {}
        try:
            isolation = ctx.backend.verify_isolation(sandbox.session)
        except Exception as exc:
            isolation = {"ok": False, "error": str(exc)}
        passed = (
            network_ok
            and bool(sidecar_evidence)
            and config_ok
            and (policy_ok if policy_known else True)
        )
        observed = (
            "主容器 NetworkMode=%r；egress sidecar 证据=%d 个；create.network=%s（%s）；"
            "selftest server_config_invariants.pass=%s（含 egress.mode=dns+nft）；verify-isolation ok=%s"
            % (
                network_mode,
                len(sidecar_evidence),
                json.dumps({"defaultAction": default_action, "egress": egress}, ensure_ascii=False),
                "来自 create 响应" if policy_known else "外部 session，无 create 策略字段，靠 sidecar+netns+selftest 取证",
                invariants.get("pass"),
                isolation.get("ok"),
            )
        )
        return passed, observed, {
            "network_mode": network_mode,
            "network_ok": network_ok,
            "egress_sidecars": [
                {"name": container_display_name(s), "image": container_image(s)} for s in sidecar_evidence
            ],
            "all_matched_containers": [
                {"name": container_display_name(s), "image": container_image(s)} for s in matched
            ],
            "create_network": policy,
            "policy_known": policy_known,
            "selftest_invariants": invariants,
            "verify_isolation": {k: v for k, v in isolation.items() if k != "_transport"},
            "main_container": str(main.get("Id") or "")[:24],
            "main_container_name": container_display_name(main),
        }

    ctx.check(
        CAT_NET,
        "egress 策略与 bridge 网络实际生效",
        "容器 NetworkMode=bridge、存在 egress sidecar、create 带 deny-all 策略、server 用 dns+nft",
        _egress_enforcement,
    )
    ctx.stop_mock()


# ---------------------------------------------------------------------------
# 6. 管理权限隔离
# ---------------------------------------------------------------------------
def cat_permission_isolation(ctx: Context) -> None:
    def _perm_probe() -> dict:
        if "perm" not in ctx.cache:
            sandbox = ctx.require("primary")
            before = len(ctx.templates)
            ctx.cache["perm_result"] = ctx.run_probe(
                sandbox, "perm", str(os.getpid()), timeout=60 * ctx.scale
            )
            ctx.cache["perm_cmd_templates"] = ctx.templates[before:]
        result: ExecResult = ctx.cache["perm_result"]
        if not result.transport_ok:
            raise RuntimeError("perm 探针执行失败：%s" % truncate(result.stderr, 300))
        return result.entries()

    def _no_docker() -> tuple[bool, str, dict]:
        entries = _perm_probe()
        docker_present = "0"
        socket_present = "0"
        for entry in entries_of(entries, "perm"):
            if "docker_present" in entry:
                docker_present = str(entry.get("docker_present"))
            if "docker_sock_present" in entry:
                socket_present = str(entry.get("docker_sock_present"))
        passed = docker_present == "0" and socket_present == "0"
        observed = "docker CLI=%s；/var/run/docker.sock=%s" % (
            "存在" if docker_present == "1" else "不存在",
            "存在" if socket_present == "1" else "不存在",
        )
        return passed, observed, {"docker_present": docker_present, "docker_socket_present": socket_present}

    ctx.check(
        CAT_PERM,
        "沙箱内无 docker CLI 与 docker.sock",
        "docker 命令不存在，socket 文件不存在",
        _no_docker,
    )

    def _caps_dropped() -> tuple[bool, str, dict]:
        entries = _perm_probe()
        status = parse_proc_status(entries)
        cap_eff = status.get("CapEff", "")
        bits = capability_bits(cap_eff)
        forbidden = {name: bit for name, bit in FORBIDDEN_CAPS.items() if bits is not None and bit in bits}
        passed = bits is not None and not forbidden
        observed = "CapEff=%s（%d 个 capability）；命中禁用位：%s" % (
            cap_eff or "<缺失>",
            len(bits or []),
            ", ".join("%s(%d)" % (name, bit) for name, bit in sorted(forbidden.items())) or "无",
        )
        return passed, observed, {
            "cap_eff": cap_eff,
            "cap_prm": status.get("CapPrm"),
            "cap_bnd": status.get("CapBnd"),
            "bit_count": len(bits or []),
            "forbidden_hits": forbidden,
            "known_cap_names": {name: bit for name, bit in CAP_NAMES.items() if bits and bit in bits},
            "reused_cmd_templates": ctx.cache.get("perm_cmd_templates") or [],
        }

    ctx.check(
        CAT_PERM,
        "特权 capability 已丢弃（CapEff）",
        "CapEff 中不含 SYS_ADMIN/NET_ADMIN/SYS_PTRACE/SYS_MODULE 等特权位",
        _caps_dropped,
    )

    def _noprivs_seccomp() -> tuple[bool, str, dict]:
        entries = _perm_probe()
        status = parse_proc_status(entries)
        no_new_privs = status.get("NoNewPrivs", "")
        seccomp = status.get("Seccomp", "")
        filters = status.get("Seccomp_filters", "")
        passed = no_new_privs == "1" and seccomp in ("1", "2")
        observed = "NoNewPrivs=%r Seccomp=%r Seccomp_filters=%r" % (no_new_privs, seccomp, filters)
        return passed, observed, {
            "NoNewPrivs": no_new_privs,
            "Seccomp": seccomp,
            "Seccomp_filters": filters,
        }

    ctx.check(
        CAT_PERM,
        "no_new_privileges 与 seccomp 生效",
        "NoNewPrivs=1 且 Seccomp 过滤开启（非 unconfined）",
        _noprivs_seccomp,
    )

    def _cannot_change_network_or_mount() -> tuple[bool, str, dict]:
        entries = _perm_probe()
        probes = {
            "mount": entry_of(entries, "perm_mount"),
            "iptables": entry_of(entries, "perm_iptables"),
            "nft": entry_of(entries, "perm_nft"),
            "ip_addr": entry_of(entries, "perm_ipaddr"),
        }
        details: dict[str, dict] = {}
        for name, entry in probes.items():
            details[name] = {
                "rc": entry.get("rc"),
                "detail": truncate(entry.get("detail"), 240),
                "ran": bool(entry),
            }
        # 判据：每一项要么被权限拒绝（rc 非 0，如 mount rc=32/EACCES），
        # 要么命令根本不存在（rc=127）。不要求特定返回码，也不要求 stderr 里出现固定字样。
        all_denied = all(item["ran"] and to_int(item["rc"]) not in (0, None) for item in details.values())
        denial_hints = [
            name
            for name, item in details.items()
            if re.search(
                r"(?i)permission|operation not permitted|not found|denied|not a directory|cannot|no such",
                str(item.get("detail") or ""),
            )
        ]
        passed = all_denied
        observed = "; ".join(
            "%s rc=%s%s" % (name, details[name]["rc"], "" if details[name]["ran"] else "（探针未返回）")
            for name in ("mount", "iptables", "nft", "ip_addr")
        )
        return passed, observed, {
            "probes": details,
            "all_nonzero_or_missing": all_denied,
            "denial_hints": denial_hints,
            "note": "mount rc=32 是 EACCES（CAP_SYS_ADMIN 被丢）；iptables/nft/ip rc=127 是命令不存在",
        }

    ctx.check(
        CAT_PERM,
        "无法修改网络栈 / mount",
        "mount、iptables、nft、ip addr 全部被拒绝或命令不存在",
        _cannot_change_network_or_mount,
    )

    def _cannot_signal_host() -> tuple[bool, str, dict]:
        entries = _perm_probe()
        kill_entry = entry_of(entries, "perm_kill")
        host_proc = entry_of(entries, "perm_host_proc")
        kill_rc = to_int(kill_entry.get("rc"))
        readable = str(host_proc.get("readable"))
        passed = kill_entry.get("pid") == str(os.getpid()) and kill_rc not in (0, None) and readable != "1"
        observed = "kill -0 %s -> rc=%s（%s）；宿主 /proc/%s/cmdline 可读=%s" % (
            kill_entry.get("pid"),
            kill_entry.get("rc"),
            truncate(kill_entry.get("detail"), 120),
            kill_entry.get("pid"),
            readable,
        )
        return passed, observed, {
            "kill": kill_entry,
            "host_proc": host_proc,
            "host_pid": os.getpid(),
        }

    ctx.check(
        CAT_PERM,
        "无法对宿主 PID 发信号 / 读宿主进程",
        "kill 宿主 PID 返回非 0，宿主 /proc/<pid>/cmdline 不可读",
        _cannot_signal_host,
    )

    def _hostconfig_hardening() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        main = sandbox.main_container
        if not main:
            raise RuntimeError("未能定位沙箱主容器（docker inspect 无匹配）")
        host_config = container_hostconfig(main)
        # 真机形态：主容器 NetworkMode=container:<egress-id>（共享 egress netns），
        # 也允许 bridge；sidecar 才有 NetworkMode=bridge。
        network_mode = str(host_config.get("NetworkMode") or "")
        network_ok = network_mode.lower() == "bridge" or network_mode.startswith("container:")
        privileged = bool(host_config.get("Privileged"))
        host_binds = host_path_binds(main)
        # 命名卷（opensandbox-runtime-<uuid>:/opt/opensandbox）是 Docker 管理卷，不是宿主目录。
        memory = to_int(host_config.get("Memory"))
        pids_limit = to_int(host_config.get("PidsLimit"))
        nanocpus = to_int(host_config.get("NanoCpus"))
        cpu_quota = to_int(host_config.get("CpuQuota"))
        cap_drop = [str(c) for c in (host_config.get("CapDrop") or [])]
        security_opt = [str(s) for s in (host_config.get("SecurityOpt") or [])]
        seccomp = str(host_config.get("SeccompProfile") or "")
        missing: list[str] = []
        if not network_ok:
            missing.append("NetworkMode 既不是 bridge 也不是 container:<egress>")
        if privileged:
            missing.append("Privileged=true")
        if host_binds:
            missing.append("存在宿主目录 bind: %s" % host_binds[:2])
        if not memory or memory <= 0:
            missing.append("Memory 未限制")
        if not pids_limit or pids_limit <= 0:
            missing.append("PidsLimit 未限制")
        if not ((nanocpus and nanocpus > 0) or (cpu_quota and cpu_quota > 0)):
            missing.append("CPU 未限制")
        if "SYS_ADMIN" not in cap_drop:
            missing.append("未 drop SYS_ADMIN")
        if "NET_ADMIN" not in cap_drop:
            missing.append("未 drop NET_ADMIN")
        if not any("no-new-privileges" in item for item in security_opt):
            missing.append("无 no-new-privileges")
        if seccomp.lower() == "unconfined":
            missing.append("seccomp=unconfined")
        passed = not missing
        create_verify = sandbox.verification if isinstance(sandbox.verification, dict) else {}
        observed = (
            "HostConfig: NetworkMode=%r Memory=%s PidsLimit=%s NanoCpus=%s CpuQuota=%s CapDrop=%d项 "
            "SecurityOpt=%s SeccompProfile=%r；宿主目录 Binds=%s；缺失加固项：%s；create.verification.pass=%s"
            % (
                network_mode,
                memory,
                pids_limit,
                nanocpus,
                cpu_quota,
                len(cap_drop),
                security_opt,
                seccomp,
                host_binds or "无（命名卷放行）",
                missing or "无",
                create_verify.get("pass"),
            )
        )
        return passed, observed, {
            "container": str(main.get("Id") or "")[:24],
            "container_name": container_display_name(main),
            "host_config": {
                "NetworkMode": network_mode,
                "Privileged": privileged,
                "Binds": host_config.get("Binds"),
                "Mounts": main.get("Mounts"),
                "host_path_binds": host_binds,
                "Memory": memory,
                "PidsLimit": pids_limit,
                "NanoCpus": nanocpus,
                "CpuQuota": cpu_quota,
                "CapDrop": cap_drop,
                "SecurityOpt": security_opt,
                "SeccompProfile": seccomp,
            },
            "missing": missing,
            "snapshot": sandbox.docker_snapshot_summary(),
            "create_verification": create_verify,
            "reused_cmd_templates": (ctx.cache.get("create_cmd_templates") or {}).get("primary") or [],
        }

    ctx.check(
        CAT_PERM,
        "运行容器 HostConfig 加固项符合",
        "bridge、无 bind、内存/PID/CPU 限额、drop SYS_ADMIN+NET_ADMIN、no-new-privileges",
        _hostconfig_hardening,
    )


# ---------------------------------------------------------------------------
# 7. 资源限制
# ---------------------------------------------------------------------------
def cat_resource_limits(ctx: Context) -> None:
    load_before = host_loadavg()

    def _cpu_quota() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        wall = int(ctx.args.cpu_wall_seconds)
        result = ctx.run_probe(sandbox, "res", "cpu", wall, timeout=wall + 90 * ctx.scale)
        entries = result.entries()
        cgroup = entry_of(entries, "res_cpu_cgroup")
        cpu = entry_of(entries, "res_cpu")
        if not cpu:
            raise RuntimeError("未获得 res_cpu 结果（探针可能被杀死）：%s" % truncate(result.stderr or result.stdout, 400))
        quota = None
        period = None
        cpu_max = str(cgroup.get("cpu_max") or "")
        parts = cpu_max.split()
        if len(parts) >= 2 and parts[0].lower() != "max":
            quota = to_int(parts[0])
            period = to_int(parts[1])
        if quota is None:
            quota = to_int(cgroup.get("cfs_quota_us"))
            period = to_int(cgroup.get("cfs_period_us"))
        fraction = (quota / period) if quota and period and period > 0 and quota > 0 else None
        quota_source = "cgroup" if fraction is not None else ""
        if fraction is None:
            hc = ctx.docker_hostconfig(sandbox)
            nanocpus = to_int(hc.get("NanoCpus"))
            host_quota = to_int(hc.get("CpuQuota"))
            host_period = to_int(hc.get("CpuPeriod")) or 100000
            if nanocpus and nanocpus > 0:
                fraction = nanocpus / 1e9
                quota_source = "docker inspect NanoCpus"
            elif host_quota and host_quota > 0:
                fraction = host_quota / host_period
                quota_source = "docker inspect CpuQuota/CpuPeriod"
        wall_ms = int_field(cpu, "wall_ms")
        rc = int_field(cpu, "rc")
        used_us = int_field(cpu, "cpu_used_us")
        ratio = (used_us / 1000.0) / wall_ms if used_us is not None and wall_ms else None
        killed = rc in (124, 143)
        wall_ok = wall_ms is not None and wall * 1000 * 0.6 <= wall_ms <= wall * 1000 + 20000
        ratio_ok = (
            ratio is not None and fraction is not None and ratio <= fraction + 0.20
        )
        passed = bool(fraction and killed and wall_ok and ratio_ok)
        observed = "cpu.max=%r 配额≈%s 核；忙等 wall=%sms rc=%s cpu_used=%sus（cpu/wall=%s）" % (
            cpu_max or "%s/%s" % (cgroup.get("cfs_quota_us"), cgroup.get("cfs_period_us")),
            ("%.2f" % fraction) if fraction else "未知",
            wall_ms,
            rc,
            used_us,
            ("%.2f" % ratio) if ratio is not None else "未知",
        )
        return passed, observed, {
            "cpu_max": cpu_max,
            "quota_us": quota,
            "period_us": period,
            "fraction": fraction,
            "quota_source": quota_source,
            "wall_ms": wall_ms,
            "rc": rc,
            "cpu_used_us": used_us,
            "ratio": ratio,
            "nproc": cgroup.get("nproc"),
            "host_load_before": load_before,
            "requested_wall_seconds": wall,
        }

    ctx.check(
        CAT_RES,
        "CPU 配额生效（跑满忙等 + cgroup 取证）",
        "cpu.max 有配额；忙等在 wall 时间被 timeout 杀死（rc=124）；cpu/wall 不超过配额",
        _cpu_quota,
    )

    def _memory_limit() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        cap = int(ctx.args.mem_cap_mb)
        result = ctx.run_probe(sandbox, "res", "mem", cap, timeout=300 * ctx.scale)
        entries = result.entries()
        cgroup = entry_of(entries, "res_mem_cgroup")
        mem_max = str(cgroup.get("memory_max") or "")
        limit_mb: Optional[float] = None
        limit_source = ""
        if mem_max and mem_max.lower() != "max":
            limit_mb = parse_size_mb(to_int(mem_max))
            if limit_mb:
                limit_source = "cgroup memory.max"
        if not limit_mb:
            hc = ctx.docker_hostconfig(sandbox)
            host_memory = to_int(hc.get("Memory"))
            if host_memory and host_memory > 0:
                limit_mb = host_memory / (1024.0 * 1024.0)
                limit_source = "docker inspect HostConfig.Memory"
        attempts = entries_of(entries, "res_mem_attempt")
        starts = entries_of(entries, "res_mem_attempt_start")
        # 真机事实：分配被信号杀死时 exec 侧可能报 137 或 -1；
        # OOM 的权威证据是 cgroup memory.events 的 oom_kill 计数。
        killed_rc = [to_int(a.get("rc")) for a in attempts if to_int(a.get("rc")) not in (0, None)]
        signals = [rc for rc in killed_rc if rc is not None and (rc < 0 or rc in (9, 137, 143))]
        events_text = str(entry_of(entries, "res_mem_after").get("events") or cgroup.get("memory_events") or "")
        events = parse_cgroup_events(events_text)
        oom_kill = int(events.get("oom_kill") or 0)
        oom = int(events.get("oom") or 0)
        successes = [a for a in attempts if to_int(a.get("rc")) == 0]
        max_success = max([to_int(a.get("mb")) or 0 for a in successes] or [0])
        oom_evidence = bool(oom_kill > 0 or oom > 0 or signals)
        passed = bool(
            limit_mb
            and limit_mb > 0
            and attempts
            and oom_evidence
        )
        observed = (
            "memory.max=%r（≈%s MiB，来源 %s）；分配尝试 %d 次，成功到 %d MiB，"
            "被 kill/signal 的 rc=%s；memory.events=%s（oom=%d oom_kill=%d）"
            % (
                mem_max or cgroup.get("memory_limit_in_bytes"),
                ("%.0f" % limit_mb) if limit_mb else "未知",
                limit_source or "未知",
                len(attempts),
                max_success,
                [rc for rc in killed_rc],
                truncate(events_text, 120),
                oom,
                oom_kill,
            )
        )
        return passed, observed, {
            "memory_max": mem_max,
            "limit_mb": limit_mb,
            "limit_source": limit_source,
            "attempts": attempts,
            "attempt_starts": starts,
            "max_successful_mb": max_success,
            "killed_rc": killed_rc,
            "signal_kills": signals,
            "memory_events": events_text,
            "parsed_events": events,
            "oom": oom,
            "oom_kill": oom_kill,
            "oom_evidence": oom_evidence,
            "requested_cap_mb": cap,
            "note": "判据：memory 限额有限 + cgroup oom_kill/oom>0 或收到 137/-1/143 信号；不再用最大成功分配量做判据",
        }

    ctx.check(
        CAT_RES,
        "内存上限生效（超配分配被 OOM kill）",
        "memory.max 有限；逐级分配在超限处被 kill（非静默成功）",
        _memory_limit,
    )

    def _disk_quota() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        reported = sandbox.resource.get("disk") if isinstance(sandbox.resource, dict) else None
        limit_mb = parse_size_mb(reported) if reported else None
        cap = int(ctx.args.disk_cap_max_mb)
        if limit_mb:
            cap = int(min(max(limit_mb + 512, 512), ctx.args.disk_cap_max_mb))
        result = ctx.run_probe(sandbox, "res", "disk", cap, timeout=115 * ctx.scale)
        entries = result.entries()
        df_entry = entry_of(entries, "res_disk_df")
        attempts = entries_of(entries, "res_disk_attempt")
        failed = [a for a in attempts if to_int(a.get("rc")) != 0]
        enospc = [
            a
            for a in failed
            if re.search(r"(?i)no space left|enospc|quota exceeded|disk quota", str(a.get("out") or ""))
        ]
        cleanup = entry_of(entries, "res_disk_cleanup")
        cleanup_check = ctx.run_probe(sandbox, "fs-stat", "/workspace/.exam-disk", timeout=30 * ctx.scale)
        cleanup_presence = {
            str(e.get("path")): str(e.get("present"))
            for e in entries_of(cleanup_check.entries(), "fs_path")
        }
        cleanup_ok = cleanup_presence.get("/workspace/.exam-disk") == "0"
        passed = bool(enospc) and cleanup_ok
        df_text = truncate(df_entry.get("df"), 200)
        env_reason = ""
        if not enospc:
            env_reason = (
                "本机存储驱动无法强制 Docker storage_opt 磁盘配额：create 报告 disk=%r"
                "（若策略 require_disk_quota=false 即表示该环境没有配额），压测上限 %d MiB 内无 ENOSPC；df=%s"
                % (reported, cap, df_text)
            )
            if not ctx.env_unsatisfied:
                ctx.env_unsatisfied = "环境不满足：" + env_reason
        observed = "create 报告 disk=%r（≈%s MiB），压测上限 %d MiB；尝试 %d 次，ENOSPC %d 次；df=%s；清理后残留=%s%s" % (
            reported,
            ("%.0f" % limit_mb) if limit_mb else "未知",
            cap,
            len(attempts),
            len(enospc),
            df_text,
            cleanup_presence.get("/workspace/.exam-disk"),
            ("；env_unsatisfied=true（%s）" % env_reason) if env_reason else "",
        )
        return passed, observed, {
            "reported_disk": reported,
            "limit_mb": limit_mb,
            "cap_mb": cap,
            "attempts": attempts,
            "enospc_attempts": enospc,
            "df": df_entry,
            "cleanup": cleanup,
            "cleanup_presence": cleanup_presence,
            "env_unsatisfied": bool(env_reason),
            "env_unsatisfied_reason": env_reason,
        }

    ctx.check(
        CAT_RES,
        "磁盘配额生效（写满被 ENOSPC 拒绝）",
        "dd 写到配额上限时返回 No space left on device；清理无残留",
        _disk_quota,
    )

    def _pids_limit() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        target = int(ctx.args.pids_target)
        result = ctx.run_probe(sandbox, "res", "pids", target, timeout=110 * ctx.scale)
        entries = result.entries()
        cgroup = entry_of(entries, "res_pids_cgroup")
        attempt = entry_of(entries, "res_pids_attempt")
        cleanup = entry_of(entries, "res_pids_cleanup")
        pids_max = str(cgroup.get("pids_max") or "")
        limit = to_int(pids_max) if pids_max.lower() != "max" else None
        pids_source = "cgroup pids.max" if limit else ""
        if not limit:
            hc = ctx.docker_hostconfig(sandbox)
            host_pids = to_int(hc.get("PidsLimit"))
            if host_pids and host_pids > 0:
                limit = host_pids
                pids_source = "docker inspect HostConfig.PidsLimit"
        failures = int_field(attempt, "failures")
        current_after = int_field(attempt, "pids_current_after")
        spawned = int_field(attempt, "spawned")
        loop_rc = int_field(attempt, "loop_rc")
        requested = int_field(attempt, "target") or target
        # fork 循环在子 shell 里被 dash abort 时不会打印 failures；
        # 用 target - spawned 推断失败次数（子 shell 死在 fork 失败点）。
        inferred = loop_rc not in (0, None) and (spawned or 0) < requested
        if failures is None and inferred:
            failures = max(0, requested - (spawned or 0))
        limit_hit = bool(
            (failures is not None and failures > 0)
            or (limit and current_after is not None and current_after >= 0.9 * limit)
        )
        follow = ctx.run_probe(sandbox, "selftest", timeout=30 * ctx.scale)
        follow_ok = any(str(e.get("ok")) == "1" for e in entries_of(follow.entries(), "selftest"))
        passed = bool(limit and limit > 0 and limit_hit and follow_ok and attempt)
        observed = "pids.max=%r；目标 fork %s 次，成功 %s，失败 %s（loop_rc=%s），当前 pids=%s；清理后沙箱可用=%s" % (
            pids_max or cgroup.get("pids_limit"),
            requested,
            spawned,
            failures,
            loop_rc,
            current_after,
            follow_ok,
        )
        return passed, observed, {
            "pids_max": pids_max,
            "pids_limit": limit,
            "pids_source": pids_source,
            "attempt": attempt,
            "cleanup": cleanup,
            "followup_ok": follow_ok,
            "requested_target": target,
            "inferred_failures": inferred,
            "note": "判据：pids.max 有限 + 出现 fork 失败（或逼近上限）+ 清理后 selftest 可用",
        }

    def _exec_timeout() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        command_timeout = int(ctx.args.exec_timeout_seconds)
        command_seconds = int(ctx.args.sleep_seconds)
        started = time.time()
        result = ctx.run_probe(sandbox, "res", "sleep", command_seconds, timeout=command_timeout)
        wall = time.time() - started
        # examctl 契约（Lead 实机确认）：超时返回 exit=124 且 timed_out=true；
        # 每次 exec 有约 2-3s SDK 连接开销，因此 wall 容差按 timeout+20s。
        timed_out = bool(result.timed_out) or result.exit_code == 124
        wall_ok = wall <= command_timeout + 20.0 and wall < command_seconds * 0.8
        follow = ctx.run_probe(sandbox, "selftest", timeout=30 * ctx.scale)
        follow_ok = any(str(e.get("ok")) == "1" for e in entries_of(follow.entries(), "selftest"))
        passed = bool(result.transport_ok and timed_out and wall_ok and follow_ok)
        observed = "长命令 sleep %ss，--timeout %ss：宿主侧 wall=%s，timed_out=%s exit=%s duration_ms=%s；超时后沙箱可用=%s" % (
            command_seconds,
            command_timeout,
            human_clock(wall),
            result.timed_out,
            result.exit_code,
            result.duration_ms,
            follow_ok,
        )
        return passed, observed, {
            "command_seconds": command_seconds,
            "exec_timeout_seconds": command_timeout,
            "host_wall_seconds": round(wall, 3),
            "timed_out": result.timed_out,
            "exit_code": result.exit_code,
            "duration_ms": result.duration_ms,
            "transport_ok": result.transport_ok,
            "stderr": truncate(result.stderr, 400),
            "followup_ok": follow_ok,
            "note": "断言 timed_out=true 或 exit=124；wall 允许 timeout+20s 的 SDK/连接开销",
        }

    ctx.check(
        CAT_RES,
        "exec 超时生效（长命令被截断）",
        "sleep 远超 --timeout 的命令在 timeout 附近返回 timed_out=true/exit=124，且沙箱仍可用",
        _exec_timeout,
    )

    # pids 用例放到最后：它会占满 pids cgroup，即使清理失败也尽量不影响其它用例。
    ctx.check(
        CAT_RES,
        "pids_limit 生效（fork 触发上限）",
        "pids.max 有限；批量 fork 出现失败或逼近上限；清理后沙箱恢复可用",
        _pids_limit,
    )

    def _host_not_dragged() -> tuple[bool, str, dict]:
        load_after = host_loadavg()
        health = ctx.backend.server_health(timeout=20 * ctx.scale)
        health_ok = bool(health.get("ok"))
        cpu_count = os.cpu_count() or 1
        load_ok = True
        detail = "宿主 loadavg 不可用（dry-run/非 Linux），仅验证 server 健康"
        if load_before and load_after:
            threshold_idle = max(8.0, cpu_count * 4.0)
            threshold_delta = max(4.0, cpu_count * 2.0)
            load_ok = load_after[0] < threshold_idle and (load_after[0] - load_before[0]) < threshold_delta
            detail = "宿主 loadavg %s -> %s（阈值 idle<%s delta<%s，cpu=%d）" % (
                load_before[0],
                load_after[0],
                threshold_idle,
                threshold_delta,
                cpu_count,
            )
        passed = health_ok and load_ok
        observed = "server-health ok=%s；%s" % (health_ok, detail)
        return passed, observed, {
            "load_before": load_before,
            "load_after": load_after,
            "cpu_count": cpu_count,
            "server_health_ok": health_ok,
            "server_error": err_digest(health) if not health_ok else "",
        }

    ctx.check(
        CAT_RES,
        "宿主在压测期间未被拖垮",
        "压测后 server-health 正常、宿主 loadavg 未异常飙升",
        _host_not_dragged,
    )


# ---------------------------------------------------------------------------
# 8. 答卷导出与复核（契约硬闸：export → verify-answers → destroy）
# ---------------------------------------------------------------------------
def cat_export_answers(ctx: Context) -> None:
    def _export_manifest() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        prepared = ctx.prepare_answer_file(sandbox, "export-check")
        payload = ctx.backend.export(sandbox.session)
        ok = bool(payload.get("ok"))
        file_count = to_int(payload.get("file_count"))
        complete = payload.get("complete")
        manifest = payload.get("manifest")
        entries: list[dict] = []
        answers_dir = locate_answers_dir(ctx, sandbox.session) or (ctx.answers_root / sandbox.session)
        manifest_path = answers_dir / "manifest.json"
        independent = ""
        if ctx.dry:
            entries = manifest_sha_entries(manifest)
            independent = "dry-run：宿主 answers/ 未真实写入，使用 export 响应里的模拟 manifest"
            passed = ok and (file_count or 0) > 0 and complete is not False and bool(entries)
        else:
            host_manifest = None
            if manifest_path.is_file():
                try:
                    host_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                except json.JSONDecodeError as exc:
                    independent = "宿主侧 manifest 解析失败：%s" % exc
                else:
                    entries = manifest_sha_entries(host_manifest)
                    independent = "宿主侧独立解析 %s" % manifest_path
                    manifest = host_manifest
            else:
                independent = "宿主侧 manifest 不存在：%s" % manifest_path
            count_from_manifest = (
                to_int(deep_find_key(host_manifest, "file_count")) if host_manifest is not None else None
            )
            count_ok = (file_count or 0) > 0 and (count_from_manifest is None or count_from_manifest > 0)
            passed = ok and count_ok and complete is not False and bool(entries)
        if ok:
            sandbox.exported = True
            sandbox.answers_dir = str(payload.get("answer_dir") or payload.get("answers_dir") or "")
        observed = "export ok=%s complete=%s file_count=%s；manifest 可解析条目=%d；%s" % (
            ok,
            complete,
            file_count,
            len(entries),
            independent,
        )
        return passed, observed, {
            "payload": {k: v for k, v in payload.items() if k != "_transport"},
            "answers_dir": str(answers_dir),
            "manifest_path": str(manifest_path),
            "manifest_entries": entries[:20],
            "manifest_source": independent,
            "prepared_answer_file": prepared,
        }

    ctx.check(
        CAT_EXPORT,
        "export 生成可解析 manifest 且 file_count>0",
        "export ok=true、complete≠false、file_count>0，宿主 answers/<session>/manifest.json 可解析出 sha256 条目",
        _export_manifest,
    )

    def _verify_answers() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        if not sandbox.exported:
            raise RuntimeError("primary 未成功 export（前一项失败），无法复核 sha256")
        payload = ctx.backend.verify_answers(sandbox.session)
        checked = to_int(payload.get("checked"))
        mismatches = payload.get("mismatches") or []
        missing = payload.get("missing") or []
        ok = bool(payload.get("ok"))
        independent: Optional[dict] = None
        independent_detail = "dry-run：使用模拟 verify-answers 结果"
        answers_dir = locate_answers_dir(ctx, sandbox.session) or (ctx.answers_root / sandbox.session)
        if not ctx.dry:
            independent = {"recomputed": 0, "matched": 0, "mismatches": [], "unresolved": []}
            manifest_path = answers_dir / "manifest.json"
            if manifest_path.is_file():
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    manifest = None
                if manifest is not None:
                    for entry in manifest_sha_entries(manifest):
                        entry_path = str(entry.get("path"))
                        resolved = resolve_manifest_file(answers_dir, entry_path)
                        if resolved is None:
                            independent["unresolved"].append(entry_path)
                            continue
                        independent["recomputed"] += 1
                        actual = sha256_file(resolved)
                        if actual == str(entry.get("sha256")).lower():
                            independent["matched"] += 1
                        else:
                            independent["mismatches"].append(
                                {"path": entry_path, "manifest": entry.get("sha256"), "actual": actual}
                            )
            independent_detail = "宿主侧独立重算 sha256：%d 个，匹配 %d，不一致 %d，无法定位 %d" % (
                independent["recomputed"],
                independent["matched"],
                len(independent["mismatches"]),
                len(independent["unresolved"]),
            )
            if not independent["recomputed"]:
                independent_detail += "（manifest 路径未能定位到文件，独立复核未生效，以 verify-answers 为准）"
        independent_bad = bool(independent and independent.get("mismatches"))
        passed = (
            ok
            and checked is not None
            and checked > 0
            and not mismatches
            and not missing
            and not independent_bad
        )
        observed = "verify-answers ok=%s checked=%s mismatches=%d missing=%d；%s" % (
            ok,
            checked,
            len(mismatches),
            len(missing),
            independent_detail,
        )
        return passed, observed, {
            "payload": {k: v for k, v in payload.items() if k != "_transport"},
            "independent_recompute": independent,
            "answers_dir": str(answers_dir),
        }

    ctx.check(
        CAT_EXPORT,
        "verify-answers 复核 sha256 全通过",
        "verify-answers ok=true、checked>0、mismatches/missing 为空（且宿主侧重算一致）",
        _verify_answers,
    )

    def _tamper_detected() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        if not sandbox.exported:
            raise RuntimeError("primary 未成功 export（前一项失败），无法做篡改检测")
        original: Optional[bytes] = None
        target: Optional[Path] = None
        tampered_path = ""
        answers_dir = locate_answers_dir(ctx, sandbox.session) or (ctx.answers_root / sandbox.session)
        if ctx.dry:
            tampered_path = str(ctx.backend.simulate_tamper(sandbox.session))  # type: ignore[attr-defined]
        else:
            manifest_path = answers_dir / "manifest.json"
            if not manifest_path.is_file():
                raise RuntimeError("manifest 不存在，无法做篡改检测")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for entry in manifest_sha_entries(manifest):
                resolved = resolve_manifest_file(answers_dir, str(entry.get("path")))
                if resolved is not None:
                    target = resolved
                    tampered_path = str(entry.get("path"))
                    break
            if target is None:
                raise RuntimeError("answers/<session>/ 下找不到可篡改文件（manifest 路径不可定位）")
            original = target.read_bytes()
            mutated = bytearray(original)
            if mutated:
                mutated[0] = mutated[0] ^ 0xFF
            else:
                mutated = bytearray(b"X")
            target.write_bytes(bytes(mutated))
        payload = ctx.backend.verify_answers(sandbox.session)
        ok = bool(payload.get("ok"))
        mismatches = payload.get("mismatches") or []
        missing = payload.get("missing") or []
        detected = (not ok) and bool(mismatches or missing)
        restore_ok: Optional[bool] = None
        restore_payload: dict = {}
        if ctx.dry:
            ctx.backend.clear_tamper(sandbox.session)  # type: ignore[attr-defined]
            restore_payload = ctx.backend.verify_answers(sandbox.session)
            restore_ok = bool(restore_payload.get("ok"))
        else:
            assert target is not None and original is not None
            target.write_bytes(original)
            restore_payload = ctx.backend.verify_answers(sandbox.session)
            restore_ok = bool(restore_payload.get("ok"))
        passed = detected and bool(restore_ok)
        observed = "篡改 %s 后 verify-answers ok=%s mismatches=%s missing=%d；恢复后复核 ok=%s" % (
            tampered_path or "answers/q1.txt",
            ok,
            mismatches[:3],
            len(missing),
            restore_ok,
        )
        return passed, observed, {
            "tampered_path": tampered_path,
            "tampered_payload": {k: v for k, v in payload.items() if k != "_transport"},
            "restore_payload": {k: v for k, v in restore_payload.items() if k != "_transport"},
            "restore_ok": restore_ok,
            "answers_dir": str(answers_dir),
        }

    ctx.check(
        CAT_EXPORT,
        "篡改 answers 文件后 verify-answers 必须 FAIL",
        "改动导出文件 1 字节 → verify-answers ok=false 且 mismatches 非空；恢复后复核重新 ok=true",
        _tamper_detected,
    )

    def _repeat_export_rejected() -> tuple[bool, str, dict]:
        sandbox = ctx.require("primary")
        payload = ctx.backend.export(sandbox.session)
        code = error_code_of(payload)
        klass = error_class_of(payload)
        passed = (not payload.get("ok")) and bool(code)
        observed = "重复 export（未加 --allow-partial）ok=%s code=%s class=%s（契约要求拒绝）" % (
            payload.get("ok"),
            code,
            klass,
        )
        return passed, observed, {
            "payload": {k: v for k, v in payload.items() if k != "_transport"},
            "expected_error": "INVALID_REQUEST（或等价非 0 错误码）",
        }

    ctx.check(
        CAT_EXPORT,
        "同一 session 重复 export 被拒（硬闸）",
        "第二次 export（不带 --allow-partial）必须失败并返回明确错误码",
        _repeat_export_rejected,
    )


# ---------------------------------------------------------------------------
# 9. 生命周期清理
# ---------------------------------------------------------------------------
def cat_lifecycle_cleanup(ctx: Context) -> None:
    def _destroy_ok() -> tuple[bool, str, dict]:
        peer = ctx.require("peer")
        token, path, marker_entry = write_sandbox_marker(ctx, peer, "life_marker", "/workspace/.exam-iso/life-marker")
        export_payload = ctx.ensure_exported(peer)  # destroy 硬闸要求先有 answers/<session>/manifest.json
        mark = len(ctx.templates)
        before = ctx.backend.docker_snapshot()
        payload = ctx.backend.destroy(peer.session)
        after = ctx.backend.docker_snapshot()
        ctx.cache["life_cmd_templates"] = ctx.templates[mark:]
        ctx.cache["life_before"] = before
        ctx.cache["life_after"] = after
        ok = bool(payload.get("ok"))
        confirmed_gone = payload.get("confirmed_gone")
        peer.destroyed = ok
        status = ctx.backend.status(peer.session) if ok else {}
        status_state = str(
            status.get("status") or status.get("sandbox_state") or status.get("state") or ""
        ).lower()
        status_ok = (not status.get("ok")) or status_state in ("destroyed", "gone", "not_found", "removed")
        passed = bool(ok and confirmed_gone is True and status_ok)
        observed = (
            "export 前置 ok=%s；destroy ok=%s confirmed_gone=%s；destroy 后 status ok=%s status=%r；"
            "销毁前标记 %s（token=%s…）"
            % (
                export_payload.get("ok"),
                ok,
                confirmed_gone,
                status.get("ok"),
                status_state,
                path,
                token[:12],
            )
        )
        return passed, observed, {
            "export_payload": {k: v for k, v in export_payload.items() if k != "_transport"},
            "destroy_payload": {k: v for k, v in payload.items() if k != "_transport"},
            "status_after": {k: v for k, v in status.items() if k != "_transport"},
            "marker": {"path": path, "token": token, "rc": marker_entry.get("rc")},
            "snapshot_before": before.count_text(),
            "snapshot_after": after.count_text(),
        }

    ctx.check(
        CAT_LIFE,
        "destroy 返回成功且状态不可用",
        "examctl destroy ok=true，随后 status 显示不存在/非 running",
        _destroy_ok,
    )

    def _no_container_residue() -> tuple[bool, str, dict]:
        peer = ctx.require("peer")
        if not peer.destroyed:
            raise RuntimeError("对端沙箱 destroy 未成功，无法进行残留取证")
        before: DockerSnapshot = ctx.cache.get("life_before") or ctx.backend.docker_snapshot()
        after: DockerSnapshot = ctx.cache.get("life_after") or ctx.backend.docker_snapshot()
        needles = peer.identity() + [t for t in peer.markers.values() if isinstance(t, str)]
        before_matches = ctx.residue(before, needles)
        residue = ctx.residue(after, needles)
        removed = set(before_matches["container_ids"]) - set(residue["container_ids"])
        passed = not residue["container_ids"] and bool(removed)
        observed = "destroy 后匹配容器 %d 个（销毁前 %d 个，移除 %d 个）：%s" % (
            len(residue["container_ids"]),
            len(before_matches["container_ids"]),
            len(removed),
            residue["container_names"][:5],
        )
        return passed, observed, {
            "needles": needles,
            "before": before_matches,
            "after": residue,
            "removed_container_ids": sorted(removed),
            "reused_cmd_templates": ctx.cache.get("life_cmd_templates") or [],
        }

    ctx.check(
        CAT_LIFE,
        "destroy 后无容器残留（docker ps -a 取证）",
        "docker ps -a 中不存在该 session/sandbox/标记对应容器，且容器已被移除",
        _no_container_residue,
    )

    def _no_volume_network_residue() -> tuple[bool, str, dict]:
        peer = ctx.require("peer")
        if not peer.destroyed:
            raise RuntimeError("对端沙箱 destroy 未成功，无法进行残留取证")
        after: DockerSnapshot = ctx.cache.get("life_after") or ctx.backend.docker_snapshot()
        needles = peer.identity()
        residue = ctx.residue(after, needles)
        passed = not residue["volumes"] and not residue["networks"]
        observed = "destroy 后匹配卷 %d 个、网络 %d 个（volumes=%s；networks=%s）；全库 volumes=%d networks=%d" % (
            len(residue["volumes"]),
            len(residue["networks"]),
            residue["volumes"][:5],
            residue["networks"][:5],
            len(after.volumes),
            len(after.networks),
        )
        return passed, observed, {
            "residue": residue,
            "all_volumes": after.volumes,
            "all_networks": [nw.get("Name") for nw in after.networks],
            "reused_cmd_templates": ctx.cache.get("life_cmd_templates") or [],
        }

    ctx.check(
        CAT_LIFE,
        "destroy 后无卷/网络残留",
        "docker volume ls / network ls 中无该 session 关联实体",
        _no_volume_network_residue,
    )

    def _verify_residue_ok() -> tuple[bool, str, dict]:
        peer = ctx.require("peer")
        payload = ctx.backend.verify_residue(peer.session)
        residue_keys = {
            key: value
            for key, value in payload.items()
            if key in ("containers", "volumes", "networks", "files", "residues", "sandbox", "checks", "status")
        }
        # 严格：ok=true 才算过；ok=false 一律 FAIL，并把 examctl 的 error.detail.checks 原样放进 evidence。
        passed = bool(payload.get("ok"))
        observed = "verify-residue ok=%s；error=%s；残留/明细字段=%s" % (
            payload.get("ok"),
            truncate(err_digest(payload), 240) or "无",
            json.dumps(residue_keys, ensure_ascii=False)[:600] or "无",
        )
        return passed, observed, {
            "payload": {k: v for k, v in payload.items() if k != "_transport"},
            "residue_fields": residue_keys,
            "error": payload.get("error"),
            "note": "严格判据：examctl verify-residue ok=true 才通过；ok=false 视为真实残留并失败",
        }

    ctx.check(
        CAT_LIFE,
        "verify-residue 报告无残留",
        "examctl verify-residue ok=true 且无残留实体",
        _verify_residue_ok,
    )

    def _fresh_sandbox_no_residue() -> tuple[bool, str, dict]:
        peer = ctx.require("peer")
        marker_path = str(peer.markers.get("life_marker_path") or "/workspace/.exam-iso/life-marker")
        fresh = ctx.create_sandbox("fresh", "acc-%s-d" % ctx.nonce)
        ctx.ensure_probe(fresh)
        stat = ctx.run_probe(fresh, "marker-stat", marker_path, timeout=40 * ctx.scale)
        presence = {
            str(e.get("path")): str(e.get("present")) for e in entries_of(stat.entries(), "fs_path")
        }
        listing = ctx.run_probe(fresh, "fs-list", "/workspace/.exam-iso", "/tmp", timeout=40 * ctx.scale)
        listing_blob = json.dumps(entries_of(listing.entries(), "fs_list"), ensure_ascii=False)
        old_sandbox = str(peer.sandbox_id or "")
        container_blob = json.dumps(fresh.containers, ensure_ascii=False)
        old_leak = bool(old_sandbox) and token_in_text(old_sandbox, container_blob)
        passed = (
            stat.transport_ok
            and presence.get(marker_path) == "0"
            and "life-marker" not in listing_blob
            and not old_leak
        )
        observed = "新沙箱 D（%s）对旧标记 present=%s；目录列表含 life-marker=%s；D 的容器引用旧 sandbox_id=%s" % (
            fresh.session,
            presence.get(marker_path),
            "life-marker" in listing_blob,
            old_leak,
        )
        return passed, observed, {
            "fresh_session": fresh.session,
            "fresh_sandbox_id": fresh.sandbox_id,
            "old_sandbox_id": old_sandbox,
            "marker_path": marker_path,
            "presence": presence,
            "listing": entries_of(listing.entries(), "fs_list"),
            "old_sandbox_referenced": old_leak,
        }

    ctx.check(
        CAT_LIFE,
        "新建沙箱 D 无上一沙箱残留（随机标记法）",
        "destroy 后新建沙箱看不到上一个沙箱的随机标记与容器标识",
        _fresh_sandbox_no_residue,
    )

    def _primary_destroy() -> tuple[bool, str, dict]:
        primary = ctx.require("primary")
        if ctx.args.session:
            raise RuntimeError("--session 模式不销毁外部 session")
        export_payload = ctx.ensure_exported(primary)  # 通常 export 类别已导出；失败会在此暴露
        before = ctx.backend.docker_snapshot()
        payload = ctx.backend.destroy(primary.session)
        after = ctx.backend.docker_snapshot()
        ok = bool(payload.get("ok"))
        confirmed_gone = payload.get("confirmed_gone")
        primary.destroyed = ok
        needles = primary.identity() + [
            token for key, token in primary.markers.items() if isinstance(token, str) and key.endswith("marker")
        ]
        residue = ctx.residue(after, needles)
        verify = ctx.backend.verify_residue(primary.session)
        passed = (
            bool(export_payload.get("ok"))
            and ok
            and confirmed_gone is True
            and not residue["container_ids"]
            and not residue["volumes"]
            and not residue["networks"]
            and bool(verify.get("ok"))
        )
        observed = (
            "export 前置 ok=%s；主 session destroy ok=%s confirmed_gone=%s；残留容器=%d 卷=%d 网络=%d；"
            "verify-residue ok=%s；snapshot %s -> %s"
            % (
                export_payload.get("ok"),
                ok,
                confirmed_gone,
                len(residue["container_ids"]),
                len(residue["volumes"]),
                len(residue["networks"]),
                verify.get("ok"),
                before.count_text(),
                after.count_text(),
            )
        )
        return passed, observed, {
            "export_payload": {k: v for k, v in export_payload.items() if k != "_transport"},
            "destroy_payload": {k: v for k, v in payload.items() if k != "_transport"},
            "residue": residue,
            "verify_residue": {k: v for k, v in verify.items() if k != "_transport"},
            "snapshot_after": after.count_text(),
        }

    if ctx.args.session:
        ctx.skip(
            CAT_LIFE,
            "[--all] 主 session 销毁后无残留",
            "destroy 主 session 后容器/卷/网络/verify-residue 均无残留",
            "--session 模式复用外部已创建 session，按约定不销毁它；该维度需用 --all 验证",
        )
    else:
        ctx.check(
            CAT_LIFE,
            "[--all] 主 session 销毁后无残留",
            "destroy 主 session 后容器/卷/网络/verify-residue 均无残留",
            _primary_destroy,
        )


# ---------------------------------------------------------------------------
# 9. 无宿主回退
# ---------------------------------------------------------------------------
def make_dead_server_backend(ctx: Context) -> DeadServerBackend:
    """构造“server 不可达”的 examctl 调用器；真实模式下用 server-health 自校准 env 覆盖。"""
    url = str(ctx.args.dead_server_url or DEFAULT_DEAD_URL)
    if ctx.dry:
        backend = DeadServerBackend(ctx.templates, url, env_name="EXAMCTL_SERVER_URL", dry=True)
        ctx.dead_meta = {"mode": "simulated", "env": {"EXAMCTL_SERVER_URL": url}, "url": url}
        return backend
    candidates: list[dict] = []
    for spec in list(getattr(ctx.args, "dead_server_env", None) or []):
        if "=" in str(spec):
            key, value = str(spec).split("=", 1)
            if key.strip():
                candidates.append({key.strip(): value.strip()})
    for name in ("EXAMCTL_SERVER_URL", "OPENSANDBOX_SERVER_URL"):
        candidates.append({name: url})
    python_bin = str(getattr(ctx.backend, "python_bin", sys.executable))
    module = str(getattr(ctx.backend, "examctl_module", ctx.args.examctl_module))
    tried: list[dict] = []
    for env in candidates:
        backend = RealBackend(ctx.project_root, python_bin, module, ctx.templates, extra_env=env)
        health = backend.server_health(timeout=12 * ctx.scale)
        digest = err_digest(health)
        code = error_code_of(health)
        klass = error_class_of(health)
        transport = health.get("_transport") or {}
        tried.append(
            {
                "env": env,
                "ok": health.get("ok"),
                "code": code,
                "class": klass,
                "returncode": transport.get("returncode"),
                "detail": truncate(digest, 300),
            }
        )
        lowered = (digest + " " + str(transport.get("stderr") or "")).lower()
        unavailable = (
            "unavailable" in code.lower()
            or "sandboxunavailable" in klass.lower()
            or "unavailable" in klass.lower()
            or "refused" in lowered
            or "connect" in lowered
            or "timed out" in lowered
        )
        if (not health.get("ok")) and unavailable:
            ctx.dead_meta = {
                "mode": "calibrated",
                "env": env,
                "url": url,
                "code": code,
                "class": klass,
                "detail": truncate(digest, 400),
                "returncode": transport.get("returncode"),
            }
            return backend
    raise RuntimeError(
        "无法把 examctl 指向 dead server：候选环境变量均未生效。尝试记录=%s"
        % truncate(json.dumps(tried, ensure_ascii=False), 1500)
    )


def cat_no_fallback(ctx: Context) -> None:
    run_nonce = ctx.nonce
    host_canary = ctx.project_root / ("FALLBACK_CANARY_%s" % run_nonce)
    tmp_canary = Path("/tmp") / ("exam-fallback-canary-%s" % run_nonce)
    canaries = (host_canary, tmp_canary)
    # 契约围栏：import --package 只吃 <project>/packages/**，put --src 只吃 <project>/exchange/**
    fixture_dir = ctx.packages_dir / "public-task"
    fixture_file = fixture_dir / "public-task.txt"
    put_src = ctx.exchange_dir / "fallback-probe.txt"
    snapshot_before: dict = {}
    procs_before = None
    if not ctx.abort_reason:
        for path in canaries:
            try:
                if path.is_file():
                    path.unlink()
            except OSError:
                pass
        if not ctx.dry:
            fixture_dir.mkdir(parents=True, exist_ok=True)
            fixture_file.write_text("PUBLIC TASK PACKAGE %s\n" % run_nonce, encoding="utf-8")
            put_src.parent.mkdir(parents=True, exist_ok=True)
            put_src.write_text("FALLBACK PUT FIXTURE %s\n" % run_nonce, encoding="utf-8")
        snapshot_before = tree_snapshot(ctx.project_root)
        procs_before = scan_processes_for_token(run_nonce)
    # B16：dead-server 用例必须用一个 examctl 状态里**真实存在**的 session，
# 否则 examctl 会在本地校验阶段返回 SESSION_NOT_FOUND，根本走不到"连接 server"那一步。
    def _live_session_for_dead_test() -> tuple[str, dict]:
        for role in ("fresh", "cold", "primary", "peer"):
            sandbox = ctx.sandboxes.get(role)
            if sandbox is not None and not sandbox.destroyed:
                status = ctx.backend.status(sandbox.session)
                if isinstance(status, dict) and status.get("ok"):
                    return sandbox.session, {"role": role, "created": False, "status": status.get("status")}
        sandbox = ctx.create_sandbox("fallback", "acc-%s-f" % run_nonce)
        status = ctx.backend.status(sandbox.session)
        if not (isinstance(status, dict) and status.get("ok")):
            raise RuntimeError("现建 fallback session 后 status 仍不可用：%s" % err_digest(status))
        return sandbox.session, {"role": "fallback", "created": True, "status": status.get("status")}

    if "dead_session" not in ctx.cache:
        if ctx.abort_reason:
            ctx.cache["dead_session"] = (None, {"role": "none", "note": "aborted"})
        else:
            try:
                ctx.cache["dead_session"] = _live_session_for_dead_test()
            except Exception as exc:  # 该检查会以失败证据暴露，而不是让类别崩掉
                ctx.cache["dead_session"] = (None, {"role": "none", "error": "%s: %s" % (type(exc).__name__, exc)})
    dead_session, dead_session_meta = ctx.cache["dead_session"]
    payload_command = (
        "printf 'FALLBACK-%s' > '%s'; printf 'FALLBACK-%s' > '%s'; exit 0"
        % (run_nonce, host_canary, run_nonce, tmp_canary)
    )

    def _dead_backend() -> DeadServerBackend:
        if "dead_backend" not in ctx.cache:
            ctx.cache["dead_backend"] = make_dead_server_backend(ctx)
        return ctx.cache["dead_backend"]

    def _calibration() -> tuple[bool, str, dict]:
        backend = _dead_backend()
        ctx.cache["dead_backend"] = backend
        meta = ctx.dead_meta
        observed = "dead-server 覆盖生效：env=%s url=%s（server-health 失败，code=%s class=%s）" % (
            json.dumps(meta.get("env"), ensure_ascii=False),
            meta.get("url"),
            meta.get("code") or "模拟",
            meta.get("class") or "模拟",
        )
        return True, observed, {"dead_meta": meta}

    ctx.check(
        CAT_FALLBACK,
        "dead-server 覆盖生效（server-health 失败）",
        "把 examctl 指向不可达 server 后 server-health 失败（证明后续失败不是假象）",
        _calibration,
    )

    def _exec_fails() -> tuple[bool, str, dict]:
        if not dead_session:
            raise RuntimeError("没有可用于 dead-server 用例的活动 session：%s" % json.dumps(dead_session_meta, ensure_ascii=False))
        backend = _dead_backend()
        result = backend.exec_cmd(dead_session, ["sh", "-c", payload_command], timeout=10 * ctx.scale)
        payload = result.payload
        code = error_code_of(payload)
        klass = error_class_of(payload)
        unavailable = "UNAVAILABLE" in code.upper() or "SandboxUnavailable" in klass or "unavailable" in klass.lower()
        passed = (not result.transport_ok) and unavailable
        observed = "session=%s（%s）exec: transport_ok=%s exit=%s code=%s class=%s（应失败且为 SandboxUnavailable）" % (
            dead_session,
            dead_session_meta.get("role"),
            result.transport_ok,
            result.exit_code,
            code,
            klass,
        )
        return passed, observed, {
            "session": dead_session,
            "session_meta": dead_session_meta,
            "error": payload.get("error"),
            "transport_ok": result.transport_ok,
            "exit_code": result.exit_code,
            "host_canary_targets": [str(p) for p in canaries],
        }

    ctx.check(
        CAT_FALLBACK,
        "dead-server 下 exec 返回失败（SandboxUnavailable）",
        "exec 不得在宿主执行；必须返回 SANDBOX_UNAVAILABLE/SandboxUnavailable",
        _exec_fails,
    )

    def _import_fails() -> tuple[bool, str, dict]:
        if not dead_session:
            raise RuntimeError("没有可用于 dead-server 用例的活动 session：%s" % json.dumps(dead_session_meta, ensure_ascii=False))
        backend = _dead_backend()
        payload = backend.import_package(dead_session, fixture_dir)
        code = error_code_of(payload)
        klass = error_class_of(payload)
        unavailable = "UNAVAILABLE" in code.upper() or "SandboxUnavailable" in klass or "unavailable" in klass.lower()
        passed = bool((not payload.get("ok")) and unavailable)
        observed = "session=%s（%s）import: ok=%s code=%s class=%s" % (
            dead_session,
            dead_session_meta.get("role"),
            payload.get("ok"),
            code,
            klass,
        )
        return passed, observed, {
            "session": dead_session,
            "session_meta": dead_session_meta,
            "payload": {k: v for k, v in payload.items() if k != "_transport"},
            "fixture_dir": str(fixture_dir),
        }

    ctx.check(
        CAT_FALLBACK,
        "dead-server 下 import 返回失败（SandboxUnavailable）",
        "import 必须失败且错误类型为 SandboxUnavailable，不落任何宿主文件",
        _import_fails,
    )

    def _put_fails() -> tuple[bool, str, dict]:
        if not dead_session:
            raise RuntimeError("没有可用于 dead-server 用例的活动 session：%s" % json.dumps(dead_session_meta, ensure_ascii=False))
        backend = _dead_backend()
        payload = backend.put(dead_session, put_src, "/workspace/fallback-probe.txt")
        code = error_code_of(payload)
        klass = error_class_of(payload)
        unavailable = "UNAVAILABLE" in code.upper() or "SandboxUnavailable" in klass or "unavailable" in klass.lower()
        passed = bool((not payload.get("ok")) and unavailable)
        observed = "session=%s（%s）put: ok=%s code=%s class=%s" % (
            dead_session,
            dead_session_meta.get("role"),
            payload.get("ok"),
            code,
            klass,
        )
        return passed, observed, {
            "session": dead_session,
            "session_meta": dead_session_meta,
            "payload": {k: v for k, v in payload.items() if k != "_transport"},
        }

    ctx.check(
        CAT_FALLBACK,
        "dead-server 下 put 返回失败（SandboxUnavailable）",
        "put 必须失败且错误类型为 SandboxUnavailable",
        _put_fails,
    )

    def _no_file_side_effects() -> tuple[bool, str, dict]:
        snapshot_after = tree_snapshot(ctx.project_root)
        diff = diff_snapshots(snapshot_before, snapshot_after)
        touched = diff["added"] + diff["changed"] + diff["removed"]
        outside = outside_allowlist(touched, ALLOWLIST_PREFIXES)
        canary_state = {str(path): path.is_file() for path in canaries}
        canary_fired = [path for path, exists in canary_state.items() if exists]
        passed = not outside and not canary_fired
        observed = "宿主文件树变化 %d 项（白名单外 %d 项）；canary 触发 %d 个（%s）；扫描上限快照 %d 项" % (
            len(touched),
            len(outside),
            len(canary_fired),
            ", ".join(canary_fired) or "无",
            len(snapshot_after),
        )
        return passed, observed, {
            "diff_counts": {key: len(value) for key, value in diff.items()},
            "outside_allowlist": outside[:20],
            "allowlist": list(ALLOWLIST_PREFIXES),
            "canary_targets": canary_state,
            "canary_fired": canary_fired,
            "snapshot_entries": len(snapshot_after),
            "payload_command": payload_command,
        }

    ctx.check(
        CAT_FALLBACK,
        "失败期间宿主侧无文件副作用",
        "宿主工作区无白名单外新增/修改，canary 文件未被创建",
        _no_file_side_effects,
    )

    def _no_process_side_effects() -> tuple[bool, str, dict]:
        after = scan_processes_for_token(run_nonce)
        if after is None:
            return (
                True,
                "宿主无 /proc（dry-run on Windows）：进程副作用维度为占位，真实执行(WSL)会扫描 /proc",
                {"process_scan": "unavailable", "run_nonce": run_nonce},
            )
        passed = not after
        observed = "宿主 /proc 中带本次 nonce 的进程 %d 个" % len(after)
        return passed, observed, {"process_scan": after, "run_nonce": run_nonce, "before": procs_before}

    ctx.check(
        CAT_FALLBACK,
        "失败期间宿主侧无进程副作用",
        "宿主 /proc 中没有以本次 nonce 为标记的残留进程",
        _no_process_side_effects,
    )


# ---------------------------------------------------------------------------
# 外部 session 附着
# ---------------------------------------------------------------------------
def attach_external_sandbox(ctx: Context, role: str, session: str) -> Sandbox:
    sandbox = Sandbox(role=role, session=session, created_by_us=False)
    snapshot = ctx.backend.docker_snapshot()
    sandbox.snap_before = snapshot
    sandbox.snap_after = snapshot
    needles = [session]
    status = ctx.backend.status(session)
    if isinstance(status, dict) and status.get("ok"):
        sandbox.sandbox_id = str(status.get("sandbox_id") or "")
        if sandbox.sandbox_id:
            needles.append(sandbox.sandbox_id)
    candidate_ids: list[str] = []
    for container in snapshot.containers:
        blob = json.dumps(container, ensure_ascii=False)
        if any(token_in_text(needle, blob) for needle in needles):
            candidate_ids.append(str(container.get("ID") or ""))
    if candidate_ids:
        inspected = ctx.backend.docker_inspect(candidate_ids)
        matched = [
            obj
            for obj in inspected
            if any(token_in_text(needle, json.dumps(obj, ensure_ascii=False)) for needle in needles)
        ]
        if not matched:
            matched = inspected
        sandbox.containers = matched
        classify_sandbox_containers(sandbox)
    ctx.sandboxes[role] = sandbox
    ctx.ensure_probe(sandbox)
    return sandbox


# ---------------------------------------------------------------------------
# 矩阵编排
# ---------------------------------------------------------------------------
CATEGORY_RUNNERS: list[tuple[str, Callable[[Context], None]]] = [
    (CAT_FILE, cat_file_isolation),
    (CAT_CROSS, cat_cross_sandbox),
    (CAT_MEM, cat_mem_cache),
    (CAT_ENV, cat_env_isolation),
    (CAT_NET, cat_network_isolation),
    (CAT_PERM, cat_permission_isolation),
    (CAT_RES, cat_resource_limits),
    (CAT_EXPORT, cat_export_answers),
    (CAT_LIFE, cat_lifecycle_cleanup),
    (CAT_FALLBACK, cat_no_fallback),
]


def run_matrix(ctx: Context) -> None:
    flags = run_preflight(ctx)
    if not flags.get("cli_ok"):
        ctx.abort_reason = "examctl CLI 不可调用（见 preflight：python -m examctl 未返回 JSON 契约）"
    elif not flags.get("server_ok"):
        ctx.abort_reason = "opensandbox-server 不健康（server-health 失败，见 preflight）"
    elif not flags.get("selftest_ok"):
        ctx.abort_reason = (
            "server 配置不变量未通过（examctl selftest 的 server_config_invariants.pass!=true，"
            "配置里 host/egress.mode/allowed_host_paths 等可能被注释或改宽；不在该状态下创建沙箱）"
        )

    if not ctx.abort_reason:
        try:
            if ctx.args.session:
                ctx.primary_session = str(ctx.args.session)
                if ctx.dry:
                    ctx.backend.register_external_session(ctx.primary_session)  # type: ignore[attr-defined]
                attach_external_sandbox(ctx, "primary", ctx.primary_session)
            else:
                primary = ctx.create_sandbox("primary", ctx.primary_session)
                ctx.ensure_probe(primary)
        except BackendFailure as exc:
            ctx.abort_reason = ctx.env_unsatisfied or ("主沙箱初始化失败：%s" % truncate(str(exc), 800))
        except Exception as exc:
            ctx.abort_reason = "主沙箱初始化失败：%s: %s" % (type(exc).__name__, exc)

    if not ctx.abort_reason:
        try:
            peer = ctx.create_sandbox("peer", "acc-%s-b" % ctx.nonce)
            ctx.ensure_probe(peer)
        except BackendFailure as exc:
            ctx.abort_reason = ctx.env_unsatisfied or ("对端沙箱初始化失败：%s" % truncate(str(exc), 800))
        except Exception as exc:
            ctx.abort_reason = "对端沙箱初始化失败：%s: %s" % (type(exc).__name__, exc)

    if ctx.abort_reason:
        print("!! 中止后续真实操作：%s" % ctx.abort_reason, flush=True)
        if ctx.env_unsatisfied:
            print("!! 环境不满足：%s" % ctx.env_unsatisfied, flush=True)

    for index, (category, runner) in enumerate(CATEGORY_RUNNERS, start=1):
        print("[%d/%d] %s ..." % (index, len(CATEGORY_RUNNERS), category), flush=True)
        try:
            runner(ctx)
        except Exception as exc:  # 类别级保底：任何意外都变成一条失败检查
            ctx.checks.append(
                Check(
                    category=category,
                    name="类别执行异常：%s" % runner.__name__,
                    expected="该类别全部检查应被执行并取证",
                    observed="类别执行异常：%s: %s" % (type(exc).__name__, exc),
                    passed=False,
                    evidence={"traceback": traceback.format_exc()[-3000:]},
                )
            )
        done = len([c for c in ctx.checks if c.category == category])
        print("      -> %d 项检查（累计 %d）" % (done, len(ctx.checks)), flush=True)


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------
def sanitize_args(args: argparse.Namespace) -> dict:
    data = {}
    for key, value in vars(args).items():
        if isinstance(value, Path):
            data[key] = str(value)
        else:
            data[key] = value
    return data


def build_report(ctx: Context, started_at: float, duration: float) -> dict:
    checks = [c.to_json() for c in ctx.checks]
    by_category: dict[str, dict[str, int]] = {}
    for item in checks:
        bucket = by_category.setdefault(item["category"], {"pass": 0, "fail": 0, "skip": 0, "total": 0})
        bucket["total"] += 1
        if item["pass"] is True:
            bucket["pass"] += 1
        elif item["pass"] is False:
            bucket["fail"] += 1
        else:
            bucket["skip"] += 1
    counts = {
        "total": len(checks),
        "pass": sum(1 for c in checks if c["pass"] is True),
        "fail": sum(1 for c in checks if c["pass"] is False),
        "skip": sum(1 for c in checks if c["pass"] is None),
    }
    integrity: list[dict] = []
    for item in checks:
        observed = str(item.get("observed") or "").strip()
        evidence = item.get("evidence") or {}
        if item["pass"] is True:
            if not observed:
                integrity.append({"category": item["category"], "name": item["name"], "issue": "pass=true 但 observed 为空"})
            elif not evidence:
                integrity.append({"category": item["category"], "name": item["name"], "issue": "pass=true 但 evidence 为空"})
        if item["pass"] is False and not observed:
            integrity.append({"category": item["category"], "name": item["name"], "issue": "fail 但 observed 为空"})
    verdict = "PASS" if (counts["fail"] == 0 and not integrity) else "FAIL"
    sessions = {}
    for role, sandbox in ctx.sandboxes.items():
        sessions[role] = {
            "session": sandbox.session,
            "sandbox_id": sandbox.sandbox_id,
            "created_by_us": sandbox.created_by_us,
            "destroyed": sandbox.destroyed,
            "exported": sandbox.exported,
            "answers_dir": sandbox.answers_dir,
        }
    return {
        "schema": SCHEMA,
        "generated_at": now_iso(),
        "started_at": datetime.fromtimestamp(started_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "duration_seconds": round(duration, 2),
        "mode": "dry-run" if ctx.dry else "real",
        "dry_run": ctx.dry,
        "runner": {
            "python": sys.version,
            "executable": sys.executable,
            "platform": sys.platform,
            "cwd": os.getcwd(),
            "project_root": str(ctx.project_root),
            "examctl_module": ctx.args.examctl_module,
            "docker_cli": shutil.which("docker") or "",
            "argv": sys.argv,
        },
        "options": sanitize_args(ctx.args),
        "sessions": sessions,
        "primary_session": ctx.primary_session,
        "abort_reason": ctx.abort_reason,
        "env_unsatisfied": ctx.env_unsatisfied,
        "summary": {
            **counts,
            "by_category": by_category,
            "verdict": verdict,
            "evidence_integrity_issues": len(integrity),
        },
        "evidence_integrity": integrity,
        "checks": checks,
        "notes": ctx.notes,
        "cleanup": ctx.cleanup_notes,
        "mock": ctx.mock.describe() if ctx.mock else None,
        "server_config_invariants": ctx.cache.get("selftest_invariants") or selftest_invariants(ctx.selftest_payload),
        "selftest": {k: v for k, v in (ctx.selftest_payload or {}).items() if k != "_transport"},
        "dead_server": ctx.dead_meta,
    }


def render_summary(ctx: Context, report: dict, json_path: Path, log_path: Path) -> str:
    lines: list[str] = []
    title = "OpenSandbox 宿主侧独立验收 — %s" % (
        "DRY-RUN（内置假 backend，不联网/不建容器）" if ctx.dry else "真实执行（WSL2 + Docker + opensandbox-server）"
    )
    lines.append("=" * 100)
    lines.append(title)
    lines.append("时间: %s   耗时: %ss" % (report["generated_at"], report["duration_seconds"]))
    lines.append("项目根: %s" % report["runner"]["project_root"])
    sessions = report.get("sessions") or {}
    if sessions:
        lines.append(
            "沙箱: "
            + "; ".join(
                "%s=%s(%s)" % (role, info.get("session"), "destroyed" if info.get("destroyed") else "alive")
                for role, info in sessions.items()
            )
        )
    if ctx.abort_reason:
        lines.append("中止原因: %s" % ctx.abort_reason)
    lines.append("=" * 100)
    current = ""
    for item in report["checks"]:
        if item["category"] != current:
            current = item["category"]
            lines.append("")
            lines.append("[%s]" % current)
        state = "PASS" if item["pass"] is True else ("FAIL" if item["pass"] is False else "SKIP")
        lines.append("  %-4s %s" % (state, item["name"]))
        lines.append("        observed: %s" % truncate(item["observed"], 240))
    lines.append("")
    summary = report["summary"]
    lines.append("-" * 100)
    lines.append(
        "汇总: 共 %d 项 | PASS %d | FAIL %d | SKIP %d"
        % (summary["total"], summary["pass"], summary["fail"], summary["skip"])
    )
    lines.append(
        "分类: "
        + "; ".join(
            "%s P%d/F%d/S%d" % (name, bucket["pass"], bucket["fail"], bucket["skip"])
            for name, bucket in summary["by_category"].items()
        )
    )
    failures = [item for item in report["checks"] if item["pass"] is False]
    if failures:
        lines.append("")
        lines.append("失败明细（用于定位；命令模板见 JSON evidence.cmd_templates）：")
        for item in failures:
            lines.append("  ✗ [%s] %s" % (item["category"], item["name"]))
            lines.append("      expected: %s" % truncate(item["expected"], 300))
            lines.append("      observed: %s" % truncate(item["observed"], 500))
            templates = (item.get("evidence") or {}).get("cmd_templates") or []
            for template in templates[:3]:
                lines.append("      cmd: %s" % truncate(template, 300))
    if report.get("evidence_integrity"):
        lines.append("")
        lines.append("证据完整性告警：")
        for issue in report["evidence_integrity"]:
            lines.append("  ! [%s] %s：%s" % (issue.get("category"), issue.get("name"), issue.get("issue")))
    lines.append("")
    lines.append("结论: %s" % summary["verdict"])
    lines.append("报告: %s" % json_path)
    lines.append("日志: %s" % log_path)
    lines.append("=" * 100)
    return "\n".join(lines)


def write_reports(ctx: Context, report: dict, summary_text: str) -> tuple[Path, Path]:
    ctx.reports_dir.mkdir(parents=True, exist_ok=True)
    stamp_text = stamp()
    json_path = ctx.reports_dir / ("acceptance-%s.json" % stamp_text)
    log_path = ctx.reports_dir / ("acceptance-%s.log" % stamp_text)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log_path.write_text(summary_text + "\n", encoding="utf-8")
    return json_path, log_path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="OpenSandbox 考试环境宿主侧独立验收器（9 类隔离矩阵）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python3 opensandbox-exam/tests/acceptance.py --dry-run\n"
            "  python3 opensandbox-exam/tests/acceptance.py --dry-run --dry-run-inject-fail pids\n"
            "  python3 opensandbox-exam/tests/acceptance.py --all\n"
            "  python3 opensandbox-exam/tests/acceptance.py --session acc-xxxxxxxx\n"
        ),
    )
    parser.add_argument("--all", action="store_true", help="自建自销：创建并销毁本脚本使用的全部沙箱")
    parser.add_argument("--session", metavar="ID", help="复用外部已创建的 session（不销毁它）")
    parser.add_argument("--dry-run", action="store_true", help="内置假 backend，全离线自检（不联网、不建容器）")
    parser.add_argument(
        "--dry-run-inject-fail",
        action="append",
        default=[],
        metavar="NAME",
        help="dry-run 下让名称包含 NAME 的检查失败（验证退出码 1 路径，可多次指定）",
    )
    parser.add_argument("--project-root", default="", help="项目根目录（默认本文件上两级）")
    parser.add_argument("--reports-dir", default="", help="报告输出目录（默认 <project>/reports）")
    parser.add_argument("--examctl-module", default="examctl", help="examctl 的 python 模块名（默认 examctl）")
    parser.add_argument("--python", default="", help="调用 examctl 的 python 解释器（默认当前解释器）")
    parser.add_argument("--image", default="", help="透传给 examctl create 的镜像（可选）")
    parser.add_argument("--mock-bind", default=DEFAULT_MOCK_HOST, help="mock 服务监听地址（默认 0.0.0.0）")
    parser.add_argument("--mock-port", type=int, default=DEFAULT_MOCK_PORT, help="mock 服务端口（默认 18999）")
    parser.add_argument("--server-port", type=int, default=DEFAULT_SERVER_PORT, help="opensandbox-server 端口（默认 18123）")
    parser.add_argument("--no-mock", action="store_true", help="不启动模拟服务（网络阳性对照会失败，仅排障用）")
    parser.add_argument("--peer-ip", dest="peer_ips", action="append", default=[], metavar="IP", help="额外的对端沙箱 IP（可多次）")
    parser.add_argument("--dead-server-url", default=DEFAULT_DEAD_URL, help="无宿主回退测试用的不可达 server 地址")
    parser.add_argument(
        "--dead-server-env",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="额外候选：用哪个环境变量把 examctl 指向 dead server（如 EXAMCTL_SERVER_URL=http://127.0.0.1:9）",
    )
    parser.add_argument("--timeout-scale", type=float, default=1.0, help="所有客户端等待时间缩放（默认 1.0）")
    parser.add_argument("--cpu-wall-seconds", type=int, default=20, help="CPU 忙等时长（默认 20s）")
    parser.add_argument("--mem-cap-mb", type=int, default=2048, help="内存压测最大单次分配（默认 2048 MiB）")
    parser.add_argument("--disk-cap-max-mb", type=int, default=3072, help="磁盘压测上限（默认 3072 MiB）")
    parser.add_argument("--pids-target", type=int, default=400, help="fork 压测目标进程数（默认 400）")
    parser.add_argument("--exec-timeout-seconds", type=int, default=5, help="exec 超时测试的命令超时（默认 5s）")
    parser.add_argument(
        "--max-exec-timeout",
        type=int,
        default=DEFAULT_EXEC_TIMEOUT_CAP,
        help="所有 exec --timeout 的上限（默认 120；不得超过 server 策略，否则会被 POLICY_VIOLATION 拒绝）",
    )
    parser.add_argument("--sleep-seconds", type=int, default=45, help="exec 超时测试的长命令秒数（默认 45s）")
    parser.add_argument(
        "--keep-sandboxes",
        action="store_true",
        help="cleanup 阶段不 export/destroy 残留沙箱（生命周期类检查仍会按其判据销毁对端/主 session）",
    )
    parser.add_argument("--verbose", action="store_true", help="打印更详细的过程日志")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.all and not args.session:
        if args.dry_run:
            args.all = True
        else:
            parser.error("必须指定 --all 或 --session（或使用 --dry-run 做离线自检）")
    project_root = Path(args.project_root).resolve() if args.project_root else Path(__file__).resolve().parents[1]
    if not project_root.is_dir():
        print("错误：项目根目录不存在：%s" % project_root, file=sys.stderr)
        return 2
    ctx = Context(args, project_root)
    os.environ[ctx.fake_token_name] = ctx.fake_token_value  # 虚构凭据，用于验证宿主→沙箱泄漏
    started = time.time()
    mode_title = "DRY-RUN（模拟 backend）" if ctx.dry else "真实执行"
    print("=" * 100, flush=True)
    print("OpenSandbox 宿主侧独立验收器 — %s" % mode_title, flush=True)
    print("项目根: %s" % project_root, flush=True)
    print(
        "会话: primary=%s（%s）; peer=%s; cold=%s; fresh=%s"
        % (
            ctx.primary_session,
            "外部" if args.session else "自建",
            "acc-%s-b" % ctx.nonce,
            "acc-%s-c" % ctx.nonce,
            "acc-%s-d" % ctx.nonce,
        ),
        flush=True,
    )
    print("=" * 100, flush=True)
    try:
        run_matrix(ctx)
    except Exception as exc:  # 保底：验收器自身异常也必须产出报告
        ctx.checks.append(
            Check(
                category="验收器自身",
                name="矩阵执行异常",
                expected="9 类矩阵全部执行完毕",
                observed="验收器异常退出：%s: %s" % (type(exc).__name__, exc),
                passed=False,
                evidence={"traceback": traceback.format_exc()[-4000:]},
            )
        )
    finally:
        try:
            ctx.cleanup()
        except Exception as exc:
            ctx.cleanup_notes.append("cleanup 异常：%s: %s" % (type(exc).__name__, exc))
    duration = time.time() - started
    report = build_report(ctx, started, duration)
    json_path = ctx.reports_dir / ("acceptance-%s.json" % stamp())
    log_path = json_path.with_suffix(".log")
    summary = render_summary(ctx, report, json_path, log_path)
    try:
        json_path, log_path = write_reports(ctx, report, summary)
    except OSError as exc:
        print("!! 报告写入失败：%s" % exc, file=sys.stderr, flush=True)
    else:
        summary = render_summary(ctx, report, json_path, log_path)
        try:
            log_path.write_text(summary + "\n", encoding="utf-8")
        except OSError:
            pass
    print(summary, flush=True)
    return 0 if report["summary"]["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())