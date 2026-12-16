"""Exam policy: loading plus the hard invariants that make a sandbox safe.

Everything here is fail-closed. If a value is missing, malformed, or wider than
the compiled-in caps, loading raises PolicyViolation. There is deliberately no
"lenient mode".
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .errors import InvalidRequest, PolicyViolation

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_POLICY_PATH = _PROJECT_ROOT / "config" / "exam-policy.json"

SESSION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,40}$")
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SECRET_KEY_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)", re.IGNORECASE)
ABS_PATH_RE = re.compile(r"^/[^\x00]*$")

# Compiled-in ceilings. A policy file may ask for less, never more.
HARD_CAPS = {
    "cpu": 4.0,
    "memory_gib": 8.0,
    "disk_gib": 20.0,
    "timeout_seconds": 14400,
    "exec_timeout_seconds": 600,
    "max_exec_calls": 5000,
    "max_exec_seconds_total": 7200.0,
    "max_upload_bytes": 268435456,
    "max_export_files": 5000,
}

_UNIT = {
    "": ("", 1.0),
    "k": ("", 1e3),
    "m": ("", 1e6),
    "g": ("", 1e9),
    "t": ("", 1e12),
    "ki": ("", 1024.0),
    "mi": ("", 1024.0**2),
    "gi": ("", 1024.0**3),
    "ti": ("", 1024.0**4),
}


def parse_quantity(value: str | int | float, field: str) -> float:
    """Parse a Docker/Kubernetes-ish quantity into a float in base units.

    Accepts ``1``, ``1.5``, ``512Mi``, ``2Gi``, ``10G``. Raises PolicyViolation
    on anything else - guessing here would silently weaken a limit.
    """
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        raise PolicyViolation(f"{field}: quantity must be a non-empty string")
    text = value.strip()
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]*)", text)
    if not m:
        raise PolicyViolation(f"{field}: cannot parse quantity {value!r}")
    number = float(m.group(1))
    unit = m.group(2).lower()
    if unit not in _UNIT:
        raise PolicyViolation(f"{field}: unknown unit {m.group(2)!r} in {value!r}")
    return number * _UNIT[unit][1]


@dataclass(frozen=True)
class Limits:
    cpu: str
    memory: str
    disk: str

    def as_resource_dict(self) -> dict[str, str]:
        return {"cpu": self.cpu, "memory": self.memory, "disk": self.disk}

    @property
    def cpu_cores(self) -> float:
        return parse_quantity(self.cpu, "limits.cpu")

    @property
    def memory_gib(self) -> float:
        return parse_quantity(self.memory, "limits.memory") / 1024.0**3

    @property
    def disk_gib(self) -> float:
        return parse_quantity(self.disk, "limits.disk") / 1024.0**3


@dataclass(frozen=True)
class ExamPolicy:
    version: int
    image: str
    workspace_root: str
    task_dir: str
    limits: Limits
    timeout_seconds: int
    exec_timeout_seconds: int
    max_exec_calls: int
    max_exec_seconds_total: float
    max_upload_bytes: int
    max_export_files: int
    env_allowlist: tuple[str, ...]
    approved_hosts: tuple[str, ...]
    host_roots: dict[str, str]
    log_full_argv: bool
    raw: dict

    # ---------------------------------------------------------------- loading
    @classmethod
    def load(cls, path: str | Path | None = None) -> "ExamPolicy":
        p = Path(path) if path else DEFAULT_POLICY_PATH
        if not p.is_file():
            raise PolicyViolation(f"policy file not found: {p}")
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise PolicyViolation(f"policy file is not valid JSON: {exc}") from exc

        sandbox = raw.get("sandbox") or {}
        limits_raw = sandbox.get("limits") or {}
        network = raw.get("network") or {}
        try:
            policy = cls(
                version=int(raw.get("policy_version", 0)),
                image=str(raw.get("image", "")),
                workspace_root=str(sandbox.get("workspace_root", "")),
                task_dir=str(sandbox.get("task_dir", "")),
                limits=Limits(
                    cpu=str(limits_raw.get("cpu", "")),
                    memory=str(limits_raw.get("memory", "")),
                    disk=str(limits_raw.get("disk", "")),
                ),
                timeout_seconds=int(sandbox.get("timeout_seconds", 0)),
                exec_timeout_seconds=int(sandbox.get("exec_timeout_seconds", 0)),
                max_exec_calls=int(sandbox.get("max_exec_calls", 0)),
                max_exec_seconds_total=float(sandbox.get("max_exec_seconds_total", 0)),
                max_upload_bytes=int(sandbox.get("max_upload_bytes", 0)),
                max_export_files=int(sandbox.get("max_export_files", 0)),
                env_allowlist=tuple(sandbox.get("env_allowlist") or ()),
                approved_hosts=tuple(network.get("approved_hosts") or ()),
                host_roots=dict(raw.get("host_roots") or {}),
                log_full_argv=bool(raw.get("log_full_argv", False)),
                raw=raw,
            )
        except (TypeError, ValueError) as exc:
            raise PolicyViolation(f"policy file has wrong types: {exc}") from exc
        policy.validate()
        return policy

    # ------------------------------------------------------------ invariants
    def validate(self) -> None:
        if self.version < 1:
            raise PolicyViolation("policy_version must be >= 1")
        if not self.image or not isinstance(self.image, str):
            raise PolicyViolation("image must be a non-empty reference")
        if self.image.strip().lower().endswith(":latest"):
            raise PolicyViolation("image must be pinned to a specific tag, not ':latest'")

        for name, value in (
            ("workspace_root", self.workspace_root),
            ("task_dir", self.task_dir),
        ):
            if not ABS_PATH_RE.match(value):
                raise PolicyViolation(f"{name} must be an absolute POSIX path, got {value!r}")
        if not self.task_dir.startswith(self.workspace_root.rstrip("/") + "/"):
            raise PolicyViolation("task_dir must live under workspace_root")

        parsed = {
            "cpu": self.limits.cpu_cores,
            "memory_gib": self.limits.memory_gib,
            "disk_gib": self.limits.disk_gib,
            "timeout_seconds": float(self.timeout_seconds),
            "exec_timeout_seconds": float(self.exec_timeout_seconds),
            "max_exec_calls": float(self.max_exec_calls),
            "max_exec_seconds_total": float(self.max_exec_seconds_total),
            "max_upload_bytes": float(self.max_upload_bytes),
            "max_export_files": float(self.max_export_files),
        }
        for key, cap in HARD_CAPS.items():
            value = parsed[key]
            if value <= 0:
                raise PolicyViolation(f"limits.{key} must be > 0")
            if value > cap:
                raise PolicyViolation(
                    f"limits.{key}={value} exceeds the compiled-in cap {cap}"
                )

        # Network: default deny is mandatory. An allow list may only come from
        # an explicitly approved connection, and DNS names are not trusted to
        # be the whole control (see docs/01, requirement 8).
        network = self.raw.get("network") or {}
        if str(network.get("default_action", "")).lower() != "deny":
            raise PolicyViolation(
                "network.default_action must be 'deny' "
                "(a sandbox without default-deny is not an exam sandbox)"
            )
        for host in self.approved_hosts:
            if not isinstance(host, str) or not host.strip():
                raise PolicyViolation("network.approved_hosts entries must be non-empty strings")

        # Env: nothing secret-looking may be forwarded into a sandbox.
        for key in self.env_allowlist:
            if not ENV_KEY_RE.match(key):
                raise PolicyViolation(f"env_allowlist entry is not a valid env name: {key!r}")
            if SECRET_KEY_RE.search(key):
                raise PolicyViolation(
                    f"env_allowlist must not contain secret-looking key: {key!r}"
                )

        if self.raw.get("allow_host_mounts"):
            raise PolicyViolation(
                "allow_host_mounts must be false: exam sandboxes receive files "
                "through the SDK, never through host bind mounts"
            )

    # ---------------------------------------------------------------- helpers
    def check_session_id(self, session_id: str) -> str:
        if not isinstance(session_id, str) or not SESSION_ID_RE.match(session_id):
            raise InvalidRequest(
                "session id must match ^[a-z0-9][a-z0-9-]{2,40}$ "
                f"(got {session_id!r})"
            )
        return session_id

    def check_sandbox_path(self, path: str) -> str:
        if not isinstance(path, str) or not ABS_PATH_RE.match(path):
            raise InvalidRequest(f"sandbox path must be absolute POSIX, got {path!r}")
        if ".." in path.split("/"):
            raise InvalidRequest(f"sandbox path must not contain '..': {path!r}")
        return path

    def check_answer_path(self, path: str) -> str:
        self.check_sandbox_path(path)
        root = self.workspace_root.rstrip("/")
        if path != root and not path.startswith(root + "/"):
            raise PolicyViolation(
                f"only paths under {root} may be downloaded from a sandbox (got {path!r})"
            )
        return path

    def build_env(self, requested: dict[str, str] | None) -> dict[str, str]:
        """Return the env actually injected; refuses anything not allowlisted."""
        if not requested:
            return {}
        unknown = sorted(set(requested) - set(self.env_allowlist))
        if unknown:
            raise PolicyViolation(
                "environment keys not allowlisted by the exam policy: " + ", ".join(unknown)
            )
        for key, value in requested.items():
            if not isinstance(value, str):
                raise PolicyViolation(f"env {key} must be a string")
            if SECRET_KEY_RE.search(key):
                raise PolicyViolation(f"env {key} looks like a credential and is refused")
        return dict(requested)

    def refuse_mounts(self, volumes) -> None:
        if volumes:
            raise PolicyViolation(
                "host/volume mounts are forbidden for exam sandboxes; "
                "transfer files with `examctl put`/`import` instead"
            )

    # ------------------------------------------------------ host-path fencing
    def check_host_path(
        self,
        path: str | Path,
        kind: str,
        project_root: Path,
        *,
        answers_root: Path | None = None,
    ) -> Path:
        """Fence a host-side path to one of the configured exchange roots.

        Without this, `examctl put --src` / `import --package` / `get --dest`
        would be a general-purpose host read/write primitive, which a candidate
        who can invoke examctl could turn into host code execution.

        ``answers_root`` overrides the answers root only (test runtimes use it);
        the path is still fenced, just against that explicit directory.
        """
        if kind not in ("packages", "answers", "exchange"):
            raise PolicyViolation(f"unknown host-path kind {kind!r}")
        configured = self.host_roots.get(kind)
        if not configured:
            raise PolicyViolation(
                f"policy has no host_roots.{kind}; refusing unbounded host path access"
            )
        if kind == "answers" and answers_root is not None:
            root = Path(answers_root).resolve()
        else:
            root = (Path(project_root) / configured).resolve()
        candidate = Path(path).expanduser()
        try:
            resolved = candidate.resolve()
        except OSError as exc:
            raise InvalidRequest(f"cannot resolve host path {path!r}: {exc}") from exc
        if resolved != root and root not in resolved.parents:
            raise PolicyViolation(
                f"host path {resolved} is outside the allowed {kind} root {root}; "
                "examctl does not read or write host files outside these roots"
            )
        return resolved

    def is_under_workspace(self, path: str) -> bool:
        root = self.workspace_root.rstrip("/")
        return path == root or path.startswith(root + "/")