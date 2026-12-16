#!/usr/bin/env python3
"""Provision exactly one DSH credential ref into an isolated DSH_HOME.

The source document is read in memory and never printed. The target document
contains no records and no other provider refs. This is intentionally a small,
dependency-free reader for the scalar `refs` section written by DSH; unsupported
YAML shapes fail closed rather than being copied wholesale.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

REF_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
CREDENTIALS_FILENAME = ".credentials.yaml"


class ProvisionError(RuntimeError):
    pass


def _parse_scalar(text: str, *, line: int) -> str:
    text = text.strip()
    if not text:
        raise ProvisionError(f"empty credential scalar at line {line}")
    if text[0] == '"':
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ProvisionError(f"unsupported quoted scalar at line {line}") from exc
        if not isinstance(value, str):
            raise ProvisionError(f"non-string credential scalar at line {line}")
        return value
    if text[0] == "'":
        if len(text) < 2 or not text.endswith("'"):
            raise ProvisionError(f"unterminated quoted scalar at line {line}")
        return text[1:-1].replace("''", "'")
    # Plain YAML scalars may end with a comment introduced by whitespace + '#'.
    text = re.split(r"\s+#", text, maxsplit=1)[0].rstrip()
    if text in {"|", ">", "|-", ">-", "|+", ">+"}:
        raise ProvisionError(f"block scalar credentials are not supported at line {line}")
    return text


def read_ref(document: str, ref: str) -> str:
    in_refs = False
    found: str | None = None
    for line_no, raw in enumerate(document.splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw[0].isspace():
            in_refs = raw.strip() == "refs:"
            continue
        if not in_refs:
            continue
        match = re.match(r"^\s+([^:]+):\s*(.*)$", raw)
        if match is None:
            raise ProvisionError(f"unsupported refs entry at line {line_no}")
        key = _parse_scalar(match.group(1), line=line_no)
        if key == ref:
            if found is not None:
                raise ProvisionError(f"duplicate credential ref: {ref}")
            found = _parse_scalar(match.group(2), line=line_no)
    if found is None:
        raise ProvisionError(f"credential ref not found: {ref}")
    if not found:
        raise ProvisionError(f"credential ref is empty: {ref}")
    return found


def _windows_sid() -> str | None:
    if os.name != "nt":
        return None
    try:
        proc = subprocess.run(
            ["whoami.exe", "/user", "/fo", "csv", "/nh"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    match = re.search(rb"S-1-[0-9-]+", proc.stdout)
    return match.group(0).decode("ascii") if match else None


def _restrict_windows_acl(path: Path) -> None:
    if os.name != "nt":
        os.chmod(path, 0o600)
        return
    sid = _windows_sid()
    if sid is None:
        raise ProvisionError("cannot resolve current Windows user SID for credential ACL")
    proc = subprocess.run(
        ["icacls.exe", str(path), "/inheritance:r", "/grant:r", f"*{sid}:(F)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0:
        raise ProvisionError("failed to restrict credential file to the current Windows user")


def provision(*, source_home: Path, target_home: Path, ref: str, target_ref: str | None = None,
              check_only: bool = False, force: bool = False) -> dict:
    if not REF_RE.fullmatch(ref):
        raise ProvisionError("invalid source credential ref name")
    target_ref = target_ref or ref
    if not REF_RE.fullmatch(target_ref):
        raise ProvisionError("invalid target credential ref name")
    source_home = source_home.resolve()
    target_home = target_home.resolve()
    if source_home == target_home:
        raise ProvisionError("source and target DSH_HOME must differ")
    source = source_home / CREDENTIALS_FILENAME
    target = target_home / CREDENTIALS_FILENAME
    if not source.is_file():
        raise ProvisionError(f"source credential file not found: {source}")
    try:
        document = source.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ProvisionError(f"cannot read source credential file: {type(exc).__name__}") from exc
    value = read_ref(document, ref)
    result = {
        "ok": True,
        "source_home": str(source_home),
        "target_home": str(target_home),
        "source_ref": ref,
        "target_ref": target_ref,
        "value_present": True,
        "check_only": check_only,
        "emits_secret_values": False,
    }
    if check_only:
        return result
    if target.exists() and not force:
        raise ProvisionError(f"target credential file already exists: {target}")
    target_home.mkdir(parents=True, exist_ok=True)
    rendered = (
        "version: 1\n"
        "records: {}\n"
        "refs:\n"
        f"  {target_ref}: {json.dumps(value, ensure_ascii=False)}\n"
    )
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=target_home,
            prefix=".credentials-", suffix=".tmp", delete=False,
        ) as handle:
            temp_name = handle.name
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        _restrict_windows_acl(Path(temp_name))
        os.replace(temp_name, target)
        temp_name = None
    except ProvisionError:
        raise
    except OSError as exc:
        raise ProvisionError(f"cannot write target credential file: {type(exc).__name__}") from exc
    finally:
        if temp_name is not None:
            try:
                Path(temp_name).unlink()
            except OSError:
                pass
    result["target_file"] = str(target)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Provision one credential ref without printing values")
    parser.add_argument("--source-home", type=Path, required=True)
    parser.add_argument("--target-home", type=Path, required=True)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--target-ref")
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = provision(
            source_home=args.source_home,
            target_home=args.target_home,
            ref=args.ref,
            target_ref=args.target_ref,
            check_only=args.check_only,
            force=args.force,
        )
    except ProvisionError as exc:
        print(json.dumps({"ok": False, "error": str(exc), "emits_secret_values": False}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
