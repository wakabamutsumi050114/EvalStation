"""Generate a validated, shareable exam plan."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from .config import default_plan, validate_plan
from .errors import InvalidConfig
from .resources import assess
from .util import atomic_write_json


def _slug(value: str) -> str:
    text = re.sub(r"[^a-z0-9-]+", "-", value.lower()).strip("-")
    return text or "rc4-exam"


def create_plan(
    project_root: Path,
    *,
    name: str,
    mode: str,
    candidate_count: int,
    package: str | None,
    duration_minutes: int,
    concurrency: int | None,
    credential_ref: str | None,
    proctor_credential_ref: str | None,
    model: str | None,
    output: str | Path,
    force: bool = False,
) -> dict:
    root = Path(project_root).resolve()
    plan = default_plan(name=_slug(name), mode=mode, candidate_count=candidate_count)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    for index, candidate in enumerate(plan["candidates"], 1):
        candidate["id"] = f"{plan['name']}-{stamp}-{index:02d}"
    if package:
        plan["package"] = package
    plan["duration_minutes"] = duration_minutes
    plan["concurrency"] = concurrency or min(candidate_count, 3)
    if credential_ref:
        for candidate in plan["candidates"]:
            candidate["credential_ref"] = credential_ref
    if proctor_credential_ref:
        plan["proctor"]["credential_ref"] = proctor_credential_ref
    if model:
        for candidate in plan["candidates"]:
            candidate["model"] = model
    plan = validate_plan(plan, project_root=root)
    plan["generated_at_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
    plan["resource_assessment"] = assess(plan)

    if mode == "real":
        used = []
        for candidate in plan["candidates"]:
            if (root / "state" / "sessions" / f"{candidate['id']}.json").exists():
                used.append(candidate["id"])
        if used:
            raise InvalidConfig(
                "generated session ids already exist; regenerate the plan",
                detail={"used": used},
                remedy="Session ids are single-use. Run `examctl plan` again to get fresh ids.",
            )

    output_path = Path(output)
    if not output_path.is_absolute():
        output_path = root / output_path
    if output_path.exists() and not force:
        raise InvalidConfig(
            f"plan output already exists: {output_path}",
            remedy="Choose a new --output path or pass --force to overwrite the plan file.",
        )
    atomic_write_json(output_path, plan)
    return {"plan": plan, "plan_path": str(output_path), "resource_assessment": plan["resource_assessment"]}
