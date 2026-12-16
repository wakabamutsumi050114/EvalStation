"""Post-create verification against the Docker daemon (trusted control plane).

WHY: the sandbox server reports success as long as the egress sidecar answers its
own health probe; it never checks that the container actually got the hardened
configuration. A typo'd or silently-dropped TOML key would therefore produce a
"successful" sandbox with weaker isolation (this is exactly how `network_mode`
could fall back to `host`).

So: after every create, read the real container config back from Docker and
refuse to hand the sandbox to a candidate unless it matches the policy. Only
fixed argv is executed here - no caller input reaches a shell.
"""

from __future__ import annotations

import json
import re

from .errors import PolicyViolation
from .hostinspect import _run, docker_path

_GIB = 1024**3

# Capabilities we require to be dropped.
REQUIRED_CAP_DROPS = (
    "SYS_ADMIN",
    "SYS_MODULE",
    "SYS_PTRACE",
    "NET_ADMIN",
    "NET_RAW",
    "SYS_TIME",
)


def _inspect(container_id: str) -> dict | None:
    code, out, _ = _run(["docker", "inspect", container_id], timeout=30)
    if code != 0 or not out.strip():
        return None
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return None
    return data[0] if data else None


def _find_containers(sandbox_id: str) -> list[dict]:
    docker = docker_path()
    if not docker:
        return []
    code, out, _ = _run(
        ["docker", "ps", "-a", "--no-trunc", "--format", "{{.ID}}\t{{.Names}}\t{{.Image}}"]
    )
    if code != 0:
        return []
    token = "".join(ch for ch in sandbox_id if ch.isalnum() or ch in "-_")
    found = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        joined = line.lower()
        if token and token[:12] in joined:
            # The egress sidecar is a separate container that also carries the
            # sandbox id; it must not be mistaken for the candidate container.
            is_sidecar = "egress" in parts[2].lower() or "egress" in parts[1].lower()
            found.append(
                {
                    "id": parts[0],
                    "name": parts[1],
                    "image": parts[2],
                    "_sidecar": is_sidecar,
                    "_score": (0 if is_sidecar else 10) + (5 if token[:12] in parts[1].lower() else 0),
                }
            )
    found.sort(key=lambda item: item["_score"], reverse=True)
    return found


def _match_sidecar(sandbox_id: str) -> dict | None:
    docker = docker_path()
    if not docker:
        return None
    code, out, _ = _run(["docker", "ps", "--no-trunc", "--format", "{{.ID}}\t{{.Names}}\t{{.Image}}"])
    if code != 0:
        return None
    token = "".join(ch for ch in sandbox_id if ch.isalnum() or ch in "-_")[:12]
    candidates = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        blob = (parts[1] + " " + parts[2]).lower()
        if "egress" in blob:
            score = 2 if token and token in blob else 1
            candidates.append((score, {"id": parts[0], "name": parts[1], "image": parts[2]}))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _nft_table(container_id: str) -> dict:
    docker = docker_path()
    if not docker:
        return {"available": False}
    code, out, err = _run(
        ["docker", "exec", container_id, "nft", "list", "table", "inet", "opensandbox"],
        timeout=30,
    )
    return {
        "available": True,
        "exit": code,
        "lines": len([ln for ln in out.splitlines() if ln.strip()]),
        "sample": out[:1200],
        "stderr": err[:300],
    }


