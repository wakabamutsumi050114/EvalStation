"""Small, dependency-free helpers shared by RC4 product commands."""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Iterator

from .errors import AlreadyRunning, InvalidConfig

SESSION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,40}$")
SECRET_NAME_RE = re.compile(r"(API[_-]?KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)", re.IGNORECASE)


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def parse_time(value: str | dt.datetime | None = None) -> dt.datetime:
    if value is None:
        return dt.datetime.now(dt.timezone.utc)
    if isinstance(value, dt.datetime):
        parsed = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = dt.datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def atomic_write_text(path: Path, text: str, *, mode: int | None = None) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".rc4-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None and os.name != "nt":
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def atomic_write_json(path: Path, document: dict, *, mode: int | None = None) -> None:
    atomic_write_text(path, json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n", mode=mode)


def read_json(path: Path, *, default=None):
    path = Path(path)
    if not path.is_file():
        if default is not None:
            return default
        raise FileNotFoundError(path)
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise InvalidConfig(
            f"JSON file is invalid: {path}",
            detail={"path": str(path), "line": exc.lineno, "column": exc.colno},
            remedy="Fix the JSON syntax or regenerate the file with `examctl plan`.",
        ) from exc


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_sha256(document: dict) -> str:
    body = {k: v for k, v in document.items() if k not in {"submission_id", "submission_sha256"}}
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_session_id(session_id: str) -> str:
    if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
        raise InvalidConfig(
            "session id must match ^[a-z0-9][a-z0-9-]{2,40}$",
            detail={"session_id": session_id},
            remedy="Use 3-41 lowercase letters, digits, or hyphens, starting with a letter or digit.",
        )
    return session_id


def reject_secret_values(value, *, path: str = "config") -> None:
    """Reject accidental secret literals in shareable exam plans.

    Credential *reference names* are allowed; credential values are not. This is
    deliberately stricter than a generic secret scanner for config files.
    """

    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            if SECRET_NAME_RE.search(str(key)) and child not in (None, "", []):
                # Reference names are identifiers, never values. Accept only the
                # explicit ref fields used by the plan schema.
                if str(key) not in {"credential_ref", "proctor_credential_ref"}:
                    raise InvalidConfig(
                        f"secret-looking field is not allowed in an exam plan: {child_path}",
                        remedy="Store credentials in DSH_HOME and put only the reference name in credential_ref.",
                    )
            reject_secret_values(child, path=child_path)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            reject_secret_values(child, path=f"{path}[{index}]")
    elif isinstance(value, str):
        # Obvious provider-key shapes are never valid plan values.
        if re.search(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b", value):
            raise InvalidConfig(
                f"credential literal detected at {path}",
                remedy="Remove the literal and reference a provisioned credential by name.",
            )


@contextlib.contextmanager
def exclusive_lock(path: Path, *, owner: str) -> Iterator[None]:
    """Cross-process O_EXCL lock for duplicate-run prevention."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        try:
            previous = path.read_text(encoding="utf-8").strip()
        except OSError:
            previous = ""
        raise AlreadyRunning(
            f"operation is already running or left a stale lock: {path}",
            detail={"lock": str(path), "owner": owner, "previous": previous},
            remedy="Run `examctl status` first. If no process is active, use `examctl recover --clear-stale-lock`.",
        ) from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"owner": owner, "pid": os.getpid(), "created_at": utcnow()}) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()


def redact_url(url: str) -> str:
    return re.sub(r"([?&]token=)[^&\s]+", r"\1***", str(url))
