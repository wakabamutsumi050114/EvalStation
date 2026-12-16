"""Desktop runtime discovery. No settings, credentials or global PATH changes."""
import os
from pathlib import Path
import shutil
import subprocess


def chrome(env):
    if env.get("EVALSTATION_CHROME"):
        p = Path(env["EVALSTATION_CHROME"])
        return p if p.is_absolute() and p.is_file() else None
    for base in (env.get("PROGRAMFILES"), env.get("PROGRAMFILES(X86)"), env.get("LOCALAPPDATA"),
                 Path.home() / "AppData/Local"):
        if base:
            path = Path(base) / "Google/Chrome/Application/chrome.exe"
            if path.is_file():
                return path
    return None


def running_desktop():
    if os.name != "nt":
        return None
    try:
        shell = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
            "$exe=Get-Process -Name 'DeepSeek Harness' -ErrorAction SilentlyContinue | "
            "Select-Object -ExpandProperty Path -First 1; if($exe){$exe;exit};"
            "$dirs=@([Environment]::GetFolderPath('Programs'),[Environment]::GetFolderPath('CommonPrograms'),"
            "(Join-Path $HOME 'AppData/Roaming/Microsoft/Windows/Start Menu/Programs'));"
            "foreach($d in $dirs){if(!$d){continue};$p=Join-Path $d 'DeepSeek Harness.lnk';"
            "if(Test-Path -LiteralPath $p -PathType Leaf){"
            "(New-Object -ComObject WScript.Shell).CreateShortcut($p).TargetPath;break}}"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        value = Path(result.stdout.decode('utf-8-sig').strip())
        if value.is_absolute() and value.name.lower() == "deepseek harness.exe":
            return value
    except (KeyError, UnicodeError, OSError, subprocess.TimeoutExpired):
        pass
    return None


def resolve_dsh(env):
    suffix = "resources/app.asar/dsh/node_modules/@deepseek-ai/dsh"
    if env.get("DSH_NODE_EXECUTABLE"):
        exe = Path(env["DSH_NODE_EXECUTABLE"])
        return exe, Path(env.get("DSH_INSTALL_DIR") or exe.parent / suffix)
    bases = [Path.home() / "AppData/Local/Programs"]
    for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if env.get(k):
            bases.append(Path(env[k]))
    paths = [base / d / "DeepSeek Harness.exe" for base in bases
             for d in ("DeepSeek Harness", "DeepSeekHarness", "Programs/DeepSeek Harness")]
    def candidates():
        yield from paths
        yield running_desktop()
    for exe in candidates():
        if exe and exe.is_file() and (exe.parent / "resources/app.asar").is_file():
            return exe, Path(env.get("DSH_INSTALL_DIR") or exe.parent / suffix)
    return Path(), Path()


def supports_node(env):
    node = shutil.which('node.exe', path=env.get('PATH',''))
    if not node:
        return False
    try:
        return subprocess.run([node,'-e',
            "process.exit(typeof WebSocket==='function' && typeof require('node:zlib').zstdDecompressSync==='function'?0:1)"],
            timeout=5, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).returncode == 0
    except (OSError,subprocess.TimeoutExpired):
        return False
