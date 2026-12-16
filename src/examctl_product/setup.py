"""Project-local initialization for RC4."""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import time
from pathlib import Path

from .config import default_plan
from .errors import DependencyMissing, ProductError
from .util import atomic_write_json


def _wsl_path(path: Path) -> str:
    text = str(path.resolve()).replace("\\", "/")
    if len(text) >= 2 and text[1] == ":":
        return "/mnt/" + text[0].lower() + text[2:]
    return text


def run_setup(
    project_root: Path,
    *,
    install_deps: bool = False,
    install_os_packages: bool = False,
    distro: str | None = None,
    force_plan: bool = False,
) -> dict:
    root = Path(project_root).resolve()
    started = time.monotonic()
    steps: list[dict] = []
    directories = ["state", "state/sessions", "state/logs", "answers", "exchange", "packages", "reports", "tmp"]
    for relative in directories:
        path = root / relative
        path.mkdir(parents=True, exist_ok=True)
    steps.append({"name": "create_project_directories", "ok": True, "directories": directories})

    plan_path = root / "config" / "exam.example.json"
    if not plan_path.exists() or force_plan:
        atomic_write_json(plan_path, default_plan(name="rc4-demo", mode="simulation", candidate_count=2))
        steps.append({"name": "write_example_plan", "ok": True, "path": str(plan_path)})
    else:
        steps.append({"name": "write_example_plan", "ok": True, "skipped": "already exists"})

    if install_deps:
        if os.name == "nt":
            wsl = os.environ.get("WSL_EXE") or "wsl.exe"
            distro = distro or os.environ.get("EXAM_WSL_DISTRO", "Ubuntu")
            script = _wsl_path(root / "scripts" / "setup-wsl.sh")
            venv = _wsl_path(root / ".venv")
            argv = [wsl, "-d", distro, "--", "env", f"EXAMCTL_VENV={venv}", "bash", script]
            if install_os_packages:
                argv.append("--install-os-packages")
        else:
            argv = ["bash", str(root / "scripts" / "setup-wsl.sh")]
            env = dict(os.environ)
            env["EXAMCTL_VENV"] = str(root / ".venv")
            if install_os_packages:
                argv.append("--install-os-packages")
        try:
            completed = subprocess.run(
                argv,
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=1800,
                check=False,
                env=env if os.name != "nt" else None,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DependencyMissing(
                f"dependency setup could not run: {type(exc).__name__}: {exc}",
                remedy="Verify WSL2 Ubuntu and Docker are installed, then rerun `examctl setup --install-deps`.",
            ) from exc
        if completed.returncode != 0:
            raise ProductError(
                "SETUP_FAILED",
                "dependency setup failed",
                exit_code=4,
                detail={"returncode": completed.returncode, "stderr_tail": completed.stderr[-2000:]},
                remedy="Read the setup log under reports/setup-*.log, fix the reported dependency, and retry.",
            )
        steps.append({"name": "install_dependencies", "ok": True, "project_venv": str(root / ".venv")})
    else:
        steps.append({"name": "install_dependencies", "ok": True, "skipped": "not requested"})

    report = {
        "ok": True,
        "project": str(root),
        "created_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "duration_seconds": round(time.monotonic() - started, 3),
        "steps": steps,
        "next": [
            "examctl demo --json",
            "examctl doctor --deep",
            "examctl plan --mode real --output exam-plan.json",
        ],
        "global_environment_modified": False,
    }
    atomic_write_json(root / "state" / "setup-report.json", report)
    return report
