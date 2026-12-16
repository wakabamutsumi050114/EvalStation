"""Backend abstraction.

`SandboxBackend` is the only surface the exam layer is allowed to touch. The
protocol intentionally has no "run on host" member, so a missing/failed sandbox
cannot be papered over by executing locally.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class CreateSpec:
    """Everything needed to create one exam sandbox, already policy-approved."""

    session_id: str
    image: str
    resource: dict[str, str]
    timeout_seconds: int
    env: dict[str, str] = field(default_factory=dict)
    metadata: dict[str, str] = field(default_factory=dict)
    # Directories the sandbox must have before any command runs. Created by the
    # pre_start lifecycle hook (execd rejects a cwd that does not exist).
    workspace_root: str = "/workspace"
    task_dir: str = "/workspace/task"
    # Network policy is always default-deny; only explicitly approved hosts may
    # appear, and only from the signed-off policy file.
    approved_hosts: tuple[str, ...] = ()


@dataclass
class ExecResult:
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


@dataclass
class SandboxState:
    sandbox_id: str
    state: str
    expires_at: str | None
    created_at: str | None
    image: str | None
    metadata: dict[str, str] = field(default_factory=dict)
    # Directories the sandbox must have before any command runs. Created by the
    # pre_start lifecycle hook (execd rejects a cwd that does not exist).
    workspace_root: str = "/workspace"
    task_dir: str = "/workspace/task"


@dataclass
class FileEntry:
    path: str
    entry_type: str | None
    size: int


@runtime_checkable
class SandboxBackend(Protocol):
    def health(self) -> dict: ...

    def create(self, spec: CreateSpec) -> str: ...

    def connect(self, sandbox_id: str) -> "LiveSandbox": ...

    def state(self, sandbox_id: str) -> SandboxState: ...

    def destroy(self, sandbox_id: str) -> None: ...

    def list_managed(self) -> list[SandboxState]: ...


@runtime_checkable
class LiveSandbox(Protocol):
    def exec(
        self,
        argv: list[str],
        *,
        cwd: str | None,
        timeout_seconds: int,
        env: dict[str, str] | None = None,
    ) -> ExecResult: ...

    def put_file(self, dest: str, data: bytes, *, mode: int = 644) -> None: ...

    def get_file(self, src: str) -> bytes: ...

    def list_dir(self, path: str) -> list[FileEntry]: ...

    def metrics(self) -> dict: ...

    def close(self) -> None: ...