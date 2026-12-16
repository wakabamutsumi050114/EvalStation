"""Exam plan schema, validation, and safe serialization."""

from __future__ import annotations

import copy
from pathlib import Path

from .errors import InvalidConfig
from .util import reject_secret_values, validate_session_id

SCHEMA_VERSION = 1
DEFAULT_REMINDERS = [30, 10, 5]


def default_plan(*, name: str = "rc4-exam", mode: str = "simulation", candidate_count: int = 2) -> dict:
    if mode not in {"simulation", "real"}:
        raise InvalidConfig("mode must be 'simulation' or 'real'")
    if not 1 <= candidate_count <= 50:
        raise InvalidConfig("candidate_count must be between 1 and 50")
    candidates = []
    for index in range(1, candidate_count + 1):
        candidates.append(
            {
                "id": f"{name}-{index:02d}",
                "credential_ref": "" if mode == "simulation" else "QUEN_API_KEY",
                "model": "" if mode == "simulation" else "DeepSeek-V4.1-Flash",
                "reasoning_effort": "" if mode == "simulation" else "high",
                "simulated_behavior": "normal" if index == 1 else "abnormal",
            }
        )
    return {
        "schema": SCHEMA_VERSION,
        "name": name,
        "mode": mode,
        "package": "packages/demo-task-2026",
        "duration_minutes": 30,
        "concurrency": min(candidate_count, 3),
        "base_port": 56299,
        "candidates": candidates,
        "proctor": {
            "enabled": True,
            "credential_ref": "" if mode == "simulation" else "PROCTOR_API_KEY",
            "auto_cut": True,
        },
        "reminders_minutes": list(DEFAULT_REMINDERS),
        "deadline_policy": "seal_partial",
        "resources": {"min_free_memory_gib": 1.0, "estimated_memory_gib_per_candidate": 0.5},
        "output_dir": f"reports/rc4/{name}",
    }


