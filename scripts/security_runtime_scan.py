#!/usr/bin/env python3
"""Audit environment variables and relevant process argv without emitting values."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys

from security_scan import scan_bytes


PROCESS_FILTER = (
    "opensandbox-exam|deepseek harness|dsh|chrome|msedge|examctl|"
    "opensandbox-server|proctor|candidate"
)


def _powershell_processes() -> tuple[list[dict], str | None]:
    script = (
        "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match '"
        + PROCESS_FILTER
        + "' } | Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine | "
        "ConvertTo-Json -Compress -Depth 3"
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        return [], f"powershell_unavailable:{type(exc).__name__}"
    if proc.returncode != 0:
        return [], f"powershell_exit:{proc.returncode}"
    try:
        data = json.loads(proc.stdout.decode("utf-8-sig", "replace") or "[]")
    except json.JSONDecodeError:
        return [], "powershell_json_invalid"
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return [], "powershell_json_shape"
    return [item for item in data if isinstance(item, dict)], None


def scan_runtime() -> dict:
    env_findings = []
    for name, value in sorted(os.environ.items()):
        counts, _lines, _length = scan_bytes(value.encode("utf-8", "surrogatepass"), include_entropy=False)
        if counts:
            env_findings.append({"name": name, "counts": counts})

    processes, process_error = _powershell_processes()
    process_findings = []
    for proc in processes:
        command_line = str(proc.get("CommandLine") or "")
        counts, _lines, _length = scan_bytes(command_line.encode("utf-8", "surrogatepass"), include_entropy=False)
        if not counts:
            continue
        process_findings.append({
            "pid": proc.get("ProcessId"),
            "parent_pid": proc.get("ParentProcessId"),
            "name": proc.get("Name"),
            "executable_path": proc.get("ExecutablePath"),
            "counts": counts,
        })

    return {
        "scanner": "opensandbox-exam-runtime-scan",
        "version": "1.0.0",
        "scanned_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "policy": {
            "emits_secret_values": False,
            "emits_command_lines": False,
            "process_filter": PROCESS_FILTER,
        },
        "summary": {
            "environment_findings": len(env_findings),
            "environment_rule_counts": _sum_counts(item["counts"] for item in env_findings),
            "process_findings": len(process_findings),
            "process_rule_counts": _sum_counts(item["counts"] for item in process_findings),
            "process_scan_error": process_error,
        },
        "environment": env_findings,
        "processes": process_findings,
    }


def _sum_counts(items) -> dict[str, int]:
    totals: dict[str, int] = {}
    for counts in items:
        for name, count in counts.items():
            totals[name] = totals.get(name, 0) + count
    return dict(sorted(totals.items()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan runtime env/argv without printing values")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    report = scan_runtime()
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
        print(f"Wrote redacted runtime report: {args.output}")
        print(json.dumps(report["summary"], ensure_ascii=False, sort_keys=True))
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
