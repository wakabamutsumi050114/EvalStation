from pathlib import Path
import json, re, math, secrets, datetime
from examctl.policy import SESSION_ID_RE
from examctl_product.config import default_plan, validate_plan
from examctl_product.errors import ProductError


def _read(path, base):
    try:
        if path.is_symlink() or not path.resolve().is_relative_to(base.resolve()) or path.stat().st_size > 4_000_000:
            return {}
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else {}
    except (ValueError, OSError, RuntimeError, RecursionError):
        return {}


def number(x):
    if type(x) in (int, float) and abs(x) < 1e12 and math.isfinite(x):
        return x


def snapshot(api, req):
    """Return operational metadata only. Do not send answers, prompts or log details."""
    root = api.project_root
    rows = []
    answers = api.service.answers_root
    runs = {}
    for path in sorted((root / "state/rc4/runs").glob("*.json"), reverse=True)[:100]:
        journal = _read(path, root)
        plan = journal.get("plan") or {}
        if not isinstance(plan, dict) or plan.get("mode") != "real":
            continue
        for c in plan.get("candidates") or []:
            if isinstance(c, dict) and isinstance(c.get("id"), str):
                name = str(c.get("model") or "")
                runs.setdefault(c["id"], {
                    "model": name if re.fullmatch(r"[A-Za-z0-9 ._:/+-]{1,80}", name) and not name.startswith("sk-") else "",
                    "deadline": str(journal.get("deadline") or "")[:36] if journal.get("status") == "running" else "",
                })
    for rec in api.sessions_list(req)["sessions"]:
        sid = rec["session_id"]
        if not SESSION_ID_RE.fullmatch(sid):
            continue
        sealed = _read(answers / sid / "submission.json", answers)
        digest = sealed.get("submission_sha256", "")
        known = bool(sealed.get("authoritative") is True and sealed.get("session_id") == sid
                     and re.fullmatch("[a-f0-9]{64}", str(digest)))
        row = {key: rec.get(key) for key in ("session_id", "status", "created_at", "destroyed_at", "exec_calls", "exec_seconds")}
        row.update(runs.get(sid, {}))
        row["state"] = "sealed" if known else ("draft" if rec["answer"]["exported"] else "none")
        row["sha"] = digest if known else None
        row["operator"] = bool(known and sealed.get("mode") == "operator")
        row["count"] = number(sealed.get("file_count")) if known else rec["answer"].get("file_count")
        rows.append(row)
    scores = []
    paths = {f.name: f for folder in ("rc4", "rc5", "rc6")
             for f in (root / "reports" / folder).glob("*-grade.json")}
    for path in sorted(paths.values(), key=lambda f: f.name, reverse=True):
        data = _read(path, root)
        sid = data.get("session_id")
        sha = str(data.get("submission_sha256", ""))
        grade = data.get("grade")
        if (not isinstance(sid, str) or not SESSION_ID_RE.fullmatch(sid) or data.get("mode") != "real"
            or data.get("ok") is not True or not isinstance(grade, dict) or not re.fullmatch("[a-f0-9]{64}", sha)):
            continue
        if path.name != sid + "-grade.json":
            continue
        current = next((r["sha"] for r in rows if r["session_id"] == sid), None)
        match = current == sha if current else None
        if path.parent.name == "rc6":
            from .race import verified, PAPERS, MODELS
            paper, model = data.get("paper"),data.get("model")
            if (type(paper) is not str or paper not in PAPERS or type(model) is not str or model not in MODELS
                    or not re.fullmatch("es6-[0-9a-f]{16}",sid)):
                continue
            summary = _read(root/"reports/evidence"/("arc-session-"+sid)/"summary.json",root)
            match = bool(match and verified(root,{"id":sid,"model":model},paper,summary)==data)
        if match is not True:
            grade = {}
        scores.append(dict(session=sid, sha=sha, model=data.get("model") if data.get("model") in ("deepseek","step5","qwen4","qwen38","kimi31") else "", score=number(grade.get("score", grade.get("passed_tasks"))),
                           maximum=number(grade.get("max_score", grade.get("total_tasks"))), match=match))
    events = []
    for e in api._audit_events(80)[0]:
        action = str(e.get("action", ""))
        sid = str(e.get("session", ""))
        if re.fullmatch(r"[a-zA-Z0-9_.-]{1,60}", action):
            events.append(dict(action=action, session=sid if SESSION_ID_RE.fullmatch(sid) else "",
                               ts=str(e.get("ts", ""))[:40]))
    return {"ok": True, "sessions": rows, "events": sorted(events, key=lambda x: x["ts"], reverse=True),
            "scores": scores, "batch": api.batch.active()}


def plan(api, req):
    """Validate a single-model plan in memory. Never start a job or write a file."""
    from .api import ApiError
    form = req.json()
    count, minutes = form.get("count"), form.get("minutes")
    model, ref, pkg = form.get("model"), form.get("ref"), form.get("package")
    if (type(count) is not int or not 1 <= count <= 5 or type(minutes) is not int
        or not 1 <= minutes <= 720 or not isinstance(model, str)
        or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./_+-]{0,79}", model)
        or model.lower().startswith("sk-") or not isinstance(ref, str)
        or not re.fullmatch(r"[A-Z][A-Z0-9_]{1,45}_API_KEY", ref)
        or not isinstance(pkg, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,80}", pkg)):
        raise ApiError(400, "INVALID_CONFIG", "Check candidate count, model, package, duration and credential reference.")
    name, _ = api._batch_call(lambda: api.batch._validate_package(pkg))
    ident = "es-" + datetime.datetime.now().strftime("%y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    doc = default_plan(name=ident, mode="real", candidate_count=count)
    doc.update(package="packages/" + name, duration_minutes=minutes, concurrency=count)
    for c in doc["candidates"]:
        c.update(credential_ref=ref, model=model)
    try:
        return {"ok": True, "plan": validate_plan(doc, project_root=api.project_root)}
    except ProductError as exc:
        raise ApiError(400, "INVALID_CONFIG", "Plan validation failed") from exc