def _require_int(value, field: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidConfig(f"{field} must be an integer")
    if not minimum <= value <= maximum:
        raise InvalidConfig(f"{field} must be between {minimum} and {maximum}")
    return value


def validate_plan(plan: dict, *, project_root: Path | None = None) -> dict:
    if not isinstance(plan, dict):
        raise InvalidConfig("exam plan must be a JSON object")
    plan = copy.deepcopy(plan)
    if plan.get("schema") != SCHEMA_VERSION:
        raise InvalidConfig(
            f"unsupported exam plan schema: {plan.get('schema')!r}",
            remedy=f"Regenerate the plan with `examctl plan` (schema {SCHEMA_VERSION}).",
        )
    reject_secret_values(plan)
    name = plan.get("name")
    if not isinstance(name, str) or not name.strip():
        raise InvalidConfig("name must be a non-empty string")
    plan["name"] = name.strip()
    mode = plan.get("mode")
    if mode not in {"simulation", "real"}:
        raise InvalidConfig("mode must be 'simulation' or 'real'")
    package = plan.get("package")
    if not isinstance(package, str) or not package.strip():
        raise InvalidConfig("package must be a non-empty path")
    plan["package"] = package.strip()
    if project_root is not None and mode == "real":
        package_path = Path(package)
        if not package_path.is_absolute():
            package_path = Path(project_root) / package_path
        if not package_path.exists():
            raise InvalidConfig(
                f"task package does not exist: {package_path}",
                remedy="Run `examctl setup` or point package to an existing directory/ZIP.",
            )
    plan["duration_minutes"] = _require_int(plan.get("duration_minutes"), "duration_minutes", minimum=1, maximum=720)
    plan["concurrency"] = _require_int(plan.get("concurrency"), "concurrency", minimum=1, maximum=50)
    plan["base_port"] = _require_int(plan.get("base_port"), "base_port", minimum=1024, maximum=65500)
    candidates = plan.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise InvalidConfig("candidates must be a non-empty list")
    if len(candidates) > 50:
        raise InvalidConfig("at most 50 candidates are supported by one plan")
    seen: set[str] = set()
    normalized = []
    for index, candidate in enumerate(candidates):
        if not isinstance(candidate, dict):
            raise InvalidConfig(f"candidates[{index}] must be an object")
        session_id = validate_session_id(candidate.get("id", ""))
        if session_id in seen:
            raise InvalidConfig(f"duplicate candidate session id: {session_id}")
        seen.add(session_id)
        item = dict(candidate)
        item["id"] = session_id
        if mode == "real":
            if not item.get("credential_ref"):
                raise InvalidConfig(
                    f"candidate {session_id} needs credential_ref in real mode",
                    remedy="Provision a provider ref in the operator DSH_HOME, then put only its name in the plan.",
                )
            if not item.get("model"):
                raise InvalidConfig(
                    f"candidate {session_id} needs model in real mode",
                    remedy="Set an exact model name from the exam profile roster.",
                )
        else:
            item["credential_ref"] = ""
            item["model"] = ""
            item["reasoning_effort"] = ""
        behavior = item.get("simulated_behavior", "normal")
        if behavior not in {"normal", "abnormal", "stalled"}:
            raise InvalidConfig(f"candidate {session_id} has invalid simulated_behavior")
        item["simulated_behavior"] = behavior
        normalized.append(item)
    plan["candidates"] = normalized
    proctor = plan.get("proctor")
    if not isinstance(proctor, dict):
        raise InvalidConfig("proctor must be an object")
    proctor = dict(proctor)
    proctor["enabled"] = bool(proctor.get("enabled", True))
    proctor["auto_cut"] = bool(proctor.get("auto_cut", True))
    if mode == "real" and proctor["enabled"] and not proctor.get("credential_ref"):
        raise InvalidConfig("proctor.credential_ref is required in real mode when proctor is enabled")
    plan["proctor"] = proctor
    reminders = plan.get("reminders_minutes", DEFAULT_REMINDERS)
    if not isinstance(reminders, list) or any(isinstance(x, bool) or not isinstance(x, int) or x <= 0 for x in reminders):
        raise InvalidConfig("reminders_minutes must be a list of positive integers")
    plan["reminders_minutes"] = sorted(set(reminders), reverse=True)
    if plan["deadline_policy"] not in {"seal_partial", "manual"}:
        raise InvalidConfig("deadline_policy must be 'seal_partial' or 'manual'")
    resources = plan.get("resources")
    if not isinstance(resources, dict):
        raise InvalidConfig("resources must be an object")
    resources = dict(resources)
    try:
        resources["min_free_memory_gib"] = float(resources.get("min_free_memory_gib", 1.0))
        resources["estimated_memory_gib_per_candidate"] = float(resources.get("estimated_memory_gib_per_candidate", 0.5))
    except (TypeError, ValueError) as exc:
        raise InvalidConfig("resource estimates must be numbers") from exc
    if resources["min_free_memory_gib"] < 0 or resources["estimated_memory_gib_per_candidate"] <= 0:
        raise InvalidConfig("resource estimates must be non-negative and memory per candidate must be positive")
    plan["resources"] = resources
    output_dir = plan.get("output_dir")
    if not isinstance(output_dir, str) or not output_dir.strip():
        raise InvalidConfig("output_dir must be a non-empty path")
    plan["output_dir"] = output_dir.strip()
    return plan


def load_plan(path: str | Path, *, project_root: Path) -> dict:
    from .util import read_json

    plan_path = Path(path)
    if not plan_path.is_absolute():
        plan_path = Path(project_root) / plan_path
    if not plan_path.is_file():
        raise InvalidConfig(
            f"exam plan not found: {plan_path}",
            remedy="Run `examctl plan --output exam-plan.json` first.",
        )
    return validate_plan(read_json(plan_path), project_root=project_root)
