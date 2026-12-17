#!/usr/bin/env python3
"""Local secret scanner that never emits matched secret values.

The scanner is intentionally dependency-free. It scans files, common archives,
and (optionally) Git object history. Output contains only paths, rule names,
counts, and line numbers so it is safe to redirect into audit logs.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import zipfile
from typing import Iterable, Iterator

SCANNER_VERSION = "1.0.1"
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 20000
MAX_ARCHIVE_ENTRY_BYTES = 32 * 1024 * 1024

# Values that are clearly references/placeholders rather than embedded secrets.
PLACEHOLDER = re.compile(
    r"^(?:$|\$\{|<|\{\{|example\b|dummy\b|fake\b|synthetic\b|test\b|"
    r"your[_ -]|changeme\b|change-me\b|redacted\b|placeholder\b|"
    r"none\b|null\b|true\b|false\b|\*+$)",
    re.IGNORECASE,
)

ASSIGNMENT = re.compile(
    rb"(?i)(?P<key>[\"']?(?:api[_ -]?key|apikey|secret(?:[_ -]?key)?|"
    rb"token|access[_ -]?token|auth[_ -]?token|refresh[_ -]?token|"
    rb"password|passwd|credential(?:s)?|authorization|cookie|"
    rb"client[_ -]?secret|private[_ -]?key)[\"']?)"
    rb"[ \t]*(?::|=)[ \t]*(?P<value>\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)

RULES: list[tuple[str, re.Pattern[bytes], re.Pattern[bytes] | None]] = [
    ("private_key", re.compile(rb"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"), None),
    ("openai_like", re.compile(rb"\bsk-(?:proj-|svcacct-|ant-)?[A-Za-z0-9_-]{16,}\b"), None),
    ("google_api_key", re.compile(rb"\bAIza[0-9A-Za-z_-]{35}\b"), None),
    ("aws_access_key", re.compile(rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), None),
    ("github_token", re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), None),
    ("slack_token", re.compile(rb"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), None),
    ("stripe_like", re.compile(rb"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}\b"), None),
    ("jwt_like", re.compile(rb"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), None),
    ("bearer_token", re.compile(rb"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"), None),
    ("basic_auth_url", re.compile(rb"[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@", re.IGNORECASE), None),
    ("secret_assignment", re.compile(rb"(?i)(?:api[_ -]?key|apikey|secret(?:[_ -]?key)?|token|access[_ -]?token|auth[_ -]?token|refresh[_ -]?token|password|passwd|credential(?:s)?|client[_ -]?secret|private[_ -]?key)[\"']?[ \t]*[:=][ \t]*(?:\"[^\"]+\"|'[^']+'|[^\s,;]+)"), ASSIGNMENT),
    ("sensitive_header", re.compile(rb"(?i)\b(?:authorization|cookie|set-cookie|x-api-key)\s*:\s*(?:\"[^\"]+\"|'[^']+'|[^\s,;]+)"), None),
]

ARCHIVE_SUFFIXES = {".zip", ".whl", ".gz", ".tgz", ".tar"}
TEXT_SUFFIXES = {
    ".txt", ".md", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini",
    ".cfg", ".conf", ".env", ".ps1", ".py", ".js", ".mjs", ".cjs", ".ts",
    ".tsx", ".sh", ".bat", ".cmd", ".log", ".out", ".err", ".html", ".xml",
    ".csv", ".sql", ".pem", ".key", ".crt", ".config", ".patch",
}


def _line_number(data: bytes, offset: int) -> int:
    return data.count(b"\n", 0, offset) + 1


def _entropy(value: str) -> float:
    if not value:
        return 0.0
    counts = collections.Counter(value)
    length = len(value)
    return -sum((count / length) * math.log2(count / length) for count in counts.values())


def _secret_assignment_is_placeholder(match: re.Match[bytes]) -> bool:
    value = match.group("value").strip().strip(b"\"'`")
    try:
        text = value.decode("utf-8", "replace")
    except Exception:
        return False
    return bool(PLACEHOLDER.match(text))


def scan_bytes(data: bytes, include_entropy: bool = True) -> tuple[dict[str, int], dict[str, list[int]], int]:
    counts: collections.Counter[str] = collections.Counter()
    lines: dict[str, list[int]] = collections.defaultdict(list)
    for name, pattern, filter_pattern in RULES:
        for match in pattern.finditer(data):
            if filter_pattern is not None:
                assignment = filter_pattern.search(data, match.start(), match.end())
                if assignment is not None and _secret_assignment_is_placeholder(assignment):
                    continue
            counts[name] += 1
            line = _line_number(data, match.start())
            if len(lines[name]) < 50:
                lines[name].append(line)
    if include_entropy:
        # Conservative secondary signal: long mixed-character tokens outside
        # obvious hashes and identifiers. Values are never returned.
        for match in re.finditer(rb"(?<![A-Za-z0-9_-])[A-Za-z0-9_+/=-]{40,}(?![A-Za-z0-9_-])", data):
            token = match.group(0)
            if re.fullmatch(rb"[0-9a-fA-F]{40,}", token):
                continue
            try:
                text = token.decode("ascii")
            except UnicodeDecodeError:
                continue
            if _entropy(text) >= 4.6 and re.search(r"[A-Z]", text) and re.search(r"[a-z]", text) and re.search(r"[0-9]", text):
                counts["high_entropy_candidate"] += 1
                line = _line_number(data, match.start())
                if len(lines["high_entropy_candidate"]) < 50:
                    lines["high_entropy_candidate"].append(line)
    return dict(counts), dict(lines), len(data)


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _iter_files(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for filename in sorted(filenames):
            yield Path(dirpath) / filename


def _scan_archive(path: Path, root: Path, depth: int = 0) -> tuple[list[dict], list[str], int]:
    findings: list[dict] = []
    skipped: list[str] = []
    entries_seen = 0
    label = path.name if path == root else _relative(path, root)
    try:
        if path.suffix.lower() in {".gz", ".tgz"}:
            archive = tarfile.open(path, mode="r:*")
        else:
            archive = zipfile.ZipFile(path, mode="r")
    except (OSError, zipfile.BadZipFile, tarfile.TarError) as exc:
        skipped.append(f"{label}: archive_open_error:{type(exc).__name__}")
        return findings, skipped, entries_seen

    with archive:
        members: Iterable
        if isinstance(archive, tarfile.TarFile):
            members = (m for m in archive.getmembers() if m.isfile())
        else:
            members = archive.infolist()
        for member in members:
            entries_seen += 1
            if entries_seen > MAX_ARCHIVE_ENTRIES:
                skipped.append(f"{label}: archive_entry_limit")
                break
            name = member.name if isinstance(member, tarfile.TarInfo) else member.filename
            size = member.size if isinstance(member, tarfile.TarInfo) else member.file_size
            if size > MAX_ARCHIVE_ENTRY_BYTES:
                skipped.append(f"{label}!{name}: entry_size_limit")
                continue
            try:
                stream = archive.extractfile(member) if isinstance(archive, tarfile.TarFile) else archive.open(member)
                if stream is None:
                    continue
                with stream:
                    data = stream.read(MAX_ARCHIVE_ENTRY_BYTES + 1)
            except (OSError, KeyError, tarfile.TarError, zipfile.BadZipFile) as exc:
                skipped.append(f"{label}!{name}: entry_read_error:{type(exc).__name__}")
                continue
            counts, lines, length = scan_bytes(data)
            if counts:
                findings.append({
                    "path": f"{label}!{name}",
                    "kind": "archive_entry",
                    "bytes": length,
                    "counts": counts,
                    "lines": lines,
                })
    return findings, skipped, entries_seen


def _git_blobs(repo: Path, skipped: list[str]) -> Iterator[tuple[str, str, bytes]]:
    # Read object names without printing object contents. `git cat-file --batch`
    # is fed only object ids generated locally by Git.
    rev_list = subprocess.run(
        ["git", "rev-list", "--objects", "--all"], cwd=repo,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
    )
    if rev_list.returncode != 0:
        raise OSError("git rev-list failed")
    objects = []
    for raw in rev_list.stdout.splitlines():
        parts = raw.split(b" ", 1)
        if parts:
            objects.append(parts[0].decode("ascii", "ignore"))
    if not objects:
        return
    proc = subprocess.Popen(
        ["git", "cat-file", "--batch"], cwd=repo,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        for oid in objects:
            proc.stdin.write(oid.encode("ascii") + b"\n")
            proc.stdin.flush()
            header = proc.stdout.readline().split()
            if len(header) != 3 or header[0] != oid.encode("ascii") or not header[2].isdigit():
                raise OSError("incomplete git object header")
            _, kind, size_raw = header
            size = int(size_raw)
            keep = kind == b"blob" and size <= MAX_FILE_BYTES
            if kind == b"blob" and not keep:
                skipped.append(f"git:{oid}: too_large")
            if keep:
                data = proc.stdout.read(size)
                if len(data) != size:
                    raise OSError("incomplete git object")
            else:
                remaining = size
                while remaining:
                    chunk = proc.stdout.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise OSError("incomplete git stream")
                    remaining -= len(chunk)
            if proc.stdout.read(1) != b"\n":
                raise OSError("missing git object separator")
            if keep:
                yield oid, "git_blob", data
    finally:
        proc.stdin.close()
        proc.stdout.close()
        if proc.wait() != 0:
            raise OSError("git cat-file failed")


def scan_path(root: Path, include_entropy: bool = True, git_history: bool = False) -> dict:
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    findings: list[dict] = []
    skipped: list[str] = []
    files_seen = 0
    bytes_seen = 0
    area_counts: collections.Counter[str] = collections.Counter()
    rule_counts: collections.Counter[str] = collections.Counter()

    paths = [root] if root.is_file() else _iter_files(root)
    for path in paths:
        files_seen += 1
        rel = path.name if root.is_file() else _relative(path, root)
        try:
            size = path.stat().st_size
        except OSError as exc:
            skipped.append(f"{rel}: stat_error:{type(exc).__name__}")
            continue
        if size > MAX_FILE_BYTES:
            skipped.append(f"{rel}: file_size_limit")
            continue
        if path.suffix.lower() in ARCHIVE_SUFFIXES:
            archive_findings, archive_skipped, _entries = _scan_archive(path, root)
            findings.extend(archive_findings)
            skipped.extend(archive_skipped)
            for item in archive_findings:
                for rule, count in item["counts"].items():
                    rule_counts[rule] += count
            continue
        try:
            data = path.read_bytes()
        except OSError as exc:
            skipped.append(f"{rel}: read_error:{type(exc).__name__}")
            continue
        bytes_seen += len(data)
        counts, lines, length = scan_bytes(data, include_entropy=include_entropy)
        if not counts:
            continue
        findings.append({"path": rel, "kind": "file", "bytes": length, "counts": counts, "lines": lines})
        area = rel.split("/", 1)[0] if "/" in rel else "(root)"
        for rule, count in counts.items():
            area_counts[f"{area}:{rule}"] += count
            rule_counts[rule] += count

    history_blobs = 0
    if git_history:
        for oid, _kind, data in _git_blobs(root, skipped):
            history_blobs += 1
            counts, lines, length = scan_bytes(data, include_entropy=include_entropy)
            if not counts:
                continue
            findings.append({"path": f"git:{oid}", "kind": "git_blob", "bytes": length, "counts": counts, "lines": lines})
            for rule, count in counts.items():
                area_counts[f"git:{rule}"] += count
                rule_counts[rule] += count

    return {
        "scanner": "opensandbox-exam-security-scan",
        "version": SCANNER_VERSION,
        "started_at_utc": started,
        "root": str(root),
        "policy": {
            "emits_secret_values": False,
            "max_file_bytes": MAX_FILE_BYTES,
            "max_archive_entry_bytes": MAX_ARCHIVE_ENTRY_BYTES,
            "git_history_requested": git_history,
            "git_repository": (root / ".git").exists(),
        },
        "summary": {
            "files_seen": files_seen,
            "history_blobs": history_blobs,
            "bytes_seen": bytes_seen,
            "findings": len(findings),
            "rule_counts": dict(sorted(rule_counts.items())),
            "area_rule_counts": dict(sorted(area_counts.items())),
            "skipped": len(skipped),
        },
        "findings": findings,
        "skipped": skipped,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan for secret-like material without printing values")
    parser.add_argument("path", nargs="?", default=".")
    parser.add_argument("--git-history", action="store_true")
    parser.add_argument("--no-entropy", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--fail-on-findings", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.path).resolve()
    if not root.exists():
        print(f"ERROR: path does not exist: {root}", file=sys.stderr)
        return 2
    try:
        report = scan_path(root, include_entropy=not args.no_entropy, git_history=args.git_history)
    except OSError:
        print("ERROR: scan incomplete. Check repository, Git and file access.", file=sys.stderr)
        return 2
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
        print(f"Wrote redacted scan report: {args.output}")
        print(json.dumps(report["summary"], ensure_ascii=False, sort_keys=True))
    else:
        print(text)
    if args.fail_on_findings and report["summary"]["findings"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
