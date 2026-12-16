"""Best-effort host resource inventory without third-party dependencies."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def command_path(name: str) -> str | None:
    return shutil.which(name)


def memory_info() -> dict:
    """Return total/free GiB when the platform exposes it.

    Unknown values stay ``None``; callers must not turn missing evidence into a
    passing resource guarantee.
    """

    total = free = None
    if sys.platform.startswith("win"):
        try:
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                total = status.ullTotalPhys / 1024**3
                free = status.ullAvailPhys / 1024**3
        except Exception:
            pass
    elif Path("/proc/meminfo").is_file():
        try:
            values = {}
            for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
                key, raw = line.split(":", 1)
                values[key] = int(raw.strip().split()[0]) * 1024
            total = values.get("MemTotal", 0) / 1024**3 or None
            free = values.get("MemAvailable", values.get("MemFree", 0)) / 1024**3 or None
        except Exception:
            pass
    return {
        "total_gib": round(total, 2) if total is not None else None,
        "free_gib": round(free, 2) if free is not None else None,
    }


def assess(plan: dict) -> dict:
    memory = memory_info()
    per_candidate = float(plan.get("resources", {}).get("estimated_memory_gib_per_candidate", 0.5))
    concurrency = int(plan.get("concurrency", 1))
    required = round(per_candidate * concurrency, 2)
    free = memory.get("free_gib")
    status = "UNKNOWN"
    if free is not None:
        status = "PASS" if free >= required else "WARN"
    return {
        "status": status,
        "memory": memory,
        "estimated_required_gib": required,
        "estimate_basis": f"{concurrency} concurrent candidate(s) x {per_candidate} GiB",
        "note": "Estimate only; real DSH browser sessions can use more memory. Re-check with doctor before a real exam.",
    }


def tool_inventory() -> dict:
    return {
        "python": command_path("python") or command_path("python3"),
        "node": command_path("node"),
        "wsl": command_path("wsl") or command_path("wsl.exe"),
        "docker": command_path("docker"),
        "powershell": command_path("powershell") or command_path("pwsh"),
    }
