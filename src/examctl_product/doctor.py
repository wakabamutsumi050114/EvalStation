"""Environment and dependency diagnostics for the unified CLI."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

from .errors import DependencyMissing
from .resources import memory_info, tool_inventory


def _check(name: str, status: str, message: str, *, remedy: str | None = None, **observed) -> dict:
    item = {"name": name, "status": status, "message": message}
    if remedy:
        item["remedy"] = remedy
    if observed:
        item["observed"] = observed
    return item


def _port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def run_doctor(project_root: Path, *, deep: bool = False, config_path: str | None = None) -> dict:
    root = Path(project_root).resolve()
    checks: list[dict] = []
    tools = tool_inventory()

    required = [
        root / "src" / "examctl",
        root / "config" / "exam-policy.json",
        root / "config" / "opensandbox-server.toml",
        root / "scripts" / "examctl.sh",
    ]
    missing = [str(path.relative_to(root)) for path in required if not path.exists()]
    checks.append(
        _check(
            "project_layout",
            "PASS" if not missing else "FAIL",
            "required project files are present" if not missing else "required project files are missing",
            remedy=None if not missing else "Restore the missing files from the RC4 source package.",
            missing=missing,
        )
    )

    version_ok = sys.version_info >= (3, 11)
    checks.append(
        _check(
            "python",
            "PASS" if version_ok else "FAIL",
            f"Python {sys.version.split()[0]}",
            remedy=None if version_ok else "Install Python 3.11 or newer and rerun `examctl doctor`.",
            executable=sys.executable,
            minimum_version="3.11",
            reason="The product layer imports tomllib, which is in the Python standard library from 3.11.",
        )
    )

    try:
        from examctl.policy import ExamPolicy

        policy = ExamPolicy.load(root / "config" / "exam-policy.json")
        checks.append(
            _check(
                "exam_policy",
                "PASS",
                "policy loads and passes fail-closed invariants",
                image=policy.image,
                limits=policy.limits.as_resource_dict(),
                network_default_action=(policy.raw.get("network") or {}).get("default_action"),
            )
        )
    except Exception as exc:
        checks.append(
            _check(
                "exam_policy",
                "FAIL",
                f"policy validation failed: {type(exc).__name__}: {exc}",
                remedy="Fix config/exam-policy.json; do not bypass the policy validator.",
            )
        )

    if not version_ok:
        checks.append(
            _check(
                "server_config",
                "FAIL",
                "Python 3.11+ is required to parse TOML with tomllib",
                remedy="Upgrade Python to 3.11 or newer; do not lower the product CLI requirement.",
            )
        )
    else:
        try:
            import tomllib

            raw = (root / "config" / "opensandbox-server.toml").read_bytes()
            cfg = tomllib.loads(raw.decode("utf-8"))
            invariants = {
                "server.host": (cfg.get("server") or {}).get("host") == "127.0.0.1",
                "docker.network_mode": (cfg.get("docker") or {}).get("network_mode") == "bridge",
                "egress.mode": (cfg.get("egress") or {}).get("mode") == "dns+nft",
                "storage.allowed_host_paths": (cfg.get("storage") or {}).get("allowed_host_paths") == [],
                "docker.no_new_privileges": (cfg.get("docker") or {}).get("no_new_privileges") is True,
            }
            checks.append(
                _check(
                    "server_config",
                    "PASS" if all(invariants.values()) else "FAIL",
                    "server security invariants pass" if all(invariants.values()) else "server security invariants fail",
                    remedy=None if all(invariants.values()) else "Restore the RC3 server configuration; never weaken these values to pass doctor.",
                    invariants=invariants,
                )
            )
        except Exception as exc:
            checks.append(
                _check(
                    "server_config",
                    "FAIL",
                    f"server config cannot be parsed: {type(exc).__name__}: {exc}",
                    remedy="Fix config/opensandbox-server.toml as UTF-8 without BOM.",
                )
            )

    checks.append(
        _check(
            "node",
            "PASS" if tools["node"] else "WARN",
            "Node.js found" if tools["node"] else "Node.js not found (required for real DSH sessions)",
            remedy=None if tools["node"] else "Install Node.js 22+ or set DSH_NODE_EXECUTABLE to the bundled runtime.",
            path=tools["node"],
        )
    )
    if sys.platform.startswith("win"):
        checks.append(
            _check(
                "wsl",
                "PASS" if tools["wsl"] else "WARN",
                "WSL found" if tools["wsl"] else "WSL not found (required for the Linux control plane)",
                remedy=None if tools["wsl"] else "Install WSL2 Ubuntu, then run `examctl setup --install-deps`.",
                path=tools["wsl"],
            )
        )
    checks.append(
        _check(
            "docker",
            "PASS" if tools["docker"] else "WARN",
            "Docker CLI found" if tools["docker"] else "Docker CLI not found (required for real sandboxes)",
            remedy=None if tools["docker"] else "Install Docker Desktop/WSL Docker Engine; simulation demo does not need it.",
            path=tools["docker"],
        )
    )

    dsh_node = os.environ.get("DSH_NODE_EXECUTABLE", "")
    dsh_install = os.environ.get("DSH_INSTALL_DIR", "")
    checks.append(
        _check(
            "dsh_runtime",
            "PASS" if dsh_node and dsh_install else "WARN",
            "DSH runtime variables are present" if dsh_node and dsh_install else "DSH runtime variables are absent",
            remedy=None if dsh_node and dsh_install else "Launch from DSH, or set DSH_NODE_EXECUTABLE and DSH_INSTALL_DIR. RC4 launchers also try to resolve a running Desktop process.",
            node_configured=bool(dsh_node),
            install_configured=bool(dsh_install),
        )
    )

    memory = memory_info()
    checks.append(
        _check(
            "memory",
            "PASS" if memory["free_gib"] is not None and memory["free_gib"] >= 1.0 else "WARN",
            "host memory inventory",
            remedy="Close memory-heavy applications before a real multi-candidate exam.",
            **memory,
        )
    )

    domain = os.environ.get("EXAM_SANDBOX_DOMAIN", "127.0.0.1:18123")
    host, _, port_text = domain.rpartition(":")
    host = host or "127.0.0.1"
    try:
        port = int(port_text)
    except ValueError:
        port = 18123
    server_up = _port_open(host, port)
    if deep and not server_up and tools["docker"]:
        try:
            completed = subprocess.run(
                ["docker", "version", "--format", "{{.Server.Version}}"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if completed.returncode == 0:
                checks.append(
                    _check(
                        "docker_daemon",
                        "PASS",
                        "Docker daemon is reachable",
                        server_version=completed.stdout.strip(),
                    )
                )
            else:
                checks.append(
                    _check(
                        "docker_daemon",
                        "FAIL",
                        "Docker CLI exists but the daemon is not reachable",
                        remedy="Start Docker Desktop/WSL docker service and rerun `examctl doctor --deep`.",
                    )
                )
        except (OSError, subprocess.TimeoutExpired):
            checks.append(_check("docker_daemon", "FAIL", "Docker daemon probe failed", remedy="Start Docker and retry."))
    checks.append(
        _check(
            "sandbox_server",
            "PASS" if server_up else "WARN",
            f"OpenSandbox port {'reachable' if server_up else 'not reachable'} at {host}:{port}",
            remedy=None if server_up else "For a real exam, run `examctl run --config <plan>` or start the server; simulation does not need it.",
            host=host,
            port=port,
        )
    )

    if config_path:
        from .config import load_plan

        try:
            plan = load_plan(config_path, project_root=root)
            checks.append(_check("exam_plan", "PASS", "exam plan validates", name=plan["name"], mode=plan["mode"], candidates=len(plan["candidates"])))
        except Exception as exc:
            checks.append(_check("exam_plan", "FAIL", str(exc), remedy="Regenerate or fix the plan, then rerun doctor."))

    failures = sum(item["status"] == "FAIL" for item in checks)
    warnings = sum(item["status"] == "WARN" for item in checks)
    return {
        "ok": failures == 0,
        "checks": checks,
        "summary": {"pass": len(checks) - failures - warnings, "warn": warnings, "fail": failures},
        "tools": tools,
        "note": "Doctor is diagnostic only. PASS does not replace a real sandbox isolation acceptance run.",
    }
