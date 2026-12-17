#!/usr/bin/env python3
"""Build a source release ZIP through a whitelist and secret gate."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys
import tempfile
import zipfile

from security_scan import scan_bytes

INCLUDE_FILES = {
    "启动考试.cmd", "LICENSE", "LICENSE.md", "LICENSE.txt", "NOTICE", "NOTICE.txt", "Prepare-ARC.cmd", "CHANGELOG.md",
    "验收说明.md", "RELEASE-CHECKLIST.md", "Try-Offline.cmd", "Start-API.cmd", "Manage-Keys.cmd", "Check-API.cmd", "Start-EvalStation.cmd", "Check-EvalStation.cmd", "Setup-EvalStation.cmd", "Start-Here.html", "THIRD-PARTY.md", ".gitattributes",
    "AGENTS.md", "README.md", "README.zh-CN.md", "MIGRATION.md", "SECURITY.md", ".gitignore", ".env.example",
}
INCLUDE_DIRS = {
    "config", "docs", "exam-gateway", "exam-profile", "proctor-gateway",
    "proctor-profile", "scripts", "src", "tests", "packages",
}
EXCLUDE_TOP_LEVEL = {
    "answer-keys", "answers", "dist", "exchange", "raw", "reports", "state",
    "state-test", "tmp", "wheels", "wheels-linux", ".venv", ".git",
}
EXCLUDE_PARTS = {
    ".runtime", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".venv", ".git", "dsh-home", "browser-profile", "cache", "cookies", "history",
}
# Explicitly shipped fixtures only. Other exams require a separate release decision.
RELEASE_PAPERS = {
    "ARC-AGI-2-PUBLIC", "ARC-AGI-2-SMOKE-5", "MIDNIGHT-01",
    "demo-task-2026", "proctor-run-2026", "quick-submit-smoke-01",
}
PRIVATE_PARTS = EXCLUDE_TOP_LEVEL | EXCLUDE_PARTS | {"default", "frozen", ".idea", ".vscode"}
MAX_RELEASE_BYTES = 64 * 1024 * 1024
EXCLUDE_SUFFIXES = {
    ".dpapi", ".jsonl", ".zstd", ".pyc", ".pyo", ".log", ".pid", ".key", ".pem", ".zip", ".whl", ".tar",
    ".gz", ".7z", ".rar", ".har", ".dmp", ".db", ".pfx", ".p12", ".kdbx", ".bak", ".exe", ".dll",
}
DENIED_NAMES = {".env", ".credentials.yaml", "server.env"}
PROVIDER_RULES = {
    "private_key", "openai_like", "google_api_key", "aws_access_key",
    "github_token", "slack_token", "stripe_like", "jwt_like", "bearer_token",
    "basic_auth_url",
}
SENSITIVE_TEXT_SUFFIXES = {".env", ".yaml", ".yml", ".json", ".toml", ".ini", ".log", ".txt", ".md"}
SYNTHETIC_TEST = re.compile(rb"sk-test-RC[34][A-Za-z0-9_-]+")


def allowed_path(rel: Path) -> bool:
    parts = rel.parts
    if not parts or rel.is_absolute():
        return False
    if any(
        part in {".", ".."}
        or part.endswith((".", " "))
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', part)
        for part in parts
    ):
        return False
    # Windows reserved device names must be rejected on POSIX builders too.
    if any(PureWindowsPath(part).is_reserved() for part in parts):
        return False
    if len(parts) == 1:
        return parts[0] in INCLUDE_FILES
    if parts[0] not in INCLUDE_DIRS:
        return False
    if parts[0] == "packages" and (len(parts) < 3 or parts[1] not in RELEASE_PAPERS):
        return False
    if parts[0] == "docs" and rel.name.startswith(("02-", "12-", "13-")):
        return False
    name = rel.name.lower()
    return (not any(part.lower() in PRIVATE_PARTS or part.lower().startswith("exam-browser-") for part in parts)
            and name not in DENIED_NAMES and not name.startswith(".env.")
            and not name.endswith(".credentials.yaml") and ".sqlite" not in name
            and rel.suffix.lower() not in EXCLUDE_SUFFIXES)


def regular_entry(path: Path, directory: bool = False) -> bool:
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    return stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)


def included_files(project: Path) -> tuple[list[Path], list[str]]:
    files: list[Path] = []
    excluded: list[str] = []
    for name in sorted(INCLUDE_FILES):
        path = project / name
        if regular_entry(path):
            files.append(path)
        elif path.exists() or path.is_symlink():
            excluded.append(name)
    for dirname in sorted(INCLUDE_DIRS):
        root = project / dirname
        if not regular_entry(root, directory=True):
            if root.exists() or root.is_symlink():
                excluded.append(dirname)
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            def keep_dir(name: str) -> bool:
                path = Path(dirpath) / name
                rel = path.relative_to(project)
                keep = (name.lower() not in PRIVATE_PARTS and regular_entry(path, directory=True)
                        and not (dirname == "packages" and len(rel.parts) == 2 and name not in RELEASE_PAPERS))
                if not keep:
                    excluded.append(rel.as_posix() + "/")
                return keep

            dirnames[:] = sorted(d for d in dirnames if keep_dir(d))
            for filename in sorted(filenames):
                path = Path(dirpath) / filename
                rel = path.relative_to(project)
                if not allowed_path(rel) or not regular_entry(path):
                    excluded.append(rel.as_posix())
                    continue
                files.append(path)
    return sorted(files, key=lambda p: p.relative_to(project).as_posix()), sorted(set(excluded))


def scan_for_release(path: Path, data: bytes, release_path: str | None = None) -> list[dict]:
    # Synthetic RC3 fixtures are allowed only in tests and only with the
    # unmistakable sk-test-RC3 prefix. They are still reported as synthetic.
    synthetic = SYNTHETIC_TEST.findall(data)
    scan_data = SYNTHETIC_TEST.sub(b"[SYNTHETIC_TEST_CREDENTIAL]", data)
    counts, lines, _length = scan_bytes(scan_data, include_entropy=False)
    findings = []
    for rule, count in sorted(counts.items()):
        if rule in PROVIDER_RULES:
            findings.append({"rule": rule, "count": count, "lines": lines.get(rule, [])})
        elif rule == "secret_assignment" and path.suffix.lower() in SENSITIVE_TEXT_SUFFIXES:
            findings.append({"rule": rule, "count": count, "lines": lines.get(rule, [])})
    if synthetic:
        findings.append({"rule": "synthetic_test_credential", "count": len(synthetic), "allowed": (release_path or path.as_posix()).startswith("tests/")})
    return findings


def build(project: Path, output: Path, *, public: bool = False) -> dict:
    project = project.resolve()
    output = output.resolve()
    files, excluded = included_files(project)
    findings = []
    file_records = []
    snapshot = {}
    folded = set()
    size = 0
    for path in files:
        rel = path.relative_to(project).as_posix()
        key = rel.casefold()
        if key in folded:
            findings.append({"path": rel, "reason": "case_collision"})
            continue
        folded.add(key)
        try:
            with path.open("rb") as handle:
                data = handle.read(MAX_RELEASE_BYTES - size + 1)
            size += len(data)
            if size > MAX_RELEASE_BYTES:
                findings.append({"path": rel, "reason": "release_size_limit"})
                break
        except OSError as exc:
            findings.append({"path": rel, "reason": f"read_error:{type(exc).__name__}"})
            continue
        if path.suffix.lower() == ".ps1" and not data.isascii() and not data.startswith(b"\xef\xbb\xbf"):
            findings.append({"path": rel, "reason": "non_ascii_powershell_requires_utf8_bom"})
        file_findings = scan_for_release(path, data, rel)
        if file_findings:
            findings.append({"path": rel, "findings": file_findings})
        digest = hashlib.sha256(data).hexdigest()
        snapshot[rel] = (data, digest)
        file_records.append({"path": rel, "bytes": len(data), "sha256": digest})

    blocking = []
    for item in findings:
        if "reason" in item:
            blocking.append(item)
            continue
        for finding in item["findings"]:
            if finding["rule"] == "synthetic_test_credential":
                if not finding.get("allowed"):
                    blocking.append({"path": item["path"], "rule": finding["rule"], "count": finding["count"]})
            else:
                blocking.append({"path": item["path"], "rule": finding["rule"], "count": finding["count"]})

    if public and not any(snapshot.get(name, (b"",))[0].strip() for name in ("LICENSE", "LICENSE.md", "LICENSE.txt")):
        blocking.append({"rule": "public_license_missing"})
    if public:
        for paper in ("ARC-AGI-2-PUBLIC", "ARC-AGI-2-SMOKE-5"):
            prefix = "packages/" + paper + "/"
            if any(name.startswith(prefix) for name in snapshot):
                for name in ("LICENSE", "SOURCE.md"):
                    if not snapshot.get(prefix + name, (b"",))[0].strip():
                        blocking.append({"path": prefix + name, "rule": "upstream_notice_missing"})
    report = {
        "public_mode": public,
        "schema": 1,
        "created_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "project": str(project),
        "output": str(output),
        "policy": {
            "mode": "scoped-source-whitelist-plus-archive-verification",
            "emits_secret_values": False,
            "excluded_top_level": sorted(EXCLUDE_TOP_LEVEL),
            "synthetic_test_prefix_allowed_only_in_tests": "sk-test-RC3 / sk-test-RC4",
        },
        "files": file_records,
        "excluded_files": excluded,
        "findings": findings,
        "blocking": blocking,
        "ok": not blocking,
    }
    if blocking:
        return report

    output.parent.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".release-", suffix=".zip", delete=False) as handle:
            temp_name = handle.name
        with zipfile.ZipFile(temp_name, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for rel, (data, _) in snapshot.items():
                info = zipfile.ZipInfo(rel)
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | (0o755 if rel.endswith(".sh") else 0o644)) << 16
                archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        # Rescan the actual artifact, not only the source inputs.
        with zipfile.ZipFile(temp_name, "r") as archive:
            if archive.namelist() != list(snapshot):
                blocking.append({"rule": "archive_inventory_changed"})
            for info in archive.infolist():
                if info.filename not in snapshot or not allowed_path(Path(info.filename)):
                    blocking.append({"path": info.filename, "rule": "denied_release_path"})
                    continue
                data = archive.read(info)
                if hashlib.sha256(data).hexdigest() != snapshot[info.filename][1]:
                    blocking.append({"path": info.filename, "rule": "archive_content_changed"})
                    continue
                entry_findings = scan_for_release(Path(info.filename), data, info.filename)
                for finding in entry_findings:
                    if finding["rule"] == "synthetic_test_credential" and finding.get("allowed"):
                        continue
                    blocking.append({"path": info.filename, "rule": finding["rule"], "count": finding["count"]})
        if not blocking:
            os.replace(temp_name, output)
            temp_name = None
    finally:
        if temp_name is not None:
            try:
                Path(temp_name).unlink()
            except OSError:
                pass
    report["ok"] = not blocking
    report["blocking"] = blocking
    if report["ok"] and output.is_file():
        report["output_bytes"] = output.stat().st_size
        report["output_sha256"] = hashlib.sha256(output.read_bytes()).hexdigest()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build and scan a whitelisted release ZIP")
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--public", action="store_true", help="require a nonempty root license before writing the ZIP, never upload")
    args = parser.parse_args(argv)
    project = args.project.resolve()
    output = args.output or project / "dist" / "EvalStation-v0.2.0-beta.1.zip"
    report_path = args.report or project / "dist" / "release-report.json"
    report = build(project, output, public=args.public)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({
        "ok": report["ok"],
        "files": len(report["files"]),
        "blocking": report["blocking"],
        "output": str(output) if report["ok"] else None,
        "report": str(report_path),
        "emits_secret_values": False,
    }, ensure_ascii=False, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
