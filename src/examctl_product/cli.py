"""Unified examctl CLI: legacy sandbox commands plus RC4 product commands."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .config import default_plan
from .demo import run_demo
from .doctor import run_doctor
from .errors import InvalidConfig, ProductError
from .grade import grade_demo_report, grade_session
from .plan import create_plan
from .report import build_report
from .runtime import recover_run, run_plan, status_run, stop_run, stop_services, watch_run
from .setup import run_setup

PRODUCT_COMMANDS = {
    "doctor",
    "setup",
    "demo",
    "plan",
    "run",
    "status",
    "recover",
    "grade",
    "report",
    "stop",
    "watch",
}
LEGACY_COMMANDS = {
    "server-health",
    "create",
    "import",
    "exec",
    "put",
    "get",
    "cat",
    "write",
    "export",
    "submit",
    "submission",
    "verify-answers",
    "destroy",
    "verify-residue",
    "verify-isolation",
    "prune",
    "selftest",
}


class ProductParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise InvalidConfig(
            message,
            remedy="Run `examctl --help` or `examctl <command> --help` for the expected arguments.",
        )


def _add_common(parser: argparse.ArgumentParser, *, suppress: bool = False) -> None:
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument("--json", action="store_true", default=default, help="emit one machine-readable JSON object (default)")
    parser.add_argument("--human", action="store_true", default=default, help="emit a concise human-readable summary")
    parser.add_argument("--pretty", action="store_true", default=default, help="pretty-print JSON")
    parser.add_argument("--project", default=default, help="project root (default: this checkout)")
    parser.add_argument("--config", default=default, help="exam plan JSON path")


def build_parser() -> argparse.ArgumentParser:
    parser = ProductParser(
        prog="examctl",
        description="OpenSandbox Exam unified control plane. Legacy sandbox commands remain compatible.",
        epilog=(
            "Examples:\n"
            "  examctl demo --json\n"
            "  examctl doctor --deep --json\n"
            "  examctl plan --mode real --output exam-plan.json\n"
            "  examctl run --config exam-plan.json --dry-run\n"
            "  examctl status --run-id <id>\n\n"
            "Exit codes: 0 success; 4 operation failed; 5 not found; 7 invalid request/config; "
            "8 security check failed; 11 lock busy; 13 confirmation required; 15 control plane unavailable."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_common(parser)
    parser.add_argument("--version", action="version", version=f"examctl {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="diagnose environment, dependencies, policy, and optional service health")
    _add_common(doctor, suppress=True)
    doctor.add_argument("--deep", action="store_true", help="probe Docker daemon and other live dependencies")
    doctor.set_defaults(handler=_cmd_doctor)

    setup = sub.add_parser("setup", help="initialize project-local directories and an example plan")
    _add_common(setup, suppress=True)
    setup.add_argument("--install-deps", action="store_true", help="explicitly install Python deps into the project .venv via WSL")
    setup.add_argument("--install-os-packages", action="store_true", help="explicit opt-in for apt packages (requires --install-deps)")
    setup.add_argument("--distro", default=None, help="WSL distro name (default: EXAM_WSL_DISTRO or Ubuntu)")
    setup.add_argument("--force-plan", action="store_true", help="overwrite config/exam.example.json")
    setup.set_defaults(handler=_cmd_setup)

    demo = sub.add_parser("demo", help="run a zero-cost simulation; no API key, Docker, DSH, network, or paid model")
    _add_common(demo, suppress=True)
    demo.add_argument("--output", default=None, help="demo output directory")
    demo.add_argument("--keep-runtime", action="store_true", help="keep temporary simulated candidate runtime files")
    demo.set_defaults(handler=_cmd_demo)

    plan = sub.add_parser("plan", help="generate a validated exam plan")
    _add_common(plan, suppress=True)
    plan.add_argument("--name", default="rc4-exam")
    plan.add_argument("--mode", choices=["simulation", "real"], default="simulation")
    plan.add_argument("--candidates", type=int, default=2)
    plan.add_argument("--package", default=None)
    plan.add_argument("--duration-minutes", type=int, default=30)
    plan.add_argument("--concurrency", type=int, default=None)
    plan.add_argument("--credential-ref", default=None)
    plan.add_argument("--proctor-credential-ref", default=None)
    plan.add_argument("--model", default=None)
    plan.add_argument("--output", default="exam-plan.json")
    plan.add_argument("--force", action="store_true")
    plan.set_defaults(handler=_cmd_plan)

    run = sub.add_parser("run", help="run a simulation, or prepare a real exam from a plan")
    _add_common(run, suppress=True)
    run.add_argument("--execute", action="store_true", help="actually create real sandboxes/sessions (required for real mode)")
    run.add_argument("--dry-run", action="store_true", help="show the real-run command without changing state")
    run.add_argument("--no-browser", action="store_true", help="do not open candidate browser windows")
    run.add_argument("--start-ai-proctor", action="store_true", help="allow the batch script to send the AI proctor prompt (may call a paid model)")
    run.set_defaults(handler=_cmd_run)

    status = sub.add_parser("status", help="show RC4 run status; with --session, use the legacy sandbox status command")
    _add_common(status, suppress=True)
    status.add_argument("--session", default=None, help="legacy single-session status")
    status.add_argument("--run-id", default=None)
    status.add_argument("--no-metrics", action="store_true")
    status.set_defaults(handler=_cmd_status)

    recover = sub.add_parser("recover", help="reconcile interrupted run evidence and print recovery actions")
    _add_common(recover, suppress=True)
    recover.add_argument("--run-id", default=None)
    recover.add_argument("--clear-stale-lock", action="store_true")
    recover.add_argument("--apply", action="store_true", help="record recovery actions in the journal")
    recover.set_defaults(handler=_cmd_recover)

    grade = sub.add_parser("grade", help="grade a sealed submission or re-read a simulation report")
    _add_common(grade, suppress=True)
    grade.add_argument("--session", default=None)
    grade.add_argument("--demo-report", default=None, help="simulation report.json to grade")
    grade.add_argument("--expected", default=None, help="expected JSON file for generic exact comparison")
    grade.add_argument("--scorer", default=None, help="project-local scorer script (for example answer-keys/<key>/score.py)")
    grade.add_argument("--output", default=None)
    grade.set_defaults(handler=_cmd_grade)

    report = sub.add_parser("report", help="generate JSON and Markdown acceptance reports")
    _add_common(report, suppress=True)
    report.add_argument("--source", required=True, help="demo report.json or RC4 run journal")
    report.add_argument("--output", default=None)
    report.set_defaults(handler=_cmd_report)

    stop = sub.add_parser("stop", help="stop a real run safely, or stop local services")
    _add_common(stop, suppress=True)
    stop.add_argument("--run-id", default=None)
    stop.add_argument("--reason", default=None)
    stop.add_argument("--execute", action="store_true", help="actually seal/destroy/clean; required for state changes")
    stop.add_argument("--services", action="store_true", help="stop operator console and OpenSandbox server")
    stop.set_defaults(handler=_cmd_stop)

    watch = sub.add_parser("watch", help="watch a real run, emit deadline reminders, and teardown at deadline")
    _add_common(watch, suppress=True)
    watch.add_argument("--run-id", required=True)
    watch.add_argument("--interval-seconds", type=int, default=20)
    watch.add_argument("--once", action="store_true")
    watch.set_defaults(handler=_cmd_watch)
    return parser


def _project(args) -> Path:
    return Path(getattr(args, "project", None) or Path(__file__).resolve().parents[2]).resolve()


def _cmd_doctor(args) -> dict:
    return run_doctor(_project(args), deep=args.deep, config_path=args.config)


def _cmd_setup(args) -> dict:
    return run_setup(
        _project(args),
        install_deps=args.install_deps,
        install_os_packages=args.install_os_packages,
        distro=args.distro,
        force_plan=args.force_plan,
    )


def _cmd_demo(args) -> dict:
    return run_demo(_project(args), config_path=args.config, output=args.output, keep_runtime=args.keep_runtime)


def _cmd_plan(args) -> dict:
    return create_plan(
        _project(args),
        name=args.name,
        mode=args.mode,
        candidate_count=args.candidates,
        package=args.package,
        duration_minutes=args.duration_minutes,
        concurrency=args.concurrency,
        credential_ref=args.credential_ref,
        proctor_credential_ref=args.proctor_credential_ref,
        model=args.model,
        output=args.output,
        force=args.force,
    )


def _cmd_run(args) -> dict:
    if args.config:
        from .config import load_plan

        plan = load_plan(args.config, project_root=_project(args))
    else:
        plan = default_plan(name="rc4-demo", mode="simulation", candidate_count=2)
        plan["output_dir"] = "reports/rc4/demo-latest"
    return run_plan(
        _project(args),
        plan,
        execute=args.execute and not args.dry_run,
        no_browser=args.no_browser,
        start_ai_proctor=args.start_ai_proctor,
    )


def _cmd_status(args) -> dict:
    if args.session:
        from examctl.cli import main as legacy_main

        code = legacy_main(["status", "--session", args.session, *(["--no-metrics"] if args.no_metrics else [])])
        if code != 0:
            raise ProductError("LEGACY_STATUS_FAILED", "legacy session status failed", exit_code=code, remedy="Run `examctl doctor --deep`.")
        return {"ok": True, "delegated": "legacy status", "session": args.session}
    return status_run(_project(args), run_id=args.run_id)


def _cmd_recover(args) -> dict:
    return recover_run(_project(args), run_id=args.run_id, clear_stale_lock=args.clear_stale_lock, apply=args.apply)


def _cmd_grade(args) -> dict:
    if args.demo_report:
        report_path = Path(args.demo_report)
        if not report_path.is_absolute():
            report_path = _project(args) / report_path
        return grade_demo_report(report_path)
    if not args.session:
        raise InvalidConfig("grade requires --session or --demo-report")
    root = _project(args)
    result = grade_session(root, args.session, expected=args.expected, scorer=args.scorer, output=args.output)
    # Keep the scorer's own output unchanged. Index only a successful invocation.
    from .util import atomic_write_json
    grade = result["grade"]
    compact = {k: grade[k] for k in ("score", "max_score", "passed_tasks", "total_tasks")
               if type(grade.get(k)) in (int, float) and abs(grade[k]) < 1e12}
    summary = {k: result[k] for k in ("ok", "mode", "session_id", "submission_sha256")}
    summary["grade"] = compact
    try:
        target = root / "reports" / "rc5" / (args.session + "-grade.json")
        if not target.resolve().is_relative_to(root.resolve()) or target.is_symlink():
            raise OSError("unavailable report directory")
        if not result.get("report_path") or Path(result["report_path"]).resolve() != target.resolve():
            atomic_write_json(target, summary)
            result["station_indexed"] = True
        else:
            result["station_indexed"] = False
    except OSError:
        result["station_indexed"] = False
    return result


def _cmd_report(args) -> dict:
    return build_report(_project(args), source=args.source, output=args.output)


def _cmd_stop(args) -> dict:
    if args.services:
        return stop_services(_project(args), execute=args.execute)
    return stop_run(_project(args), run_id=args.run_id, execute=args.execute, reason=args.reason)


def _cmd_watch(args) -> dict:
    return watch_run(_project(args), run_id=args.run_id, interval_seconds=args.interval_seconds, once=args.once)


def _render(payload: dict, *, human: bool, pretty: bool = False) -> None:
    if not human:
        print(json.dumps(payload, ensure_ascii=False, indent=2 if pretty else None, default=str))
        return
    if payload.get("ok"):
        print("OK")
    else:
        print(f"ERROR [{payload.get('error', {}).get('code', 'ERROR')}] {payload.get('error', {}).get('message', '')}")
    for key, value in payload.items():
        if key in {"ok", "error"}:
            continue
        if isinstance(value, (dict, list)):
            print(f"{key}: {json.dumps(value, ensure_ascii=False, default=str)}")
        else:
            print(f"{key}: {value}")
    if not payload.get("ok"):
        for remedy in payload.get("error", {}).get("remedy", []):
            print("Fix: " + remedy)


def _is_product_invocation(raw: list[str]) -> bool:
    if not raw:
        return True
    if raw[0] in {"--help", "-h", "--version"}:
        return True
    # Product global flags may precede the command.
    index = 0
    value_flags = {"--project", "--config"}
    while index < len(raw) and raw[index].startswith("-"):
        flag = raw[index]
        if flag in value_flags:
            index += 2
        else:
            index += 1
    return index < len(raw) and raw[index] in PRODUCT_COMMANDS


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw:
        build_parser().print_help()
        return 0
    if "status" in raw and "--session" in raw:
        from examctl.cli import main as legacy_main

        forwarded = [item for item in raw if item not in {"--json", "--human"}]
        if "--pretty" in forwarded:
            forwarded.remove("--pretty")
            forwarded.insert(0, "--pretty")
        return legacy_main(forwarded)
    if not _is_product_invocation(raw):
        from examctl.cli import main as legacy_main

        # Legacy output is already JSON; --json is accepted as an explicit alias.
        forwarded = [item for item in raw if item != "--json"]
        if "--pretty" in forwarded:
            forwarded.remove("--pretty")
            forwarded.insert(0, "--pretty")
        return legacy_main(forwarded)
    parser = build_parser()
    try:
        args = parser.parse_args(raw)
        result = args.handler(args)
        payload = {"ok": True, **result}
        code = 0
        if payload.get("ok") is False:
            code = 4
            payload.setdefault("error", {"code": "CHECK_FAILED", "message": "one or more checks failed", "remedy": []})
    except ProductError as exc:
        payload = {"ok": False, "error": exc.to_json()}
        code = exc.exit_code
    except KeyboardInterrupt:
        payload = {"ok": False, "error": {"code": "INTERRUPTED", "message": "interrupted", "exit_code": 130, "remedy": ["Run `examctl status` before retrying."]}}
        code = 130
    except Exception as exc:
        payload = {
            "ok": False,
            "error": {
                "code": "INTERNAL",
                "message": f"{type(exc).__name__}: {exc}",
                "exit_code": 4,
                "remedy": ["Run `examctl doctor --json` and inspect the command help."],
            },
        }
        code = 4
    _render(payload, human=bool(getattr(args, "human", False)) and not getattr(args, "json", False), pretty=bool(getattr(args, "pretty", False)))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
