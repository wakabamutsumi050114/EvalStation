"""Reviewed host-process calls used by the product control plane.

Only fixed project scripts and fixed argument shapes are invoked here. Arbitrary
shell strings are never accepted. The sandbox adapter remains the only path for
candidate file/command execution.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from .errors import DependencyMissing, ProductError


def _to_wsl_path(path: Path) -> str:
    text = str(path.resolve()).replace("\\", "/")
    if len(text) >= 2 and text[1] == ":":
        return "/mnt/" + text[0].lower() + text[2:]
    return text


def _script_command(project_root: Path, script: str, *args: str) -> list[str]:
    root = Path(project_root).resolve()
    path = root / "scripts" / script
    if not path.is_file():
        raise DependencyMissing(
            f"required control script not found: {path}",
            remedy="Restore the RC4 source package or rerun setup.",
        )
    if path.suffix.lower() == ".ps1":
        if os.name != "nt":
            raise DependencyMissing(
                "PowerShell control scripts require Windows",
                remedy="Run real exam orchestration from Windows PowerShell; legacy sandbox commands can run inside WSL.",
            )
        powershell = os.environ.get("POWERSHELL_EXE") or "powershell.exe"
        return [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path), *args]
    if os.name == "nt":
        distro = os.environ.get("EXAM_WSL_DISTRO", "Ubuntu")
        return ["wsl.exe", "-d", distro, "--", "bash", _to_wsl_path(path), *args]
    return ["bash", str(path), *args]


def run_script(project_root: Path, script: str, *args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    argv = _script_command(project_root, script, *args)
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProductError(
            "CONTROL_PLANE_UNAVAILABLE",
            f"control script {script} failed: {type(exc).__name__}: {exc}",
            exit_code=15,
            remedy="Run `examctl doctor --deep` and verify the required local runtime.",
        ) from exc


def run_examctl(project_root: Path, *args: str, timeout: int = 300) -> dict:
    if os.name == "nt":
        argv = _script_command(project_root, "run-examctl.ps1", *args)
    else:
        argv = _script_command(project_root, "examctl.sh", *args)
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProductError(
            "CONTROL_PLANE_UNAVAILABLE",
            f"examctl control call failed: {type(exc).__name__}: {exc}",
            exit_code=15,
            remedy="Run `examctl doctor --deep` and verify WSL2/Docker/the project venv.",
        ) from exc
    payload = _last_json(completed.stdout)
    if payload is None:
        raise ProductError(
            "CONTROL_PLANE_INVALID_RESPONSE",
            "examctl control call did not return a JSON object",
            exit_code=15,
            detail={"returncode": completed.returncode, "stderr_tail": completed.stderr[-1000:]},
            remedy="Run the wrapped command directly to inspect the control-plane error.",
        )
    if completed.returncode != 0 and payload.get("ok") is not False:
        payload["ok"] = False
        payload.setdefault("error", {}).setdefault("code", "CONTROL_PLANE_FAILED")
    return payload


def _last_json(text: str) -> dict | None:
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def start_script(project_root: Path, script: str, *args: str, log_dir: Path, label: str) -> subprocess.Popen:
    argv = _script_command(project_root, script, *args)
    log_dir.mkdir(parents=True, exist_ok=True)
    stdout_path = log_dir / f"{label}.out.log"
    stderr_path = log_dir / f"{label}.err.log"
    stdout = stdout_path.open("w", encoding="utf-8")
    stderr = stderr_path.open("w", encoding="utf-8")
    try:
        process = subprocess.Popen(
            argv,
            stdout=stdout,
            stderr=stderr,
            text=True,
            cwd=str(Path(project_root).resolve()),
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )
    except OSError as exc:
        stdout.close()
        stderr.close()
        raise DependencyMissing(
            f"cannot start control script {script}: {exc}",
            remedy="Verify PowerShell/WSL and the script path with `examctl doctor`.",
        ) from exc
    process._rc4_stdout = stdout
    process._rc4_stderr = stderr
    process._rc4_stdout_path = stdout_path
    process._rc4_stderr_path = stderr_path
    return process


def close_script_logs(process: subprocess.Popen) -> None:
    for attribute in ("_rc4_stdout", "_rc4_stderr"):
        handle = getattr(process, attribute, None)
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass


def stop_pid(pid: int | None, *, force: bool = False) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        if os.name == "nt":
            argv = ["taskkill.exe", "/PID", str(pid), "/T"]
            if force:
                argv.append("/F")
            completed = subprocess.run(argv, capture_output=True, text=True, timeout=15, check=False)
            return completed.returncode == 0
        os.kill(pid, 9 if force else 15)
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False
