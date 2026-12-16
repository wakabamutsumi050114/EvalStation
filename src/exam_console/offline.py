"""Paid-model-free acceptance check. No real home, WSL, network or browser."""
from __future__ import annotations
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time

from .race import PAPERS, RUNNER, pack_ok, answer_path

SID = "es6-0000000000000062"
BRIDGE = """[Console]::Error.WriteLine('wsl: localhost NAT warning {ignored}')
if ($args[0] -ne 'status' -or $args[2] -ne 'es6-0000000000000062') { exit 15 }
[Console]::Out.WriteLine('{"ok":true,"status":"active","session_id":"es6-0000000000000062","sandbox_id":"offline"}')
exit 0
"""
# This process never binds a port or opens a connection.
CANDIDATE = r"""
const fs = require('node:fs'),path = require('node:path');
const home = process.env.DSH_HOME;
if(!home || !home.endsWith('dsh-home') || process.env.EXAM_OFFLINE_CANARY)process.exit(21);
const profile = path.join(home,'profiles','exam');
const creds=fs.readFileSync(path.join(home,'.credentials.yaml'),'utf8');
const patch=fs.readFileSync(path.join(profile,'cordis.patch.yml'),'utf8');
if(!creds.includes('SYNTHETIC_ONE') || creds.includes('SYNTHETIC_TWO') ||
   !patch.includes('es6-0000000000000062') || !process.argv.includes('--no-open'))process.exit(22);
fs.writeFileSync(path.join(home,'isolated.ok'),'ok');
console.log('dsh web: http://127.0.0.1:56299/?token='+'offline-only-62');
setTimeout(()=>{},1200);
"""
HINTS = {
    "papers":"请重新解压完整发行包，检查三套内置题包。",
    "launch":"请检查 Windows PowerShell 的脚本权限、Node.js、Python 与当前目录的写入权限。",
    "isolation":"请检查本机的 Windows 文件访问权限和考生模板是否完整。",
    "submission":"请检查目录写入权限和验卷组件。",
    "score":"请检查评分器及本地 Python 版本。",
    "integrity":"合成答卷改动没有被正确拦截，请暂停正式考试并核查验卷组件。",
    "scratch":"请使用有写入权限的本地目录，确认磁盘空间充足。",
}


def expect(condition):
    if not condition:
        raise ValueError("unexpected fixture outcome")


def launcher(root, tmp):
    scripts = tmp/"scripts"
    scripts.mkdir()
    for name in ("start-exam-session-bg.ps1","_candidate_status.ps1","_redact.ps1",
                 "_process_env.ps1","_dsh.ps1","provision_credentials.py",
                 "install-exam-profile.ps1","_wsl.ps1"):
        shutil.copyfile(root/"scripts"/name, scripts/name)
    for name in ("exam-profile/cordis.patch.yml", "exam-gateway/index.js",
                 "exam-gateway/package.json", "exam-gateway/cordis.patch.yml", "exam-gateway/safe-env.js"):
        (tmp/name).parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(root/name,tmp/name)
    (scripts/"run-examctl.ps1").write_bytes(BRIDGE.encode())
    source = tmp/"operator"
    source.mkdir()
    (source/".credentials.yaml").write_bytes(b"refs:\n  LOCAL_ONE: SYNTHETIC_ONE\n  LOCAL_TWO: SYNTHETIC_TWO\n")
    stub = tmp/"fake-runtime"
    (stub/"lib").mkdir(parents=True)
    (stub/"lib/bin.js").write_bytes(CANDIDATE.encode())
    node = shutil.which("node.exe") or str(Path.home()/".dsh/tools/re/node/node.exe")
    expect(Path(node).is_file())
    keep = "PATH PATHEXT SYSTEMROOT WINDIR SYSTEMDRIVE COMSPEC USERPROFILE USERNAME USERDOMAIN APPDATA LOCALAPPDATA TEMP TMP PROGRAMFILES PROGRAMDATA PSModulePath".upper().split()
    env = {k:v for k,v in os.environ.items() if k.upper() in keep}
    env.update(DSH_NODE_EXECUTABLE=node, DSH_INSTALL_DIR=str(stub), DSH_HOME=str(source),
               EXAM_WSL_DISTRO="offline", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
               EXAM_OFFLINE_CANARY="must-not-pass")
    env["PATH"] = str(Path(sys.executable).parent)+os.pathsep+env["PATH"]
    def execute(path, *args):
        return subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-File",str(path),*args],
            cwd=tmp, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            timeout=35, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    plan = execute(root/RUNNER,"-ProjectDir",str(root),"-Paper","ARC-AGI-2-PUBLIC",
                   "-OnlyModel","deepseek","-Ticket",SID,"-WhatIf")
    expect(plan.returncode==0 and b"WHAT-IF" in plan.stdout)
    proc=execute(scripts/"start-exam-session-bg.ps1","-SessionId",SID,"-CredentialRef","LOCAL_ONE",
                 "-CredentialSourceHome",str(source),"-UrlTimeoutSec","8")
    expect(proc.returncode==0 and b"CANDIDATE_URL=" in proc.stdout and b"CANDIDATE_PID=" in proc.stdout)


