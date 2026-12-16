"""Launch EvalStation on loopback or dry-run a plan without launching any candidates."""
import argparse
import json
import os
from pathlib import Path
import sys
import threading
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", type=Path, help="only preview a real-mode plan")
    parser.add_argument("--port", type=int, default=18129)
    parser.add_argument("--no-open", action="store_true")
    mode.add_argument("--models",action="store_true",help="open the direct API workspace")
    mode.add_argument("--self-check",action="store_true",help="test the local launcher and grading pipeline offline")
    mode.add_argument("--try-offline", action="store_true", help="score a fixed example without network, credentials or a sandbox")
    parser.add_argument("--json",action="store_true",help="output machine-readable self-check results")
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        parser.error("Python 3.11 or newer is required")
    if args.try_offline:
        from exam_console.try_offline import run
        result = run()
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        elif result["passed"]:
            print("Offline example: PASS (100/100, partial 75/100, wrong paper rejected).")
            print("No model calls or sandbox. Open Start-Here.html for the browser interface.")
        else:
            print("Offline example: FAIL. Extract the full ZIP into a new directory.", file=sys.stderr)
        return 0 if result["passed"] else 1
    if args.self_check:
        from exam_console.offline import run_checks
        data = run_checks(ROOT)
        print(json.dumps(data, ensure_ascii=False, indent=None if args.json else 2))
        return 0 if data["passed"] else 1
    if args.plan:
        from examctl_product.config import load_plan
        from examctl_product.runtime import run_plan
        from examctl_product.errors import ProductError
        try:
            plan = load_plan(args.plan, project_root=ROOT)
            if plan["mode"] != "real":
                parser.error("preview requires a real-mode plan")
            print(json.dumps(run_plan(ROOT, plan, execute=False), indent=2, ensure_ascii=False))
        except ProductError as e:
            print(e.code, file=sys.stderr)
            return e.exit_code
        return 0
    if not 1024 <= args.port <= 65535:
        parser.error("choose port 1024..65535")
    from exam_console.api import ConsoleApi
    from exam_console.server import ConsoleServer
    os.chdir(ROOT)
    api = ConsoleApi(port=args.port, domain="127.0.0.1:18123", state_dir=str(ROOT / "state"),
                     answers_dir=str(ROOT / "answers"))
    from exam_console.race import Race
    api.races = Race(ROOT, api.batch.active)
    try:
        http = ConsoleServer(("127.0.0.1", args.port), api, verbose=False)
    except OSError:
        parser.error("端口不可用。若已启动考场请回到原窗口，确认来源后再使用。Port unavailable. Check the existing console first.")
    url = f"http://127.0.0.1:{args.port}/station"
    if sys.stdout.isatty():
        print(f"API control code / 独立 API 控制码   {api.races.operator}   (仅限本机，不要转发)", flush=True)
    if args.models and not sys.stdout.isatty():
        print("请在交互终端打开 Start-API.cmd。控制码不会写入重定向日志。", file=sys.stderr)
        http.server_close()
        return 2
    if args.models:
        url=f"http://127.0.0.1:{args.port}/models"
    print(f"EvalStation v0.1.0-beta.1  {url}   Ctrl+C to stop", flush=True)
    if not args.no_open:
        threading.Timer(.5, webbrowser.open, args=(url,)).start()
    try:
        http.serve_forever()
    except KeyboardInterrupt:
        if api.races.current:
            print("Stopping after collection. Keep this window open.", flush=True)
            try:
                api.races.control({"action": "stop", "id": api.races.current})
            except ValueError:
                pass
    finally:
        http.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
