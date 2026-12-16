"""RC6 operator queue. Only fixed papers, models and runner arguments are accepted."""
import copy
import hashlib
import json
import os
from pathlib import Path
from .examiner import review, stamp
from .station import _read
from datetime import datetime, timezone
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time

PAPERS = {
    "ARC-AGI-2-SMOKE-5": (5, 6, "c7b7eac21a0d85ef7d98dc9f9a6281cce0b1156edf71bed804398f52f2866639",
                          "8a27da2e3dff2c9ce19661e509031acc51d22c6cb814818221c623f1446a2775"),
    "ARC-AGI-2-PUBLIC": (120, 167, "7e7d361dfac4d6aa6b095263cbddcd78f0b8fdfce099b46f9e819ee5e0ad5760",
                         "e623ea77ee8993928c50c4a5a51d3ed8c75c30e9bb65dcd480140d89f6fa5f9f"),
    "MIDNIGHT-01": (60, 100, "f1facba236c9e4638ac908a30243461f18172da80b9f80ab576e49fccc1b5dff", "bfc0b2490377aaeacb1b3c7822a27fc9727fb7e6fb89f60a70c8b00603f252f4"),
}
MODELS = {"deepseek": "QUEN_API_KEY", "step5": "STEPFUN_API_KEY", "qwen4": "QUEN_API_KEY",
          "qwen38": "QUEN_API_KEY", "kimi31": "CODINGPLAN_API_KEY"}
RUNNER = "tests/harness/run-arc-smoke-five.ps1"


def roots(root):
    yield root


def answer_path(root, paper):
    if paper=="MIDNIGHT-01":
        path = root/"scripts/midnight.py"
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest()==PAPERS[paper][3]:
            return path
        raise ValueError("请恢复原版零点放映室评分器。")
    if paper in PAPERS:
        for base in roots(root):
            path = base / "answer-keys" / paper / "answer-key.json"
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == PAPERS[paper][3]:
                return path
    raise ValueError("未找到与试卷匹配的本地评分答案。")


def pack_ok(root, paper):
    folder = root / "packages" / paper
    h = hashlib.sha256()
    # Existing pins were generated using Windows' case-insensitive path order.
    # Fix the order explicitly while hashing the original names and bytes.
    def pin_order(path):
        parts = path.relative_to(folder).parts
        return tuple(part.lower() for part in parts), parts

    for x in sorted(folder.rglob("*"), key=pin_order):
        if x.is_symlink() or getattr(x.stat(), "st_file_attributes", 0) & 1024:
            return False
        if x.is_file():
            h.update(x.relative_to(folder).as_posix().encode() + b"\0" + hashlib.sha256(x.read_bytes()).digest())
    return h.hexdigest() == PAPERS[paper][2]


def plan(data):
    p, m, t = (data.get(k) for k in ("paper", "models", "minutes"))
    if (not isinstance(p, str) or p not in PAPERS or type(t) is not int or not 5 <= t <= 120
            or not isinstance(m, list) or not 1 <= len(m) <= 5
            or not all(isinstance(v, str) and v in MODELS for v in m) or len(set(m)) != len(m)):
        raise ValueError("请选用内置试卷、1 至 5 个不同模型和 5 至 120 分钟的限时。")
    return dict(paper=p, models=list(m), minutes=t)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    tmp.replace(path)


def read(path):
    try:
        data = json.loads(path.read_bytes())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=.4):
            return True
    except OSError:
        return False


def environment():
    env = os.environ.copy()
    from .discovery import resolve_dsh, chrome
    exe, install = resolve_dsh(env)
    browser = chrome(env)
    env.pop("EVALSTATION_CHROME", None)
    if browser:
        env["EVALSTATION_CHROME"] = str(browser)
    env.update(DSH_NODE_EXECUTABLE=str(exe), DSH_INSTALL_DIR=str(install), PYTHONUTF8="1",
               EXAM_SANDBOX_DOMAIN="127.0.0.1:18123", OPEN_SANDBOX_DOMAIN="127.0.0.1:18123")
    node = Path.home() / ".dsh/tools/re/node"
    if not shutil.which("node.exe") and (node / "node.exe").is_file():
        env["PATH"] = str(node) + os.pathsep + env.get("PATH", "")
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    return env