def verify_created(sandbox_id: str, *, expected: dict) -> dict:
    """Return {ok, checks, fatal}. Raises nothing; the caller decides."""
    checks: list[dict] = []

    def add(name: str, passed: bool, expected_text: str, observed) -> None:
        checks.append(
            {"name": name, "pass": bool(passed), "expected": expected_text, "observed": observed}
        )

    docker = docker_path()
    if not docker:
        return {
            "ok": False,
            "fatal": "docker CLI unavailable in the control plane: cannot verify the sandbox was created with the hardened configuration",
            "checks": [],
        }

    containers = _find_containers(sandbox_id)
    add(
        "container_found",
        bool(containers),
        "a container carrying the sandbox id exists",
        containers,
    )
    if not containers:
        return {"ok": False, "fatal": "no container matches this sandbox id", "checks": checks}

    info = None
    for candidate in containers:
        info = _inspect(candidate["id"])
        if info:
            break
    if info is None:
        return {"ok": False, "fatal": "docker inspect returned nothing", "checks": checks}

    host = info.get("HostConfig") or {}
    cfg = info.get("Config") or {}

    add("not_privileged", host.get("Privileged") is not True,
        "Privileged=false", host.get("Privileged"))

    # Docker reports both host-path binds and server-managed NAMED VOLUMES in
    # HostConfig.Binds (`name:/path:rw`). Only host paths are a mount concern;
    # a named volume has no host directory behind it. Distinguish them: a host
    # bind's source is absolute (POSIX) or a Windows drive path.
    binds = list(host.get("Binds") or [])
    host_path_binds = []
    named_volumes = []
    for entry in binds:
        source = str(entry).split(":", 1)[0]
        if source.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", source):
            host_path_binds.append(str(entry))
        else:
            named_volumes.append(str(entry))
    add("no_host_path_binds", not host_path_binds,
        "zero host-directory bind mounts (server-managed named volumes are allowed)",
        {"host_path_binds": host_path_binds, "named_volumes": named_volumes})
    network_mode = str(host.get("NetworkMode") or "")
    add(
        "network_mode_bridge_or_sidecar",
        network_mode == "bridge" or network_mode.startswith("container:"),
        "bridge or shared egress netns (never host/none-with-open-egress)",
        network_mode,
    )
    add("no_new_privileges", any(
        "no-new-privileges" in str(opt) for opt in (host.get("SecurityOpt") or [])
    ), "SecurityOpt contains no-new-privileges", host.get("SecurityOpt"))

    cap_drop = [str(c).replace("CAP_", "") for c in (host.get("CapDrop") or [])]
    missing_drops = [c for c in REQUIRED_CAP_DROPS if c not in cap_drop]
    add("required_caps_dropped", not missing_drops,
        f"CapDrop covers {list(REQUIRED_CAP_DROPS)}", {"cap_drop": cap_drop, "missing": missing_drops})

    pids = host.get("PidsLimit")
    want_pids = expected.get("pids_limit")
    add(
        "pids_limit_applied",
        isinstance(pids, int) and pids > 0 and (want_pids is None or pids <= int(want_pids)),
        f"PidsLimit <= {want_pids}", pids,
    )

    want_mem = expected.get("memory_bytes")
    add(
        "memory_limit_applied",
        isinstance(host.get("Memory"), int) and host.get("Memory") > 0
        and (want_mem is None or int(host["Memory"]) <= int(want_mem)),
        f"Memory <= {want_mem}", host.get("Memory"),
    )

    want_cpus = expected.get("nano_cpus")
    got_nano = host.get("NanoCpus")
    add(
        "cpu_limit_applied",
        isinstance(got_nano, int) and got_nano > 0 and (want_cpus is None or got_nano <= int(want_cpus) * 1.05),
        f"NanoCpus <= {want_cpus}", got_nano,
    )

    storage_opt = host.get("StorageOpt") or {}
    wants_disk = bool(expected.get("require_disk_quota"))
    add(
        "disk_quota_applied",
        (not wants_disk) or bool(storage_opt.get("size")),
        "StorageOpt.size present (disk quota enforced)" if wants_disk else "disk quota not required",
        storage_opt,
    )

    seccomp = host.get("SecurityOpt") or []
    add("seccomp_not_unconfined",
        not any("seccomp=unconfined" in str(s) for s in seccomp),
        "seccomp profile not unconfined", seccomp)

    # The egress sidecar must exist AND its kernel policy table must be populated.
    sidecar = _match_sidecar(sandbox_id)
    add("egress_sidecar_present", sidecar is not None,
        "an egress sidecar container is running for this sandbox", sidecar)
    if sidecar is not None:
        table = _nft_table(sidecar["id"])
        add(
            "egress_nft_policy_installed",
            bool(table.get("available")) and table.get("exit") == 0 and int(table.get("lines") or 0) > 0,
            "nft table inet opensandbox exists with rules (dns+nft really active)",
            table,
        )
    else:
        add("egress_nft_policy_installed", False,
            "nft table inet opensandbox exists with rules",
            "no sidecar to inspect")

    ok = all(c["pass"] for c in checks)
    return {"ok": ok, "fatal": None if ok else "sandbox did not come up with the required controls",
            "checks": checks, "container": {"id": info.get("Id", "")[:12], "name": info.get("Name"),
                                            "image": cfg.get("Image")}}


def enforce(sandbox_id: str, *, expected: dict) -> dict:
    """Verify and raise PolicyViolation when the sandbox is not hardened."""
    result = verify_created(sandbox_id, expected=expected)
    if not result["ok"]:
        failed = [c for c in result.get("checks") or [] if not c["pass"]]
        raise PolicyViolation(
            "refusing to hand over a sandbox whose isolation controls could not be "
            "verified (never silently continue with weaker isolation)",
            detail={"fatal": result.get("fatal"), "failed_checks": failed[:8]},
        )
    return result


def parse_size(text: str) -> int | None:
    """Parse '1Gi'/'512Mi'/'2G' into bytes (None when unparseable)."""
    m = re.fullmatch(r"\s*([0-9.]+)\s*([KMGTPE]i?)?\s*", str(text))
    if not m:
        return None
    number = float(m.group(1))
    unit = (m.group(2) or "").lower()
    factors = {
        "": 1, "k": 10**3, "m": 10**6, "g": 10**9, "t": 10**12,
        "ki": 1024, "mi": 1024**2, "gi": 1024**3, "ti": 1024**4,
    }
    return int(number * factors.get(unit, 1))