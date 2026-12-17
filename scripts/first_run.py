"""Guided Windows setup. Probe by default. No model, credential or OS package access."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/"src")]
from exam_console.race import environment, pack_ok, answer_path, listening, idle
from exam_console.discovery import supports_node


def system_tool(name):
    if os.name != "nt":
        return name
    system = Path(os.environ["SystemRoot"]) / "System32"
    return str(system / {"wsl.exe": "wsl.exe",
                         "powershell.exe": "WindowsPowerShell/v1.0/powershell.exe"}[name])


def probe(*cmd,timeout=12):
    try:
        p=subprocess.run([system_tool(cmd[0]), *cmd[1:]],cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL,timeout=timeout)
        return p.returncode==0,p.stdout
    except (subprocess.TimeoutExpired,OSError):
        return False,b""


def choose(data, requested=None):
    lines=data.decode("utf-16" if b"\0" in data else "utf-8-sig",errors="replace").splitlines()
    names=[line.strip().lstrip("\ufeff") for line in lines]
    names=[x for x in names if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}",x)
           and not x.lower().startswith("docker-desktop")]
    if requested:
        return requested if requested in names else None
    return next((x for x in ("Ubuntu-24.04","Ubuntu-22.04","Ubuntu") if x in names),
                names[0] if names else None)


def drive_path(root):
    if not re.fullmatch("[A-Za-z]:",root.drive):
        raise ValueError("请解压到本机盘符下的文件夹。")
    return "/mnt/"+root.drive[0].lower()+root.as_posix()[2:]


def assets():
    cfg=tomllib.loads((ROOT/"config/opensandbox-server.toml").read_text(encoding="utf8"))
    image=json.loads((ROOT/"config/exam-policy.json").read_bytes())["image"]
    values=[cfg["runtime"]["execd_image"],cfg["egress"]["image"],image]
    if not all(re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9./:_-]+",x) for x in values):
        raise ValueError("镜像名有误。")
    return values


def detect_quick():
    """Check only the API mini-test launcher; don't probe the formal toolchain."""
    checks = []
    def add(code, title, ok, hint):
        checks.append(dict(code=code, title=title, ok=ok, hint="" if ok else hint))

    writable = False
    if os.name == "nt" and re.fullmatch("[A-Za-z]:", ROOT.drive):
        try:
            with tempfile.TemporaryFile(dir=ROOT):
                writable = True
        except OSError:
            pass
    add("folder", "Windows 本地可写目录", writable, "在 Windows 本机盘符下完整解压；其他系统可先打开 Start-Here.html。")
    add("python", "Python 3.11 或更新", sys.version_info >= (3, 11), "安装 Python 3.11 或更新；手动测评不需要 Python。")
    add("files", "启动文件齐全",
        all((ROOT / name).is_file() for name in ("Start-Here.html", "Start-API.cmd", "scripts/evalstation.py", "src/exam_console/static/models.html")),
        "完整解压整个发布包，不要只拷贝单个启动文件。")
    add("port", "控制台端口 18129", not listening(18129), "如果已有控制台，请回到原窗口核对版本；不要重复启动。")
    ready = all(x["ok"] for x in checks)
    return dict(schema=1, scope="api-quick-prerequisites", checks=checks,
                passed=ready, model_called=False, real_sandbox=False)


