"""Interactive key management. Values never travel through HTTP or argv."""
from pathlib import Path
import getpass
import sys
import warnings

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/"src"))
from exam_console import gateway,vault


def main():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("请在本机交互式终端运行。")
        return 1
    warnings.simplefilter("error",getpass.GetPassWarning)
    profiles=[p for p in gateway.registry(root).values() if p["provider"]!="local"]
    if not profiles:
        print("先在控制台「独立 API」中保存远程模型。本地模型不使用密钥。")
        return 0
    for i,p in enumerate(profiles,1):
        print(i,p["name"],p["model"],p["base"],"已配置" if gateway.ready(root,p) else "未配置")
    index=int(input("选择模型编号（0 退出） > "))
    if not 1<=index<=len(profiles):
        return 0
    p=profiles[index-1]
    path=vault.target(root,p)
    print("请核对接收密钥和试题的服务商域名。仅为可信服务输入其专用密钥。")
    print(p["base"],p["provider"],p["model"])
    op=input("输入 SET 保存或替换，DELETE 删除本机副本，其他输入取消 > ").strip()
    if op=="SET":
        vault.store(path,getpass.getpass("粘贴 API Key（输入不显示），回车保存 > "))
        print("已使用 Windows 当前用户加密保存。请回到模型页面刷新。")
    if op=="DELETE":
        vault.remove(path)
        print("已移除本地密文。服务商侧密钥仍需在对应平台撤销。")
    return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except (ValueError,OSError,KeyboardInterrupt,EOFError,getpass.GetPassWarning):
        print("未完成。请核对模型编号、Windows 用户、密钥格式和文件权限。")
        sys.exit(1)
