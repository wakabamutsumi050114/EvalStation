"""Repeatable offline release checks with an explicit list of skipped tests."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
NODE = ("lite-ui.mjs", "quick66.mjs", "selector64.cjs", "station-ui.cjs", "examiner-gateway.mjs",
        "proctor-frames.mjs", "proctor-gateway-unit.mjs", "proctor-transcript-unit.mjs")
PYTHON = (("tests/unit", "test*.py"), ("tests/security", "test*.py"),
          ("tests", "test_arc_agi2_package.py"), ("tests", "test_api69.py"))


def layout():
    from build_release import included_files
    inventory = {file.relative_to(ROOT).as_posix() for file in included_files(ROOT)[0]}
    required = {"启动考试.cmd", "scripts/starter.py", "Start-Here.html", "Try-Offline.cmd", "Setup-EvalStation.cmd", "Check-API.cmd",
                "Prepare-ARC.cmd", "scripts/prepare_arc.py", "LICENSE", "THIRD-PARTY.md",
                "Start-API.cmd", "Start-EvalStation.cmd", "Manage-Keys.cmd", "Check-EvalStation.cmd",
                "README.md", "README.zh-CN.md", "SECURITY.md", "AGENTS.md", "验收说明.md"}
    for paper in ("ARC-AGI-2-SMOKE-5", "ARC-AGI-2-PUBLIC"):
        required.update(f"packages/{paper}/{f}" for f in ("SOURCE.md", "LICENSE", "manifest.json"))
    problems = sorted(required - inventory)
    for name in sorted(inventory):
        p = ROOT / name
        if name.endswith(".cmd") and "/" not in name:
            if "v0.2.0-beta.1" not in p.read_text(encoding="ascii"):
                problems.append(name)
        if p.suffix != ".md" or ("/" in name and not name.startswith("docs/")):
            continue
        for link in re.findall(r'\]\(([^)]+)\)', p.read_text(encoding="utf-8-sig")):
            if re.match(r"^[a-zA-Z]+:|#", link):
                continue
            target = (p.parent / link.split("#")[0]).resolve()
            if not target.is_relative_to(ROOT):
                problems.append(name)
                continue
            rel = target.relative_to(ROOT).as_posix()
            if rel not in inventory and not any(x.startswith(rel + "/") for x in inventory):
                problems.append(name)
    return sorted(set(problems))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    issues = layout()
    checks = [{"suite":"layout", "ok":not issues, "review":issues}]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    def run(label, command, unit=False):
        item = {"suite":label, "ok":False}
        checks.append(item)
        try:
            result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True,
                                    timeout=180, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as exc:
            item["error"] = type(exc).__name__
            return
        item["ok"] = result.returncode == 0
        item["exit"] = result.returncode
        if unit:
            log = result.stderr.decode("utf8", "replace")
            count = re.search(r"Ran (\d+) tests? in", log)
            item["total"] = int(count[1]) if count else 0
            item["skipped"] = [line.split(" ",1)[0] for line in log.splitlines() if " ... skipped " in line]
            item["ok"] = item["ok"] and item["total"] > 0
        if not item["ok"]:
            item["retry"] = " ".join(["python" if command[0]==sys.executable else "node"] + command[1:])
    for directory, pattern in PYTHON:
        run(directory+"/"+pattern, [sys.executable,"-B","-m","unittest","discover","-s",directory,"-p",pattern,"-v"], True)
    run("offline", [sys.executable,"-B","scripts/evalstation.py","--try-offline","--json"])
    for f in NODE:
        run(f, [shutil.which("node") or "node", "tests/"+f])
    if os.name == "nt":
        run("windows-launch", [sys.executable,"-B","scripts/evalstation.py","--self-check","--json"])
    summary = dict(passed=all(x["ok"] for x in checks), python_total=sum(x.get("total",0) for x in checks),
                   skipped=[n for x in checks for n in x.get("skipped",[])],
                   windows_run=os.name=="nt", real_sandbox=False, model_calls=0, checks=checks)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        for item in checks:
            print("PASS" if item["ok"] else "FAIL", item["suite"], item.get("retry",""), *item.get("review",[]))
        print("Python tests:", summary["python_total"], "Skipped:", summary["skipped"])
        print("Windows checks:", summary["windows_run"], "Live models and sandbox: not tested")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
