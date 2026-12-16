"""Host-side session store (JSON files, one per exam session).

This state lives exclusively on the trusted side (WSL2 control plane). Nothing
in here is ever copied into a sandbox.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .errors import InvalidRequest, SessionNotFound

STATE_SCHEMA = 1


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class SessionStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.sessions = self.root / "sessions"
        self.sessions.mkdir(parents=True, exist_ok=True)

    def path_for(self, session_id: str) -> Path:
        return self.sessions / f"{session_id}.json"

    def save(self, record: dict) -> None:
        record = dict(record)
        record["schema"] = STATE_SCHEMA
        record["updated_at"] = utcnow()
        _atomic_write(self.path_for(record["session_id"]), json.dumps(record, ensure_ascii=False, indent=2))

    def load(self, session_id: str) -> dict:
        path = self.path_for(session_id)
        if not path.is_file():
            raise SessionNotFound(f"no exam session named {session_id!r} on this host")
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise InvalidRequest(f"session record {path} is corrupt: {exc}") from exc

    def try_load(self, session_id: str) -> dict | None:
        try:
            return self.load(session_id)
        except SessionNotFound:
            return None
        # InvalidRequest (for example corrupt JSON) deliberately propagates:
        # treating a damaged record as absent could orphan a live sandbox.

    def list(self) -> list[dict]:
        out = []
        for path in sorted(self.sessions.glob("*.json")):
            try:
                out.append(json.loads(path.read_text(encoding="utf-8")))
            except (json.JSONDecodeError, OSError):
                continue
        return out

    def delete(self, session_id: str) -> None:
        path = self.path_for(session_id)
        if path.is_file():
            path.unlink()


class AuditLog:
    """Append-only JSONL of every privileged action taken by examctl."""

    def __init__(self, root: Path) -> None:
        self.path = Path(root) / "audit.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def event(self, action: str, *, session_id: str | None = None, ok: bool = True, **fields) -> None:
        record = {
            "ts": utcnow(),
            "action": action,
            "session": session_id,
            "ok": bool(ok),
        }
        record.update({k: v for k, v in fields.items() if v is not None})
        line = json.dumps(record, ensure_ascii=False, default=str)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()