def detect(include_dsh=True):
    checks=[]
    def add(code,title,ok,hint):
        checks.append(dict(code=code,title=title,ok=ok,hint="" if ok else hint))
    quick = detect_quick()
    env=environment() if include_dsh else os.environ
    try:
        with tempfile.TemporaryFile(dir=ROOT):
            pass
        writable=bool(re.fullmatch("[A-Za-z]:",ROOT.drive))
    except OSError:
        writable=False
    add("folder","本地可写目录",writable,"完整解压到本地可写文件夹，例如 C:\\EvalStation。")
    try:
        intact=pack_ok(ROOT,"MIDNIGHT-01") and bool(answer_path(ROOT,"MIDNIGHT-01"))
    except (ValueError,OSError):
        intact=False
    add("paper","零点放映室和评分器",intact,"从完整发行包重新解压。")
    if include_dsh:
        add("node","DSH 专用 · Node.js · WebSocket 和 Zstandard",supports_node(env),
            "安装支持这两项的 Node.js 并重新打开窗口。https://nodejs.org/en/download")
        add("chrome","DSH 专用 · Google Chrome",bool(env.get("EVALSTATION_CHROME")),
            "安装 Chrome，或指定 EVALSTATION_CHROME。https://www.google.com/chrome/")
        install=Path(env["DSH_INSTALL_DIR"])
        found=Path(env["DSH_NODE_EXECUTABLE"]).is_file() and ((install/"lib/bin.js").is_file()
              or any(x.name=="app.asar" and x.is_file() for x in install.parents))
        add("dsh","DSH 专用 · DeepSeek Harness 桌面版",found,
            "启动 DeepSeek Harness 桌面版，保持打开再复查。自定义安装见 docs/19-Setup.md。")
    ok,_=probe("powershell.exe","-NoProfile","-NonInteractive","-File",str(ROOT/"scripts/_wsl.ps1"))
    add("policy","运行本地 PowerShell 脚本",ok,"检查本机脚本策略和下载标记。不要绕过组织策略。")
    add("port","控制台端口 18129",not listening(18129),"若已启动，请回到原控制台，避免重复运行。")
    ok,raw=probe("wsl.exe","--list","--quiet")
    distro=choose(raw,env.get("EXAM_WSL_DISTRO")) if ok else None
    add("wsl","WSL 用户发行版",bool(distro),
        "无法访问 WSL。请在本人 Windows 账户下运行 wsl -l -v，安装或启动 Ubuntu 24.04。")
    def wsl(*args):
        return probe("wsl.exe","-d",distro,"--exec",*args,timeout=18)[0]
    if not ok:
        checks[-1]["hint"]="当前账户无法列出 WSL 发行版。请在本人 Windows 终端运行 wsl -l -v，确认权限及 WSL 可用。"
    elif not distro:
        checks[-1]["hint"]="未找到可用的用户发行版。安装 Ubuntu 24.04，或检查 EXAM_WSL_DISTRO。"
    if distro and writable:
        linux=drive_path(ROOT)
        add("mount","WSL 读取当前目录",wsl("test","-r",linux+"/scripts/setup-wsl.sh"),
            "请从本地盘符启动，核对 WSL 的 /mnt 挂载和文件权限。")
        add("docker","WSL 内的 Docker 引擎",wsl("docker","version","--format","{{.Server.Version}}"),
            "启动 Docker Desktop，启用当前发行版的 WSL Integration，或启动发行版内的 Docker。")
        add("linuxpy","Linux Python 和 venv",wsl("python3","-c","import tomllib,ensurepip,venv"),
            "建议使用 Ubuntu 24.04，在该发行版安装 python3-venv，要求 Python 3.11 以上。")
        venv=linux+"/.venv"
        code="from importlib.metadata import version;import sys;sys.exit(int(any(version(x)!='1.2.1' for x in ('opensandbox','opensandbox-server'))))"
        ready=wsl(venv+"/bin/python","-c",code) and wsl("test","-x",venv+"/bin/opensandbox-server")
        add("sdk","本目录 OpenSandbox 1.2.1",ready,"运行安装选项，为当前目录创建专用环境。")
        if next(c["ok"] for c in checks if c["code"]=="docker"):
            add("images","三个沙箱镜像",wsl("docker","image","inspect",*assets()),"运行安装选项，拉取配置指定的镜像。")
    required={x["code"] for x in checks if x["ok"]}
    direct={"folder","paper","policy","port","wsl","mount","docker","linuxpy","sdk","images"}
    return dict(schema=1,scope="local-environment",distro=distro,wsl_list_ok=ok,checks=checks,
                api_quick=quick["passed"],api_sandbox=direct<=required,
                passed=all(c["ok"] for c in checks) and quick["passed"],model_called=False)


def install(data,confirm=input):
    passed={x["code"] for x in data["checks"] if x["ok"]}
    if not {"folder","paper","wsl","docker","linuxpy","mount","port"}<=passed or not data["distro"]:
        print("先解决目录、WSL、Docker、Linux Python 或端口提示，再重新检测。")
        return False
    if not idle(ROOT) or (ROOT/"state/rc6/running").exists() or listening(18123):
        print("当前可能有考试或服务运行，请先核对原控制台。")
        return False
    if {"sdk","images"}<=passed:
        print("本目录已就绪，无需重复安装。")
        return True
    path=drive_path(ROOT)
    print("将在",data["distro"],"联网安装 OpenSandbox 1.2.1 到本目录 .venv 并下载",", ".join(assets()))
    print("不安装系统组件，不调整 Docker 存储，不读取模型密钥。")
    if confirm("输入 INSTALL 继续，直接回车取消 > ").strip()!="INSTALL":
        print("已取消安装。")
        return False
    cmd=[system_tool("wsl.exe"),"-d",data["distro"],"--exec","env","EXAMCTL_VENV="+path+"/.venv","bash",path+"/scripts/setup-wsl.sh"]
    return subprocess.run(cmd,cwd=ROOT,stdout=sys.stderr).returncode==0