def shell(root, script, *args):
    return dict(args=["powershell.exe", "-NoProfile", "-NonInteractive", "-File",
                      str(root / script), *args], cwd=root, env=environment(),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def probe(root, script, *args):
    try:
        return subprocess.run(**shell(root, script, *args), timeout=18).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def idle(root):
    for base in roots(root):
        if (base / "state/batch/current.json").exists():
            return False
        for f in (base / "state/sessions").glob("*.json"):
            x = read(f)
            if not x.get("destroyed_at") and x.get("status") != "destroyed":
                return False
    return True


def verified(root, row, paper, summary):
    results = summary.get("results")
    if summary.get("ok") is not True or not isinstance(results, list) or len(results) != 1:
        return None
    r, sid = results[0], row["id"]
    if not isinstance(r,dict) or not isinstance(r.get("score"),dict) or r.get("model_slug") != row["model"] or r.get("session_id") != sid or not all(r.get(k) is True for k in
            ("ok", "on_time", "model_selected", "prompt_sent", "candidate_submitted", "verify_answers_ok", "scoring_ok", "destroy_ok", "residue_ok", "cleanup_ok")):
        return None
    sha = r.get("submission_sha256")
    seal = read(root / "answers" / sid / "submission.json")
    if (not re.fullmatch("[0-9a-f]{64}", str(sha)) or seal.get("authoritative") is not True
            or seal.get("mode") != "candidate" or seal.get("session_id") != sid or seal.get("submission_sha256") != sha):
        return None
    from examctl.session import ExamService
    from examctl.errors import ExamError
    try:
        folder = root/"answers"/sid
        if not (folder/"frozen/predictions.json").is_file():
            return None
        check = ExamService.verify_sealed_directory(folder,sid)
        if not check["ok"] or check["submission_sha256"] != sha or not check["complete"]:
            return None
    except (ExamError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return None
    grade = {}
    for k, n in zip(("tasks", "test_inputs"), PAPERS[paper]):
        value = r["score"].get("passed_" + k)
        if r["score"].get("total_" + k) != n or type(value) is not int or not 0 <= value <= n:
            return None
        grade.update({"passed_" + k: value, "total_" + k: n})
    if paper=="MIDNIGHT-01":
        raw=r["score"]
        profile=raw.get("profile")
        missing=raw.get("unattempted")
        for obj,limits in ((profile,[20]*5),(missing,[20,20,5,5,10])):
            if (not isinstance(obj,dict) or set(obj)!=set("ABCDE") or
                not all(type(obj[k]) is int and 0<=obj[k]<=n for k,n in zip("ABCDE",limits))):
                return None
        if sum(profile.values())!=grade["passed_test_inputs"]:
            return None
        grade.update(profile=profile,unattempted=missing,score=sum(profile.values()),max_score=100)
    return dict(mode="real", ok=True, session_id=sid, submission_sha256=sha,
                model=row["model"], paper=paper, grade=grade)


class Race:
    def __init__(self, root, batch_active):
        self.root, self.batch_active = root, batch_active
        self.folder = root / "state/rc6"
        self.marker = self.folder / "running"
        self.journal = self.folder / "latest.json"
        self.lock = threading.RLock()
        self.checking = threading.Lock()
        self.ticket = self.proc = self.current = None
        self.batch_profiles=[]
        self.operator = secrets.token_hex(8)
        self.run = read(self.journal)
        self.stop = threading.Event()
        self.brief_saved = False

    def active(self):
        return bool(self.current or self.marker.exists())

    def evidence(self, row):
        return self.root / "reports/evidence" / ("arc-session-" + row["id"])

    def status(self):
        with self.lock:
            data = copy.deepcopy(self.run)
            data.pop("api_profiles", None)
            for row in data.get("rows", []):
                if row.get("state") == "running" and self.current:
                    row["deadline"] = read(self.evidence(row) / row["model"] / "timer.json").get("deadline")
            brief = review(self.root, data, self.active() and not self.current)
            for row in data.get("rows", []):
                item = next((r for r in brief["rows"] if r["id"] == row.get("id")), None)
                if item and row.get("state") == "running":
                    row["deadline"] = item.get("deadline")
                if item and item["state"] == "done" and not item["grade"]:
                    row.pop("grade", None)
            return dict(ok=True, brief=brief, brief_saved=self.brief_saved, active=self.active(), interrupted=self.active() and not self.current,
                        stopping=bool(self.current and self.stop.is_set()), run=data)

    def archived(self, batch):
        if not re.fullmatch("[a-f0-9]{16}",batch):
            return {}
        with self.lock:
            if batch == self.run.get("id"):
                return self.status()["brief"]
        run = _read(self.root/"reports/rc6/runs"/(batch+".json"),self.root)
        return review(self.root,run) if run.get("id")==batch else {}

    def history(self):
        # Return only the minimal index. Re-verify the selected report on demand.
        entries = []
        for p in (self.root/"reports/rc6/runs").glob("*.json"):
            if not re.fullmatch("[a-f0-9]{16}",p.stem):
                continue
            run = _read(p,self.root)
            rows, paper = run.get("rows"),run.get("paper")
            if (run.get("id") != p.stem or not isinstance(rows,list) or not 1 <= len(rows) <= 5
                    or not isinstance(paper,str) or paper not in PAPERS):
                continue
            entries.append(dict(batch=p.stem,paper=paper,ended=stamp(run.get("ended")),count=len(rows)))
        return sorted(entries,key=lambda x:x["ended"] or "",reverse=True)[:100]

    def connected(self):
        if os.name != "nt" or not listening(18123):
            return False
        self.folder.mkdir(parents=True, exist_ok=True)
        pointer = self.folder / "server-path"
        pointer.unlink(missing_ok=True)
        if not (self.root / "state/server.env").is_file():
            return False
        return probe(self.root, "scripts/run-examctl.ps1", "server-health") and probe(
            self.root, "scripts/run-examctl.ps1", "prune")

    def checks(self, cfg):
        from scripts.provision_credentials import read_ref, CREDENTIALS_FILENAME, ProvisionError
        items = []
        def check(name, ok, hint):
            items.append(dict(name=name, passed=bool(ok), hint="" if ok else hint))
        paper = cfg["paper"]
        check("试卷完整性", pack_ok(self.root, paper), "重新解压原始 RC6 包，保留 packages 目录。")
        try:
            key = answer_path(self.root, paper)
        except (ValueError, OSError):
            key = None
        if paper=="MIDNIGHT-01":
            check("专用评分器", key, "请从原包恢复 scripts/midnight.py。")
        else:
            check("宿主评分答案", key, "请双击 Prepare-ARC.cmd，在宿主导入官方资料。也可先考《零点放映室》。")
        if "api_profiles" in cfg:
            from .gateway import ready
            from .api_runner import distribution,Halt
            for p in cfg["api_profiles"]:
                check(p["name"],ready(self.root,p),"请运行 Manage-Keys.cmd，核对密钥和服务地址。")
            try:
                enabled=bool(distribution())
            except (Halt,OSError):
                enabled=False
            check("WSL 控制面",enabled,"当前用户无法访问 WSL，请检查安装和权限。")
            free=not self.batch_active() and idle(self.root)
            check("考场空闲",free,"请先完成其他考试。")
            check("沙箱连接 · 18123",enabled and free and self.connected(),"请先连接或启动本目录的沙箱服务。")
            return items
        env = environment()
        install = Path(env["DSH_INSTALL_DIR"])
        dsh = Path(env["DSH_NODE_EXECUTABLE"]).is_file() and ((install / "lib/bin.js").is_file()
              or any(x.name == "app.asar" and x.is_file() for x in install.parents))
        check("DeepSeek Harness", dsh, "请先打开 DeepSeek Harness，再双击 Setup-EvalStation.cmd 检测。")
        from .discovery import supports_node
        check("Node.js", supports_node(env), "请安装 Node.js 或检查 DSH 自带的 Node。")
        check("Chrome", env.get("EVALSTATION_CHROME") and Path(env["EVALSTATION_CHROME"]).is_file(), "请安装 Chrome，或设置 EVALSTATION_CHROME。")
        try:
            doc = (Path(env.get("DSH_HOME") or Path.home() / ".dsh") / CREDENTIALS_FILENAME).read_text(encoding="utf8")
        except (OSError, UnicodeError):
            doc = ""
        for ref in sorted({MODELS[m] for m in cfg["models"]}):
            try:
                found = bool(read_ref(doc, ref))
            except (ValueError, ProvisionError):
                found = False
            check(ref, found, "请在 DSH 中配置对应凭据，无需在此输入密钥。")
        ports = [p + list(MODELS).index(m) for m in cfg["models"] for p in (56299, 9241)]
        free = not self.batch_active() and idle(self.root) and not any(listening(p) for p in ports)
        check("考场空闲", free, "先完成旧批次和未销毁的场次，检查考生与浏览器端口。")
        runner = os.name == "nt" and probe(self.root, RUNNER, "-ProjectDir", str(self.root), "-Paper",
                                          paper, "-OnlyModel", cfg["models"][0], "-WhatIf")
        check("Windows 执行脚本", runner, "请核对 PowerShell 的脚本权限和解压目录。")
        check("沙箱连接 · 18123", free and self.connected(),
              "确认无其他考试。先打开 Docker Desktop 和 WSL，再连接或启动沙箱。检查 WSL 环境与 server.env。")
        return items

    def control(self, body):
        action = body.get("action")
        if action == "stop":
            with self.lock:
                if not self.current or self.run["id"] != body.get("id"):
                    raise ValueError("未找到当前批次。")
                self.stop.set()
                for r in self.run["rows"]:
                    if r["state"] == "running":
                        (self.folder / (r["id"] + ".stop")).touch()
                return self.status()
        if not self.checking.acquire(blocking=False):
            raise ValueError("正在检查，请稍候。")
        try:
            if self.active():
                raise ValueError("有未结束的考试，请查看实时考场。")
            if action == "offline":
                if self.batch_active():
                    raise ValueError("请在空闲考场运行离线自检。")
                from .offline import run_checks
                return run_checks(self.root)
            previous, self.ticket = self.ticket, None
            if action == "service":
                if os.name != "nt" or self.batch_active() or not idle(self.root):
                    raise ValueError("请在 Windows 空闲考场中启动。")
                if not listening(18123) and (not self.proc or self.proc.poll() is not None):
                    (self.folder / "server-path").unlink(missing_ok=True)
                    self.proc = subprocess.Popen(**shell(self.root, "scripts/rc6-server.ps1"))
                    for _ in range(24):
                        if listening(18123) or self.proc.poll() is not None:
                            break
                        time.sleep(.5)
                if not self.connected():
                    raise ValueError("沙箱无法连接。检查 Docker、WSL、依赖和服务凭据，已有服务未重启。")
                return dict(ok=True)
            if body.get("engine")=="api":
                from .model_control import require,profiles
                require(self,body)
                ps=profiles(self,body.get("models"))
                if body.get("expected")!=ps:
                    raise ValueError("模型配置已变化，请刷新并重新预检。")
                paper,minutes=body.get("paper"),body.get("minutes")
                if type(paper)!=str or paper not in PAPERS or type(minutes)!=int or not 5<=minutes<=120:
                    raise ValueError("请选内置卷和 5 至 120 分钟时限。")
                cfg=dict(paper=paper,minutes=minutes,models=[p["id"] for p in ps],api_profiles=ps)
            else:
                cfg = plan(body)
            if action == "start":
                if (not previous or previous[1] != cfg or previous[2] < time.monotonic()
                        or body.get("ticket") != previous[0] or body.get("confirm") != "开考"):
                    raise ValueError("配置已变更或预检已过期，请重新检查后输入“开考”。")
            elif action != "check":
                raise ValueError("不支持此操作。")
            items = self.checks(cfg)
            passed = all(x["passed"] for x in items)
            if action == "check" or not passed:
                token = secrets.token_hex(16) if passed else None
                if passed:
                    self.ticket = token, cfg, time.monotonic() + 300
                return dict(ok=True, checks=items, ticket=token)
            with self.lock:
                self.folder.mkdir(parents=True, exist_ok=True)
                self.marker.touch(exist_ok=False)
                self.stop.clear()
                self.brief_saved = False
                self.current = secrets.token_hex(8)
                self.batch_profiles=cfg.get("api_profiles",[])
                public_cfg={k:v for k,v in cfg.items() if k!="api_profiles"}
                self.run = dict(id=self.current, started=datetime.now(timezone.utc).isoformat(), **public_cfg, rows=[
                    dict(model=m, id="es6-" + secrets.token_hex(8), state="waiting",
                         **({"label":cfg["api_profiles"][i]["name"],"requested_model":cfg["api_profiles"][i]["model"],"effort":cfg["api_profiles"][i]["effort"]} if "api_profiles" in cfg else {}))
                    for i,m in enumerate(cfg["models"])])
                save(self.journal, self.run)
                threading.Thread(target=self.work, daemon=False).start()
                return self.status()
        finally:
            self.checking.release()

    def failed_stage(self, row):
        result = read(self.evidence(row) / row["model"] / "summary.json")
        if row["model"].startswith("api-"):
            from .gateway import ERRORS
            return next((ERRORS[x] for x in result.get("errors",[]) if x in ERRORS),"核对本场证据")
        steps = [("created","创建沙箱"), ("imported","导入试卷"), ("dsh_started","启动考生"),
                 ("model_selected","选择模型"), ("prompt_sent","发送题目"), ("candidate_submitted","等待主动交卷"),
                 ("on_time","已超时"), ("verify_answers_ok","验卷"), ("scoring_ok","评分"), ("destroy_ok","销毁沙箱"),
                 ("residue_ok","残留检查"), ("cleanup_ok","清理临时环境")]
        if not result:
            return "启动或读取场次记录"
        return next((label for flag, label in steps if result.get(flag) is not True), "核对评分记录")

    def publish_brief(self):
        # Only this process's worker publishes files. GET requests never write.
        try:
            brief = review(self.root, self.run)
            directory = self.root / "reports/rc6"
            for item in brief["rows"]:
                save(directory / "examiner" / (item["id"] + ".json"),
                     {**{k:v for k,v in brief.items() if k!="rows"}, "candidate":item})
            save(directory / "examiner-latest.json", brief)
            self.brief_saved = True
        except (OSError, TypeError, ValueError, RuntimeError):
            self.brief_saved = False

    def watch_brief(self, ended):
        while not ended.wait(5):
            with self.lock:
                if ended.is_set():
                    return
                self.publish_brief()

    def work(self):
        ended = threading.Event()
        try:
            threading.Thread(target=self.watch_brief, args=(ended,), daemon=True).start()
            for row in self.run["rows"]:
                with self.lock:
                    if self.stop.is_set():
                        break
                    row["state"] = "running"
                    self.publish_brief()
                    save(self.journal, self.run)
                paper = self.run["paper"]
                report = None
                try:
                    if self.batch_active() or not idle(self.root) or not pack_ok(self.root, paper):
                        raise ValueError()
                    answer_path(self.root, paper)
                    if self.stop.is_set():
                        row["state"] = "skipped"
                        break
                    if self.batch_profiles:
                        from .api_runner import run as run_api
                        from .gateway import registry
                        profile=next(p for p in self.batch_profiles if p["id"]==row["model"])
                        if registry(self.root).get(profile["id"])!=profile:
                            raise ValueError()
                        success=run_api(self.root,row,paper,self.run["minutes"],profile,self.stop)
                    else:
                        args = shell(self.root, RUNNER, "-ProjectDir", str(self.root), "-Ticket", row["id"],
                                     "-OnlyModel", row["model"], "-Paper", paper,
                                     "-MaxMinutesPerModel", str(self.run["minutes"]))
                        success=subprocess.run(**args).returncode == 0
                    if success:
                        report = verified(self.root, row, paper, read(self.evidence(row) / "summary.json"))
                    if report:
                        save(self.root / "reports/rc6" / (row["id"] + "-grade.json"), report)
                except Exception:
                    report = None
                with self.lock:
                    if not report:
                        row["stage"] = self.failed_stage(row)
                        row["state"] = "stopped" if self.stop.is_set() else "failed"
                        break
                    row.update(state="done", grade=report["grade"])
                    save(self.journal, self.run)
        finally:
            ended.set()
            with self.lock:
                for row in self.run["rows"]:
                    if row["state"] == "waiting":
                        row["state"] = "skipped"
                self.run["ended"] = datetime.now(timezone.utc).isoformat()
                save(self.journal, self.run)
                try:
                    save(self.root/"reports/rc6/runs"/(self.current+".json"),self.run)
                except OSError:
                    self.run["archive_failed"] = True
                    save(self.journal,self.run)
                self.publish_brief()
                self.current = None
                self.batch_profiles=[]
                self.marker.unlink(missing_ok=True)
