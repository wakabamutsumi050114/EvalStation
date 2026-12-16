"""Read-only host inspection helpers (control plane only).

Only *fixed* argv is ever executed here - no caller input is interpolated into a
shell. This exists so that residue verification can look at Docker objects, not
so that examctl can run arbitrary host commands.
"""

from __future__ import annotations

import json
import shutil
import subprocess

_DOCKER = None


def docker_path() -> str | None:
    global _DOCKER
    if _DOCKER is None:
        _DOCKER = shutil.which("docker") or ""
    return _DOCKER or None


def _run(argv: list[str], timeout: int = 20) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, "", str(exc)


def docker_objects_matching(token: str) -> dict:
    """Report containers/volumes/networks whose name/ID contains `token`."""
    docker = docker_path()
    if not docker:
        return {"available": False, "reason": "docker CLI not on PATH"}

    out: dict = {"available": True, "token": token, "matches": {}, "commands": []}

    code, stdout, stderr = _run(
        [docker, "ps", "-a", "--format", "{{.ID}}\t{{.Names}}\t{{.Image}}\t{{.Status}}"]
    )
    out["commands"].append({"argv": ["docker", "ps", "-a", "--format", "{...}"], "exit": code})
    containers = []
    if code == 0:
        for line in stdout.splitlines():
            parts = line.split("\t")
            joined = " ".join(parts)
            if token.lower() in joined.lower():
                containers.append(
                    {
                        "id": parts[0] if parts else "",
                        "names": parts[1] if len(parts) > 1 else "",
                        "image": parts[2] if len(parts) > 2 else "",
                        "status": parts[3] if len(parts) > 3 else "",
                    }
                )
    out["matches"]["containers"] = containers

    code_v, stdout_v, stderr_v = _run([docker, "volume", "ls", "--format", "{{.Name}}"])
    out["commands"].append({"argv": ["docker", "volume", "ls", "--format", "{...}"], "exit": code_v})
    out["matches"]["volumes"] = [
        name for name in stdout_v.splitlines() if token.lower() in name.lower()
    ]

    code_n, stdout_n, stderr_n = _run([docker, "network", "ls", "--format", "{{.Name}}"])
    out["commands"].append({"argv": ["docker", "network", "ls", "--format", "{...}"], "exit": code_n})
    out["matches"]["networks"] = [
        name for name in stdout_n.splitlines() if token.lower() in name.lower()
    ]

    if stderr and not out["matches"]["containers"]:
        out["stderr_sample"] = stderr[:300]
    return out


def docker_inspect_sandbox_labels() -> dict:
    """Dump labels of running containers so the report can prove no host mounts."""
    docker = docker_path()
    if not docker:
        return {"available": False}
    code, stdout, _ = _run([docker, "ps", "-a", "--format", "{{.ID}}"])
    if code != 0:
        return {"available": True, "error": "docker ps failed"}
    inspections = []
    for cid in stdout.split()[:50]:
        c_code, c_out, _ = _run([docker, "inspect", cid])
        if c_code != 0 or not c_out.strip():
            continue
        try:
            data = json.loads(c_out)[0]
        except (json.JSONDecodeError, IndexError):
            continue
        host_cfg = data.get("HostConfig", {}) or {}
        inspections.append(
            {
                "id": data.get("Id", "")[:12],
                "name": (data.get("Name") or "").lstrip("/"),
                "image": (data.get("Config") or {}).get("Image"),
                "privileged": host_cfg.get("Privileged"),
                "network_mode": host_cfg.get("NetworkMode"),
                "binds": host_cfg.get("Binds"),
                "cap_drop": host_cfg.get("CapDrop"),
                "security_opt": host_cfg.get("SecurityOpt"),
                "pids_limit": host_cfg.get("PidsLimit"),
                "memory": host_cfg.get("Memory"),
                "nano_cpus": host_cfg.get("NanoCpus"),
                "runtime": host_cfg.get("Runtime"),
                "readonly_rootfs": host_cfg.get("ReadonlyRootfs"),
            }
        )
    return {"available": True, "containers": inspections}