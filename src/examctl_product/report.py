"""Human and machine reports for demo and real runs."""

from __future__ import annotations

from pathlib import Path

from .errors import InvalidConfig, NotFound
from .util import atomic_write_json, read_json, redact_url


def build_report(project_root: Path, *, source: str | Path, output: str | Path | None = None) -> dict:
    root = Path(project_root).resolve()
    source_path = Path(source)
    if not source_path.is_absolute():
        source_path = root / source_path
    if not source_path.is_file():
        raise NotFound(
            f"report source not found: {source_path}",
            remedy="Run `examctl demo` or `examctl run` first, or pass --source to an existing report.json/journal.json.",
        )
    document = read_json(source_path)
    if "candidates" not in document:
        raise InvalidConfig("report source must contain a candidates list")

    candidates = []
    for item in document.get("candidates", []):
        candidates.append(
            {
                "session_id": item.get("session_id") or item.get("id"),
                "status": item.get("status"),
                "seal_mode": item.get("seal_mode"),
                "submission_sha256": item.get("submission_sha256"),
                "grade": item.get("grade"),
                "verify": item.get("verify"),
                "url": redact_url(item["url"]) if item.get("url") else None,
            }
        )
    summary = {
        "ok": bool(document.get("ok")),
        "name": document.get("name"),
        "mode": document.get("mode"),
        "real_sandbox": document.get("real_sandbox", document.get("mode") == "real"),
        "security_validation": document.get("security_validation", False),
        "model_calls": document.get("model_calls"),
        "candidate_count": len(candidates),
        "candidates": candidates,
        "interventions": document.get("interventions", []),
        "source": str(source_path),
        "note": document.get("note"),
    }
    output_path = Path(output) if output else source_path.with_name("acceptance-report.json")
    if not output_path.is_absolute():
        output_path = root / output_path
    atomic_write_json(output_path, summary)
    lines = [
        f"# {summary['name'] or 'Exam'} 考试报告",
        "",
        f"- 模式：{summary['mode']}",
        f"- 真实沙箱：{summary['real_sandbox']}",
        f"- 安全隔离验证：{summary['security_validation']}",
        f"- 模型调用：{summary['model_calls']}",
        f"- 考生数：{summary['candidate_count']}",
        f"- 干预次数：{len(summary['interventions'])}",
        "",
        "| 考生 | 状态 | 封存 | 分数 | 复核 |",
        "|---|---|---|---:|---|",
    ]
    for item in candidates:
        grade = item.get("grade") or {}
        verify = item.get("verify") or {}
        score = f"{grade.get('score', '?')}/{grade.get('max_score', '?')}" if grade else "-"
        lines.append(
            f"| {item['session_id']} | {item.get('status') or '-'} | {item.get('seal_mode') or '-'} | {score} | {'PASS' if verify.get('ok') else '-'} |"
        )
    if summary["note"]:
        lines.extend(["", "> " + str(summary["note"])])
    markdown_path = output_path.with_suffix(".md")
    markdown_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    summary["report_path"] = str(output_path)
    summary["markdown_path"] = str(markdown_path)
    return summary
