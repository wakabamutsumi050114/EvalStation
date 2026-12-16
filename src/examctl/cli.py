"""examctl command line - the only supported entry point for exam operations.

Contract (relied on by tests/acceptance.py):
  * one JSON object per invocation on stdout
  * success: {"ok": true, ...} and exit code 0
  * failure: {"ok": false, "error": {"code","message","detail"}} and exit code != 0
  * never falls back to executing anything on the host
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .errors import ExamError, InvalidRequest, SandboxUnavailable
from .osb_backend import OpenSandboxBackend
from .policy import DEFAULT_POLICY_PATH, ExamPolicy
from .session import ExamService
from .state import AuditLog, SessionStore

DEFAULT_DOMAIN = "127.0.0.1:18123"


class ExamArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise InvalidRequest(message)


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _build_parser() -> argparse.ArgumentParser:
    parser = ExamArgumentParser(
        prog="examctl",
        description="OpenSandbox exam sandbox control (files/commands only run inside the sandbox)",
    )
    parser.add_argument("--policy", default=str(DEFAULT_POLICY_PATH), help="exam policy JSON path")
    parser.add_argument("--state-dir", default=None, help="state directory (default: <project>/state)")
    parser.add_argument(
        "--answers-dir",
        default=os.environ.get("EXAM_ANSWERS_DIR") or None,
        help="answers directory (default: <project>/answers; env EXAM_ANSWERS_DIR)",
    )
    parser.add_argument("--domain", default=None,
                        help="OpenSandbox server host:port (explicit value overrides endpoint env vars)")
    parser.add_argument("--protocol", default=os.environ.get("EXAM_SANDBOX_PROTOCOL", "http"),
                        choices=["http", "https"])
    parser.add_argument("--pretty", action="store_true", help="pretty-print the JSON result")
    parser.add_argument("--version", action="version", version=f"examctl {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("server-health", help="probe the OpenSandbox server")
    p.set_defaults(func=_cmd_server_health)

    p = sub.add_parser("create", help="create a fresh exam sandbox")
    p.add_argument("--session", required=True)
    p.add_argument("--image", default=None)
    p.set_defaults(func=_cmd_create)

    p = sub.add_parser("status", help="show session status")
    p.add_argument("--session", required=True)
    p.add_argument("--no-metrics", action="store_true")
    p.set_defaults(func=_cmd_status)

    p = sub.add_parser("import", help="upload a public task package through the SDK")
    p.add_argument("--session", required=True)
    p.add_argument("--package", required=True)
    p.add_argument("--include-hidden", action="store_true")
    p.set_defaults(func=_cmd_import)

    p = sub.add_parser("exec", help="run a command inside the sandbox")
    p.add_argument("--session", required=True)
    p.add_argument("--cwd", default=None)
    p.add_argument("--timeout", type=int, default=None)
    p.add_argument("--shell", action="store_true", help="join the argv and run via /bin/sh -c")
    p.add_argument("--env", action="append", default=[], metavar="K=V")
    p.add_argument("argv", nargs=argparse.REMAINDER)
    p.set_defaults(func=_cmd_exec)

    p = sub.add_parser("put", help="upload one host file into the sandbox")
    p.add_argument("--session", required=True)
    p.add_argument("--src", required=True)
    p.add_argument("--dest", required=True)
    p.set_defaults(func=_cmd_put)

    p = sub.add_parser("get", help="download one file from the sandbox")
    p.add_argument("--session", required=True)
    p.add_argument("--src", required=True)
    p.add_argument("--dest", required=True)
    p.set_defaults(func=_cmd_get)

    p = sub.add_parser("cat", help="read one sandbox file inline")
    p.add_argument("--session", required=True)
    p.add_argument("--src", required=True)
    p.add_argument("--max-bytes", type=int, default=None)
    p.set_defaults(func=_cmd_cat)

    p = sub.add_parser("write", help="write one sandbox file from stdin ('-' ) or --content")
    p.add_argument("--session", required=True)
    p.add_argument("--dest", required=True)
    p.add_argument("--content", default="-", help="'-' reads stdin")
    p.set_defaults(func=_cmd_write)

    p = sub.add_parser("export", help="export the answer sheet to the trusted host side (DRAFT)")
    p.add_argument("--session", required=True)
    p.add_argument("--allow-partial", action="store_true",
                   help="accept an incomplete/empty export (logged as incomplete)")
    p.set_defaults(func=_cmd_export)

    p = sub.add_parser(
        "submit",
        help="seal the answer sheet into the single authoritative submission (freeze + sha256)",
    )
    p.add_argument("--session", required=True)
    p.add_argument("--reason", default=None,
                   help="operator seal: freeze the existing draft as-is (audited); also required with --reopen")
    p.add_argument("--allow-empty", action="store_true",
                   help="allow sealing an empty answer sheet (abnormal case; audited)")
    p.add_argument("--reopen", action="store_true",
                   help="archive the current sealed artifact under revisions/<ts>/ and seal again")
    p.set_defaults(func=_cmd_submit)

    p = sub.add_parser("submission", help="describe the sealed submission (grading entry point)")
    p.add_argument("--session", required=True)
    p.set_defaults(func=_cmd_submission)

    p = sub.add_parser("verify-answers", help="re-verify an exported answer sheet on the host")
    p.add_argument("--session", required=True)
    p.set_defaults(func=_cmd_verify_answers)

    p = sub.add_parser("destroy", help="destroy the sandbox and verify it is gone")
    p.add_argument("--session", required=True)
    p.add_argument("--force-reason", default=None,
                   help="destroy even without an exported answer sheet; the reason is audited")
    p.set_defaults(func=_cmd_destroy)

    p = sub.add_parser("verify-residue", help="prove nothing is left of a session")
    p.add_argument("--session", required=True)
    p.set_defaults(func=_cmd_verify_residue)

    p = sub.add_parser("verify-isolation", help="run in-sandbox isolation probes")
    p.add_argument("--session", required=True)
    p.add_argument("--mock-service", default=None, help="host:port of the mock service for evidence")
    p.set_defaults(func=_cmd_verify_isolation)

    p = sub.add_parser("prune", help="list (and optionally destroy) orphaned exam sandboxes")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--force-confirm", default=None,
                   help="must be DESTROY-ORPHANS when --apply would destroy sandboxes")
    p.set_defaults(func=_cmd_prune)

    p = sub.add_parser("selftest", help="offline self-checks: policy invariants + no-host-fallback audit")
    p.set_defaults(func=_cmd_selftest)

    return parser


# --------------------------------------------------------------------- helpers
def _resolve_endpoint(args) -> tuple[str, str]:
    """Server endpoint resolution, most explicit wins.

    Order: --domain/--protocol, then EXAMCTL_SERVER_URL / OPENSANDBOX_SERVER_URL
    (accepts either host:port or a full URL), then EXAM_SANDBOX_DOMAIN.
    The env overrides exist so an acceptance run can point examctl at a dead
    port and prove there is no host-side fallback.
    """
    if args.domain:
        return args.domain.rstrip("/"), args.protocol
    raw = (
        os.environ.get("EXAMCTL_SERVER_URL")
        or os.environ.get("OPENSANDBOX_SERVER_URL")
        or ""
    ).strip()
    if raw:
        if "://" in raw:
            scheme, rest = raw.split("://", 1)
            return rest.rstrip("/"), (scheme or args.protocol)
        return raw.rstrip("/"), args.protocol
    return os.environ.get("EXAM_SANDBOX_DOMAIN", DEFAULT_DOMAIN).rstrip("/"), args.protocol


def build_service(
    *,
    policy_path: str | Path | None = None,
    state_dir: str | Path | None = None,
    answers_dir: str | Path | None = None,
    domain: str | None = None,
    protocol: str = "http",
    project_root: str | Path | None = None,
) -> ExamService:
    """Build the trusted-side service. The single factory for every entry point.

    Both the CLI and the operator console (`exam_console`) go through this
    function, so policy loading, the API-key hookup and the state/audit layout
    can never drift between the two frontends.
    """
    root = Path(project_root) if project_root else _project_root()
    policy = ExamPolicy.load(Path(policy_path) if policy_path else DEFAULT_POLICY_PATH)
    state = Path(state_dir) if state_dir else root / "state"
    answers = Path(answers_dir) if answers_dir else None
    api_key = (
        os.environ.get("OPEN_SANDBOX_API_KEY")
        or os.environ.get("OPENSANDBOX_SERVER_API_KEY")
    )
    backend = OpenSandboxBackend(
        domain=domain or os.environ.get("EXAM_SANDBOX_DOMAIN", DEFAULT_DOMAIN),
        api_key=api_key,
        protocol=protocol,
    )
    return ExamService(
        policy=policy,
        backend=backend,
        store=SessionStore(state),
        audit=AuditLog(state),
        project_root=root,
        answers_dir=answers,
    )


def _service(args) -> ExamService:
    domain, protocol = _resolve_endpoint(args)
    return build_service(
        policy_path=args.policy,
        state_dir=args.state_dir,
        answers_dir=getattr(args, "answers_dir", None),
        domain=domain,
        protocol=protocol,
    )


def _parse_env(pairs: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in pairs:
        if "=" not in item:
            raise InvalidRequest(f"--env expects K=V, got {item!r}")
        k, v = item.split("=", 1)
        out[k.strip()] = v
    return out


def _strip_remainder(argv: list[str]) -> list[str]:
    if argv and argv[0] == "--":
        return argv[1:]
    return argv


# -------------------------------------------------------------------- commands
def _cmd_server_health(args, svc: ExamService) -> dict:
    result = svc.backend.health()
    if not result.get("healthy"):
        raise SandboxUnavailable(
            "OpenSandbox server health check failed", detail=result
        )
    return result


def _cmd_create(args, svc: ExamService) -> dict:
    return svc.create(args.session, image=args.image)


def _cmd_status(args, svc: ExamService) -> dict:
    return svc.status(args.session, with_metrics=not args.no_metrics)


def _cmd_import(args, svc: ExamService) -> dict:
    return svc.import_package(args.session, Path(args.package), include_hidden=args.include_hidden)


def _cmd_exec(args, svc: ExamService) -> dict:
    argv = _strip_remainder(args.argv)
    if not argv:
        raise InvalidRequest("no command given after '--'")
    return svc.exec(
        args.session,
        argv,
        cwd=args.cwd,
        timeout_seconds=args.timeout,
        shell=args.shell,
        env=_parse_env(args.env),
    )


def _cmd_put(args, svc: ExamService) -> dict:
    return svc.put(args.session, Path(args.src), args.dest)


def _cmd_get(args, svc: ExamService) -> dict:
    return svc.get(args.session, args.src, Path(args.dest))


def _cmd_cat(args, svc: ExamService) -> dict:
    return svc.cat(args.session, args.src, max_bytes=args.max_bytes)


def _cmd_write(args, svc: ExamService) -> dict:
    if args.content == "-":
        content = sys.stdin.read()
    else:
        content = args.content
    return svc.write_text(args.session, args.dest, content)


def _cmd_export(args, svc: ExamService) -> dict:
    return svc.export(args.session, allow_partial=args.allow_partial)


def _cmd_submit(args, svc: ExamService) -> dict:
    return svc.submit(
        args.session,
        reason=args.reason,
        allow_empty=args.allow_empty,
        reopen=args.reopen,
    )


def _cmd_submission(args, svc: ExamService) -> dict:
    return svc.submission(args.session)


def _cmd_verify_answers(args, svc: ExamService) -> dict:
    return svc.verify_answers(args.session)


def _cmd_destroy(args, svc: ExamService) -> dict:
    return svc.destroy(args.session, force_reason=args.force_reason)


def _cmd_verify_residue(args, svc: ExamService) -> dict:
    return svc.verify_residue(args.session)


def _cmd_verify_isolation(args, svc: ExamService) -> dict:
    return svc.verify_isolation(args.session, mock_service=args.mock_service)


def _cmd_prune(args, svc: ExamService) -> dict:
    return svc.prune(apply=args.apply, force_confirm=args.force_confirm)


# Patterns are assembled from fragments on purpose: this module is itself
# scanned, and a literal would otherwise match its own rule table.
FORBIDDEN_CALL_PATTERNS = (
    "sub" + "process.run(",
    "sub" + "process.Popen(",
    "sub" + "process.call(",
    "sub" + "process.check_output(",
    "from " + "sub" + "process import",
    "os." + "system(",
    "os." + "popen(",
    "os." + "exec",
    "pty." + "spawn(",
    "shutil." + "which(",
    "ctypes" + ".",
    "winreg" + ".",
)
# Reviewed exceptions:
#   hostinspect.py - fixed-argv, read-only docker inspection for residue checks
#   probes.py      - the string it carries is executed *inside* the sandbox
HOST_EXEC_ALLOWLIST = {"hostinspect.py", "probes.py"}


def _check_server_config() -> dict:
    """Parse the server TOML for real and assert the security-relevant values.

    A text/substring check would pass on a commented-out line (this happened
    once: an encoding round-trip swallowed three keys), so this parses the file
    the same way the server does and then asserts the parsed values.
    """
    import tomllib

    path = _project_root() / "config" / "opensandbox-server.toml"
    raw = path.read_bytes()
    result = {"path": str(path), "bom": raw.startswith(b"\xef\xbb\xbf")}
    if result["bom"]:
        return {
            "name": "server_config_invariants",
            "pass": False,
            "observed": {**result, "error": "file starts with a UTF-8 BOM; tomllib would reject it"},
        }
    try:
        cfg = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        return {
            "name": "server_config_invariants",
            "pass": False,
            "observed": {**result, "error": f"{type(exc).__name__}: {exc}"},
        }

    expected = {
        ("server", "host"): "127.0.0.1",
        ("docker", "network_mode"): "bridge",
        ("docker", "publish_host"): "127.0.0.1",
        ("egress", "mode"): "dns+nft",
    }
    problems = []
    for (section, key), want in expected.items():
        got = (cfg.get(section) or {}).get(key)
        if got != want:
            problems.append(f"{section}.{key}={got!r} (expected {want!r})")
    if not (cfg.get("egress") or {}).get("image"):
        problems.append("egress.image is missing (create with networkPolicy would 400)")
    if (cfg.get("storage") or {}).get("allowed_host_paths") != []:
        problems.append("storage.allowed_host_paths must be [] (reject all host mounts)")
    if (cfg.get("docker") or {}).get("sandbox_binds") not in ([], None):
        problems.append("docker.sandbox_binds must be empty (server-injected binds bypass the allowlist)")
    if (cfg.get("docker") or {}).get("no_new_privileges") is not True:
        problems.append("docker.no_new_privileges must be true")
    pids = (cfg.get("docker") or {}).get("pids_limit")
    if not isinstance(pids, int) or pids <= 0 or pids > 512:
        problems.append(f"docker.pids_limit={pids!r} is missing or too generous for an exam")
    seccomp = (cfg.get("docker") or {}).get("seccomp_profile")
    if seccomp in ("unconfined",):
        problems.append("docker.seccomp_profile must not be unconfined")

    return {
        "name": "server_config_invariants",
        "pass": not problems,
        "observed": {
            **result,
            "parsed": {
                "server.host": (cfg.get("server") or {}).get("host"),
                "server.port": (cfg.get("server") or {}).get("port"),
                "egress.mode": (cfg.get("egress") or {}).get("mode"),
                "egress.image": (cfg.get("egress") or {}).get("image"),
                "docker.network_mode": (cfg.get("docker") or {}).get("network_mode"),
                "docker.publish_host": (cfg.get("docker") or {}).get("publish_host"),
                "docker.pids_limit": pids,
                "docker.no_new_privileges": (cfg.get("docker") or {}).get("no_new_privileges"),
                "storage.allowed_host_paths": (cfg.get("storage") or {}).get("allowed_host_paths"),
                "docker.sandbox_binds": (cfg.get("docker") or {}).get("sandbox_binds"),
            },
            "problems": problems,
        },
    }


def run_selftest(svc: ExamService) -> dict:
    """Offline self-checks shared by `examctl selftest` and the console API."""
    checks: list[dict] = []
    policy = svc.policy
    checks.append(
        {
            "name": "policy_loads_and_validates",
            "pass": True,
            "observed": {
                "policy_version": policy.version,
                "image": policy.image,
                "limits": policy.limits.as_resource_dict(),
                "network_default_action": (policy.raw.get("network") or {}).get("default_action"),
            },
        }
    )

    src_root = Path(__file__).resolve().parent
    offenders = []
    scanned = []
    # Scan ALL modules except the reviewed allowlist: a new module must not be
    # able to sneak a host-exec primitive in because nobody added it to a list.
    for path in sorted(src_root.rglob("*.py")):
        relative = path.relative_to(src_root).as_posix()
        if path.name in HOST_EXEC_ALLOWLIST:
            continue
        scanned.append(relative)
        text = path.read_text(encoding="utf-8")
        for pattern in FORBIDDEN_CALL_PATTERNS:
            if pattern in text:
                offenders.append({"file": path.name, "pattern": pattern})
    checks.append(
        {
            "name": "no_host_exec_in_adapter",
            "pass": not offenders,
            "observed": {
                "scanned": scanned,
                "offenders": offenders,
                "allowlisted": sorted(HOST_EXEC_ALLOWLIST),
            },
        }
    )
    # Expose the server-config verdict both as a list entry (human view) and as a
    # named top-level key (machine view). External verifiers look up the key by
    # name, so the shape matters as much as the content.
    config_check = _check_server_config()
    checks.append(config_check)

    # The networking invariant that is easiest to lose silently.
    allowed = [r for r in (policy.raw.get("network") or {}).get("approved_hosts") or []]
    checks.append(
        {
            "name": "network_default_deny",
            "pass": (policy.raw.get("network") or {}).get("default_action") == "deny",
            "observed": {"default_action": (policy.raw.get("network") or {}).get("default_action"),
                         "approved_hosts": allowed},
        }
    )
    checks.append(
        {
            "name": "no_host_mounts_enabled",
            "pass": not policy.raw.get("allow_host_mounts"),
            "observed": {"allow_host_mounts": policy.raw.get("allow_host_mounts")},
        }
    )
    return {
        "ok": all(c["pass"] for c in checks),
        "checks": checks,
        "server_config_invariants": config_check,
        "version": __version__,
    }


def _cmd_selftest(args, svc: ExamService) -> dict:
    return run_selftest(svc)


# ------------------------------------------------------------------------ main
def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except InvalidRequest as exc:
        payload = {"ok": False, "error": exc.to_json()}
        code = exc.exit_code
        args = None
    try:
        if args is None:
            pass
        else:
            svc = _service(args)
            result = args.func(args, svc)
            payload = {"ok": True, **result}
            code = 0
            if not result.get("ok", True):
                if args.command == "selftest":
                    payload = {"ok": False, "result": result}
                    code = 1
                else:
                    payload = {"ok": False, "result": result}
                    code = 4
    except ExamError as exc:
        payload = {"ok": False, "error": exc.to_json()}
        code = exc.exit_code
    except KeyboardInterrupt:
        payload = {"ok": False, "error": {"code": "INTERRUPTED", "message": "interrupted"}}
        code = 130
    except Exception as exc:  # noqa: BLE001 - last resort, still never falls back to host
        payload = {
            "ok": False,
            "error": {"code": "INTERNAL", "message": f"{type(exc).__name__}: {exc}"},
        }
        code = 1

    if getattr(args, "pretty", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print(json.dumps(payload, ensure_ascii=False, default=str))
    return code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())