def launch(*args):
    return subprocess.call([sys.executable, "-B", str(ROOT / "scripts/evalstation.py"), *args], cwd=ROOT)


def welcome():
    """Only the sandbox option needs to start the WSL probing path."""
    while True:
        print("\nEvalStation v0.2.0-beta.1    选择想做的事")
        print("1  浏览器手动测评     无需配置，可试评分")
        print("2  离线评分示例       不联网、不调用模型")
        print("3  API 单次小测       检查启动条件后打开控制台，不自动发题")
        print("4  正式沙箱考试       检查 WSL、Docker 等依赖，安装需另行确认")
        print("5  准备 ARC 评分资料   读取已下载的官方文件")
        print("0  退出")
        choice = input("请选择 > ").strip()
        if choice in ("0", ""):
            return 0
        if choice == "1":
            os.startfile(ROOT / "Start-Here.html")
            return 0
        if choice == "2":
            if launch("--try-offline"):
                print("示例失败。请重新完整解压。")
            else:
                print("示例评分通过。满分 100，部分正确 75，错误卷号已拒绝。")
        elif choice == "3":
            quick = detect_quick()
            if quick["passed"]:
                return launch("--lite")
            for item in quick["checks"]:
                if not item["ok"]:
                    print(item["title"], item["hint"])
        elif choice == "4":
            return None
        elif choice == "5":
            subprocess.call([sys.executable, "-B", str(ROOT / "scripts/prepare_arc.py")], cwd=ROOT)
        else:
            print("请输入 0 到 5。")


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--json",action="store_true")
    p.add_argument("--menu",action="store_true")
    p.add_argument("--quick",action="store_true",help="only check prerequisites for the direct API mini-test")
    args=p.parse_args()
    if args.quick:
        if args.menu:
            p.error("choose --quick or --menu")
        data = detect_quick()
        if args.json:
            print(json.dumps(data, ensure_ascii=False))
        else:
            for check in data["checks"]:
                print(" [通过]" if check["ok"] else " [待处理]", check["title"], check["hint"])
        return 0 if data["passed"] else 1
    if args.menu and not args.json:
        choice = welcome()
        if choice is not None:
            return choice
    while True:
        if not args.json:
            print("\nEvalStation   /   本机环境检查   ·   不调用模型",flush=True)
        data=detect()
        if args.json:
            print(json.dumps(data,ensure_ascii=False))
            return 0 if data["passed"] else 1
        for x in data["checks"]:
            print(" [通过]" if x["ok"] else " [待处理]",x["title"])
            if x["hint"]: print("         "+x["hint"])
        print("独立 API 小测只需要 Windows、Python 和浏览器。DSH、Node、Chrome 仅供原 DSH 流程使用。")
        print("独立 API 小测启动条件", "通过" if data["api_quick"] else "待核对",
              "  |  API 沙箱依赖", "通过" if data["api_sandbox"] else "待核对")
        if data["passed"]:
            print("本地依赖就绪。还需在控制台检查凭据、沙箱连接和考生。")
        if not args.menu:
            return 0 if data["passed"] else 1
        print("\n1 重新检测   2 安装本项目沙箱依赖   3 打开完整控制台   4 打开免安装小测   5 打开独立 API   0 退出")
        action=input("请选择 > ").strip()
        if action in ("","0"):return 0
        if action=="2":
            if not install(data):print("未完成安装。若下载失败，请检查网络和 Docker 后重试。")
        if action=="3":
            return launch()
        if action=="5":
            return launch("--models")
        if action=="4":
            os.startfile(ROOT/"Start-Here.html")
            return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except (EOFError,KeyboardInterrupt):
        sys.exit(1)
    except (KeyError,ValueError,OSError) as e:
        print("当前安装不完整或不可访问。请重新解压到本机目录。",type(e).__name__,file=sys.stderr)
        sys.exit(2)
