#!/usr/bin/env python3
"""Archive exam evidence through an explicit file whitelist.

Never archives a DSH_HOME, browser profile, credential file, .env file, cache,
or directory tree. Text is redacted before it is written and scanned again; a
remaining high-confidence secret shape fails the archive closed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from security_redact import redact
from security_scan import scan_bytes

SESSION_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,40}$")
DENIED_PARTS = {
    ".credentials.yaml", ".env", "dsh-home", "browser-profile", "node_modules",
    "cache", "cookies", "history", "storages", ".ssh",
}
HIGH_CONFIDENCE_RULES = {
    "private_key", "openai_like", "google_api_key", "aws_access_key",
    "github_token", "slack_token", "stripe_like", "jwt_like", "bearer_token",
    "basic_auth_url", "secret_assignment", "sensitive_header",
}


def whitelist(session: str) -> list[str]:
    return [
        f"answers/{session}/submission.json",
        f"answers/{session}/submission.sha256",
        f"answers/{session}/manifest.json",
        f"state/sessions/{session}.json",
        f"reports/proctor-flags-{session}.jsonl",
        f"reports/proctor-{session}.jsonl",
        f"state/logs/candidate-{session}.out.log",
        f"state/logs/candidate-{session}.err.log",
        f"state/logs/candidate-{session}.batch.out.log",
        f"state/logs/candidate-{session}.batch.err.log",
        f"state/logs/browser-{session}.out.log",
        f"state/logs/browser-{session}.err.log",
        f"state/logs/monitor-{session}.out.log",
        f"state/logs/monitor-{session}.err.log",
    ]


def _safe_source(project: Path, relative: str) -> Path:
    source = (project / relative).resolve()
    try:
        source.relative_to(project.resolve())
    except ValueError as exc:
        raise RuntimeError(f"source escapes project: {relative}") from exc
    return source


def _filtered_audit(text: str, session: str) -> str:
    pattern = re.compile(r'"session"\s*:\s*"' + re.escape(session) + r'"')
    lines = [line for line in text.splitlines() if pattern.search(line)]
    return "\n".join(lines) + ("\n" if lines else "")


def _authoritative_files(project: Path, session: str) -> tuple[dict, list[dict]]:
    """Return every frozen file named by the sealed manifest.

    Authoritative answer bytes are copied byte-for-byte. If they contain a
    secret shape, archiving fails closed instead of silently changing the
    artifact and breaking its recorded submission hash.
    """

    base = f"answers/{session}"
    manifest_path = project / base / "submission.json"
    if not manifest_path.is_file():
        return {}, []
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {}, [{"path": f"{base}/submission.json", "reason": f"invalid_submission_manifest:{type(exc).__name__}"}]
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        return {}, [{"path": f"{base}/submission.json", "reason": "invalid_file_list"}]
    entries, errors, seen = {}, [], set()
    if manifest.get("session_id",session) != session or manifest.get("file_count",len(manifest["files"])) != len(manifest["files"]):
        errors.append({"path":f"{base}/submission.json","reason":"manifest_mismatch"})
    for item in manifest["files"]:
        rel = item.get("relative_path",item.get("path")) if isinstance(item,dict) else None
        if (not isinstance(rel,str) or not rel or "\\" in rel or ":" in rel or "\0" in rel
                or any(part in ("",".","..") or part.endswith((" ",".")) for part in rel.split("/"))
                or item.get("path",rel)!=rel or rel.casefold() in seen):
            errors.append({"path": f"{base}/submission.json", "reason": "invalid_frozen_path"})
            continue
        seen.add(rel.casefold())
        entries[f"{base}/frozen/{rel}"] = item
    return entries, errors


def archive(*, project: Path, session: str, destination: Path) -> dict:
    if not SESSION_RE.fullmatch(session):
        raise RuntimeError("invalid session id")
    project = project.resolve()
    destination = destination.resolve()
    prepared: list[dict] = []
    skipped: list[dict] = []
    errors: list[dict] = []

    audit_relative = "state/audit.jsonl"
    audit_source = _safe_source(project, audit_relative)
    candidates = whitelist(session)
    authoritative, manifest_errors = _authoritative_files(project, session)
    errors.extend(manifest_errors)
    candidates.extend(authoritative)
    if audit_source.is_file():
        candidates.append(audit_relative)

    for relative in dict.fromkeys(candidates):
        source = _safe_source(project, relative)
        if relative in authoritative and source != project / relative:
            errors.append({"path": relative, "reason": "redirected_frozen_file"})
            continue
        if not source.is_file():
            if relative in authoritative:
                errors.append({"path": relative, "reason": "missing_frozen_file"})
                continue
            skipped.append({"path": relative, "reason": "missing"})
            continue
        if any(part.lower() in DENIED_PARTS for part in source.relative_to(project).parts):
            errors.append({"path": relative, "reason": "denied_path_component"})
            continue
        try:
            raw = source.read_bytes()
            if relative in authoritative:
                entry = authoritative[relative]
                if entry.get("size") != len(raw) or entry.get("sha256") != hashlib.sha256(raw).hexdigest():
                    errors.append({"path": relative, "reason": "frozen_file_mismatch"})
                    continue
            authoritative_copy = (
                relative in {f"answers/{session}/submission.json", f"answers/{session}/submission.sha256"}
                or relative.startswith(f"answers/{session}/frozen/")
            )
            if authoritative_copy:
                safe = raw
            else:
                text = raw.decode("utf-8", "replace")
                if relative == audit_relative:
                    text = _filtered_audit(text, session)
                safe = redact(text.encode("utf-8"))
            counts, lines, _length = scan_bytes(safe, include_entropy=False)
            blocking = sorted(HIGH_CONFIDENCE_RULES.intersection(counts))
            if blocking:
                reason = "authoritative_secret_shape" if authoritative_copy else "unredacted_secret_shape"
                errors.append({"path": relative, "reason": reason, "rules": blocking, "lines": lines})
                continue
            output_rel = f"{session}/{relative}"
            prepared.append({
                "source": relative,
                "destination": output_rel,
                "bytes": len(safe),
                "sha256": hashlib.sha256(safe).hexdigest(),
                "redacted": not authoritative_copy,
                "authoritative": authoritative_copy,
                "data": safe,
            })
        except OSError as exc:
            errors.append({"path": relative, "reason": f"read_error:{type(exc).__name__}"})

    manifest = {
        "schema": 1,
        "session": session,
        "created_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "project": str(project),
        "policy": {
            "mode": "file-whitelist",
            "archives_full_dsh_home": False,
            "archives_browser_profile": False,
            "authoritative_bytes_preserved": True,
            "emits_secret_values": False,
            "denied_parts": sorted(DENIED_PARTS),
        },
        "files": [{key: value for key, value in item.items() if key != "data"} for item in prepared],
        "skipped": skipped,
        "errors": errors,
        "ok": not errors,
    }

    destination.mkdir(parents=True, exist_ok=True)
    if not errors:
        for item in prepared:
            target = destination / item["destination"]
            target.parent.mkdir(parents=True, exist_ok=True)
            temp_name = None
            try:
                with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".archive-", delete=False) as handle:
                    temp_name = handle.name
                    handle.write(item["data"])
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_name, target)
                temp_name = None
            finally:
                if temp_name is not None:
                    try:
                        Path(temp_name).unlink()
                    except OSError:
                        pass
    manifest_path = destination / f"{session}-archive-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Archive whitelisted, redacted exam evidence")
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--dest", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        manifest = archive(project=args.project, session=args.session, destination=args.dest)
    except (RuntimeError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc), "emits_secret_values": False}, ensure_ascii=False))
        return 2
    print(json.dumps({
        "ok": manifest["ok"],
        "session": manifest["session"],
        "files": len(manifest["files"]),
        "skipped": len(manifest["skipped"]),
        "errors": manifest["errors"],
        "manifest": str(args.dest / f"{args.session}-archive-manifest.json"),
        "emits_secret_values": False,
    }, ensure_ascii=False, sort_keys=True))
    return 0 if manifest["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