def isolation(tmp):
    home = tmp/"state/candidates"/SID/"dsh-home"
    expect((home/"isolated.ok").read_bytes()==b"ok")
    expect(b"SYNTHETIC_TWO" not in (home/".credentials.yaml").read_bytes())
    log = (tmp/"state/logs"/("candidate-"+SID+".out.log")).read_bytes()
    expect(b"offline-only-62" not in log and b"token=*" in log)


def fixture_service(directory, predictions, sid=SID):
    """Exercise the same submit and verification implementation with one in-memory file."""
    from examctl.backend import FileEntry
    from examctl.policy import DEFAULT_POLICY_PATH, ExamPolicy
    from examctl.session import ExamService
    from examctl.state import AuditLog, SessionStore

    class MemoryBackend:
        def connect(self, sandbox_id):
            expect(sandbox_id == "fixture")
            return self
        def list_dir(self, path):
            expect(path.rstrip("/") == "/workspace")
            return [FileEntry(path="/workspace/predictions.json",entry_type="File",size=len(predictions))]
        def get_file(self, src):
            expect(src == "/workspace/predictions.json")
            return predictions
        def close(self):
            pass

    state = directory/"state"
    service = ExamService(policy=ExamPolicy.load(DEFAULT_POLICY_PATH), backend=MemoryBackend(),
                          store=SessionStore(state), audit=AuditLog(state), project_root=directory,
                          answers_dir=directory/"answers")
    service.store.save(dict(session_id=sid,sandbox_id="fixture",status="active",image="fixture"))
    return service


def run_checks(root):
    root = Path(root).resolve()
    started = time.monotonic()
    checks = []
    def stage(code, fn):
        try:
            fn()
            checks.append(dict(code=code,passed=True))
            return True
        except Exception:
            checks.append(dict(code=code,passed=False,hint=HINTS[code]))
            return False

    stage("papers",lambda:expect(all(pack_ok(root,p) for p in PAPERS) and answer_path(root,"MIDNIGHT-01")))
    try:
        with tempfile.TemporaryDirectory(prefix="自检 62 ",dir=root) as tmpname:
            tmp=Path(tmpname)
            if os.name=="nt":
                if stage("launch",lambda:launcher(root,tmp)):
                    stage("isolation",lambda:isolation(tmp))
            else:
                checks.append(dict(code="launch",passed=False,hint="Windows 考生启动检查需要在 Windows 运行。"))
            sandbox = tmp/"fixture"
            sandbox.mkdir()
            # These helpers only adapt in-memory files to the production ExamService.
            files = {f"{i:08x}":[[[i]]] for i in range(5)}
            files["00000004"].append([[6]])
            predictions = {**files,"00000004":[[[4]],[[0]]]}
            def submit():
                svc = fixture_service(sandbox,json.dumps(predictions).encode())
                svc.submit(SID)
                checked = svc.verify_answers(SID)
                expect(checked["sealed"] and checked["ok"] and checked["checked"] == 1)
                return svc
            state = []
            if stage("submission",lambda:state.append(submit())):
                frozen = sandbox/"answers"/SID/"frozen/predictions.json"
                def score():
                    scorer = runpy.run_path(str(root/"scripts/score-arc-local.py"))
                    result = scorer["score_predictions"](json.loads(frozen.read_bytes()),files)
                    expect([result[x] for x in ("passed_tasks","total_tasks","passed_test_inputs","total_test_inputs")]==[4,5,5,6])
                stage("score",score)
                def integrity():
                    frozen.write_bytes(b"{}")
                    result=state[0].verify_answers(SID)
                    expect(result.get("ok") is False and result.get("mismatches"))
                stage("integrity",integrity)
    except Exception:
        checks.append(dict(code="scratch",passed=False,hint=HINTS["scratch"]))
    return dict(ok=True,mode="offline",passed=len(checks)==6 and all(x["passed"] for x in checks),
                checks=checks,seconds=round(time.monotonic()-started,1))
