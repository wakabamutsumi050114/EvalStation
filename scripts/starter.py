"""Windows interactive front door and non-interactive, scoped setup plans."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from scripts import first_run as guide
from exam_console.try_offline import run as offline

DSH = {"chrome", "node", "dsh"}


def runtime():
    return "portable" if Path(sys.executable).resolve().parent == ROOT / "runtime/python" else "system"


def lite():
    data = guide.detect_quick()
    def add(code, title, ok, hint):
        data["checks"].append(dict(code=code, title=title, ok=ok, hint="" if ok else hint))
    ok = False
    try:
        import ssl
        from exam_console import server, model_control
        from exam_console.quick import make_desk, grade_desk
        _, answer = make_desk("260415")
        ok = offline()["passed"] and grade_desk(answer, json.dumps(answer))["total"] == 100
        ok = ok and all((ROOT / "src/exam_console/static" / f).is_file()
                        for f in ("models.js", "models.css", "mark.svg"))
        ok = ok and (ROOT / "scripts/manage_keys.py").is_file()
    except (ImportError, OSError, ValueError):
        pass
    add("grader", "两套试卷、网页和运行库自检", ok, "请重新完整解压 Windows 便携包。")
    if next(c["ok"] for c in data["checks"] if c["code"] == "port"):
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 18129))
        except OSError:
            add("bind", "本机端口绑定", False, "检查端口 18129 的占用或本机策略。")
    return data


def wsl2(distro):
    ok, raw = guide.probe("wsl.exe", "--list", "--verbose")
    if not ok:
        return False
    text = raw.decode("utf-16-le" if b"\0" in raw else "utf8", errors="replace")
    for line in text.splitlines():
        fields = line.lstrip("\ufeff *\t").split()
        if len(fields) >= 3 and fields[0] == distro and fields[-1] == "2":
            return True
    return False


def safe_to_install():
    return (guide.idle(ROOT) and not (ROOT / "state/rc6/running").exists()
            and not guide.listening(18123) and not guide.listening(18129))


def action(data):
    """One change per approval. Never accept an executable or arguments from the caller."""
    checks = {c["code"]: c["ok"] for c in data["checks"]}
    distro = data.get("distro")
    if not all(checks.get(k) for k in ("folder", "port", "paper", "policy")):
        return None
    if not distro:
        if os.environ.get("EXAM_WSL_DISTRO") or not data.get("wsl_list_ok"):
            return None
        return "ubuntu", "安装 WSL 与 Ubuntu-24.04，可能需要管理员确认、重启和创建 Linux 用户。"
    if not checks.get("wsl2") or not checks.get("mount"):
        return None
    if not checks.get("docker"):
        present = any((Path(os.environ.get(var, "")) / "Docker/Docker/Docker Desktop.exe").exists()
                      for var in ("ProgramFiles", "LOCALAPPDATA"))
        if not present and not guide.probe("wsl.exe","-d",distro,"--exec","which","docker")[0]:
            return "docker", "使用 WinGet 安装 Docker Desktop。需用户确认条款、启动软件和开启 WSL 集成。"
        return None
    if not checks.get("linuxpy"):
        if not guide.probe("wsl.exe", "-d", distro, "--exec", "python3", "-c", "import tomllib")[0]:
            return None
        if distro in ("Ubuntu-24.04", "Ubuntu-26.04", "Ubuntu"):
            return "venv", "在选定 Ubuntu 中通过 sudo apt-get 安装 python3-venv，可能需要本机输入密码。"
        return None
    if not checks.get("sdk") or not checks.get("images"):
        return "sandbox", "安装本目录 OpenSandbox 1.2.1 并拉取镜像 " + ", ".join(guide.assets())
    return None


def assess(mode):
    if mode == "lite":
        data = lite()
    else:
        data = guide.detect(include_dsh=mode == "dsh")
        if mode == "sandbox":
            data["checks"] = [x for x in data["checks"] if x["code"] not in DSH]
        if data["distro"]:
            ok = wsl2(data["distro"])
            data["checks"].append(dict(code="wsl2", title="WSL 2", ok=ok,
                hint="" if ok else "请用 wsl -l -v 确认版本 2。不会自动转换已有发行版。"))
        data["checks"].extend(c for c in lite()["checks"] if c["code"] not in
                              {x["code"] for x in data["checks"]})
    result = dict(schema=1, mode=mode, runtime=runtime(), python=sys.version.split()[0],
                  checks=data["checks"], distro=data.get("distro"), model_calls=0,
                  passed=all(c["ok"] for c in data["checks"]), plan=None)
    if mode != "lite" and not result["passed"] and os.name == "nt" and safe_to_install():
        item = action(data)
        if item:
            code, summary = item
            bound = ("scripts/setup-wsl.sh", "scripts/_runtime.sh", "config/exam-policy.json",
                     "config/opensandbox-server.toml", "scripts/starter.py", "scripts/first_run.py")
            fingerprint = [str(ROOT), mode, code, summary, result["distro"], result["checks"],
                           {k: hashlib.sha256((ROOT / k).read_bytes()).hexdigest() for k in bound}]
            token = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()[:16]
            result["plan"] = dict(action=code, summary=summary, fingerprint=token)
    return result


def execute(data):
    if os.name != "nt" or not safe_to_install():
        return False
    code, distro = data["plan"]["action"], data["distro"]
    if code == "sandbox":
        with contextlib.redirect_stdout(sys.stderr):
            return guide.install(data, confirm=lambda _: "INSTALL")
    wsl = guide.system_tool("wsl.exe")
    winget = Path(os.environ["LOCALAPPDATA"]) / "Microsoft/WindowsApps/winget.exe"
    if code == "ubuntu":
        cmd = [str(wsl), "--install", "-d", "Ubuntu-24.04", "--no-launch"]
    elif code == "docker":
        cmd = [str(winget), "install", "--exact", "--id", "Docker.DockerDesktop", "--source", "winget"]
    elif code == "venv":
        cmd = [str(wsl), "-d", distro, "--exec", "sudo", "apt-get", "install", "python3-venv"]
    else:
        return False
    return subprocess.run(cmd, cwd=ROOT, stdout=sys.stderr).returncode == 0


def agent(mode, apply=None, approval=None):
    current = assess(mode)
    if apply is None and approval is None:
        return current
    plan = current["plan"]
    if not plan or apply != plan["action"] or approval != plan["fingerprint"]:
        return dict(current, passed=False, error="approval_missing_or_stale")
    try:
        installed = execute(current)
    except OSError:
        installed = False
    verified = assess(mode)
    verified["attempt"] = dict(action=apply, command_ok=installed, rechecked=True)
    if not installed:
        verified.update(passed=False, error="install_failed_or_cancelled")
    elif not verified["passed"]:
        verified["status"] = "next_step_required"
    return verified


def report(data):
    for c in data["checks"]:
        if not c["ok"]:
            print("  ·", c["title"], c["hint"])
    if data["passed"]:
        print("本机启动条件通过。未验证模型余额、连通性或真实成绩。")
    if data["plan"]:
        print("下一步", data["plan"]["summary"])


def menu():
    while True:
        print("\nEvalStation  v0.2.0-beta.1   /   " + ("便携" if runtime()=="portable" else "系统")
              + " Python " + sys.version.split()[0])
        print("1  手动测评      复制到 AI 聊天窗口，粘回回答评分")
        print("2  离线体验      运行本机评分示例，不消耗额度")
        print("3  轻量 API      自动发题和判分，无需 Docker，调用可能收费")
        print("4  正式沙箱      带工具考试、依赖检测与安装")
        print("5  密钥管理      只在本机终端录入或移除")
        print("6  ARC 题库      导入本地评分资料")
        choice = input("请选择（回车打开手动测评，0 退出） > ").strip()
        if choice == "0":
            return 0
        if choice in ("", "1"):
            os.startfile(ROOT / "Start-Here.html")
            return 0
        if choice == "2":
            result = offline()
            print("示例通过，满分 100，部分正确 75，错卷已拒绝。" if result["passed"] else "示例失败，请完整解压。")
        elif choice == "3":
            data = assess("lite")
            report(data)
            if data["passed"]:
                print("保持此窗口打开。远程模型保存后，再次双击启动考试，选 5 录入密钥。",flush=True)
                return guide.launch("--lite")
        elif choice == "4":
            mode = input("1 独立 API 沙箱   2 DSH 沙箱   回车返回 > ").strip()
            if mode not in ("1","2"):
                continue
            mode = "sandbox" if mode == "1" else "dsh"
            data = assess(mode)
            report(data)
            if data["passed"]:
                return guide.launch("--models") if mode=="sandbox" else guide.launch()
            plan = data["plan"]
            if plan:
                print("目标", data.get("distro") or "Windows / Ubuntu-24.04")
            if plan and input("同意仅执行上述一步请输入 INSTALL，其他输入返回 > ").strip()=="INSTALL":
                result = agent(mode,plan["action"],plan["fingerprint"])
                print("已复检。" if "attempt" in result else "环境已变化，未执行安装。")
                report(result)
        elif choice == "5":
            subprocess.call([sys.executable, "-X", "utf8", "-B", str(ROOT / "scripts/manage_keys.py")],
                            cwd=ROOT)
        elif choice == "6":
            subprocess.call([sys.executable, "-B", str(ROOT/"scripts/prepare_arc.py")],cwd=ROOT)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent",choices=("lite","sandbox","dsh"))
    parser.add_argument("--apply",choices=("ubuntu","docker","venv","sandbox"))
    parser.add_argument("--approve")
    args = parser.parse_args()
    if not args.agent and (args.apply or args.approve):
        parser.error("--agent is required")
    try:
        if not args.agent:
            return menu()
        data = agent(args.agent,args.apply,args.approve)
    except (OSError, ValueError, KeyError, EOFError, KeyboardInterrupt, subprocess.SubprocessError) as exc:
        data = {"passed":False,"error":type(exc).__name__,"next":"Check extraction and permissions."}
    print(json.dumps(data,ensure_ascii=True))
    return 0 if data["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
