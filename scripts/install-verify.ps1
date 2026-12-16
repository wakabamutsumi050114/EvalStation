# install-verify.ps1 - 只读环境验证。安装 WSL2+Docker 之后运行，结果写入 reports/env-after-install.md
# 不做任何修改性操作。
$ErrorActionPreference = 'Continue'
. (Join-Path $PSScriptRoot '_wsl.ps1')
$distro = Resolve-ExamDistro
$root = Split-Path -Parent $PSScriptRoot
$outDir = Join-Path $root 'reports'
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$report = Join-Path $outDir 'env-after-install.md'
$lines = New-Object System.Collections.Generic.List[string]

function Probe($label, [scriptblock]$cmd) {
    $lines.Add("### $label")
    $lines.Add('```')
    try {
        # wsl.exe writes UTF-16LE to a pipe, which PowerShell surfaces with NUL
        # bytes between characters; strip them so the Markdown report is readable.
        $r = (& $cmd 2>&1 | Out-String) -replace "`0", ''
        if ([string]::IsNullOrWhiteSpace($r)) { $r = '(empty)' }
        $lines.Add($r.TrimEnd())
    }
    catch { $lines.Add("ERROR: $($_.Exception.Message)") }
    $lines.Add('```')
    $lines.Add('')
}

$lines.Add('# 环境验证（安装 WSL2+Docker 之后）')
$lines.Add('')
$lines.Add("生成时间: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz')")
$lines.Add("WSL 发行版: $distro")
$lines.Add('')

Probe 'wsl --status' { wsl.exe --status }
Probe 'wsl -l -v' { wsl.exe -l -v }
Probe 'wsl --version' { wsl.exe --version }
Probe 'WSL: docker version' { wsl.exe -d $distro -u root -- docker version }
Probe 'WSL: docker info 关键项' { wsl.exe -d $distro -u root -- sh -c "docker info 2>/dev/null | grep -Ei 'Server Version|Cgroup|Storage Driver|Default Runtime|runtimes|Kernel Version|Operating System|Total Memory|NCPU'" }
Probe 'WSL: cgroup v2 挂载' { wsl.exe -d $distro -u root -- sh -c "mount | grep cgroup; cat /sys/fs/cgroup/cgroup.controllers 2>/dev/null" }
Probe 'WSL: nftables / iptables' { wsl.exe -d $distro -u root -- sh -c "which nft iptables; nft --version 2>/dev/null; iptables --version 2>/dev/null" }
Probe 'WSL: 内核版本' { wsl.exe -d $distro -u root -- uname -a }
Probe 'WSL: 能否拉 GHCR 镜像(mainfest 查询)' { wsl.exe -d $distro -u root -- sh -c "docker manifest inspect ghcr.io/opensandbox/server:1.2.1 >/dev/null 2>&1 && echo GHCR_OK || echo GHCR_FAIL" }
Probe 'WSL: 已安装 runsc(gVisor) 情况' { wsl.exe -d $distro -u root -- sh -c "which runsc; runsc --version 2>/dev/null; echo '--- docker runtimes ---'; docker info 2>/dev/null | sed -n '/Runtimes/,/^$/p'" }
Probe 'WSL: 磁盘可用' { wsl.exe -d $distro -u root -- df -h /var/lib/docker / }
Probe 'Windows 侧磁盘可用' { cmd /c "dir C:\ | findstr /C:free /C:可用" }

$lines.Add('## 结论')
$lines.Add('')
$lines.Add('- 若 `docker version` 有 Server 段且 `docker info` 显示 Cgroup v2，则满足 OpenSandbox Docker 后端前提。')
$lines.Add('- 若 GHCR 为 FAIL，则需要配代理或离线导入镜像，把本节发回来。')
$lines.Add('- 若 runsc 为空，则 gVisor 尚未安装（后续按需评估，不是阻塞项）。')

# Write BOM-free UTF-8: the report is consumed as Markdown and a BOM breaks some viewers.
[System.IO.File]::WriteAllText($report, ($lines -join "`n") + "`n", (New-Object System.Text.UTF8Encoding($false)))
Write-Host ""
Write-Host "==== 结果已写入 $report ====" -ForegroundColor Green
Write-Host ""
# 只打印关键几行
$txt = $lines -join "`n"
foreach ($k in 'wsl -l -v','docker version','Cgroup','GHCR','Runtimes') {
    $idx = $txt.IndexOf($k)
    if ($idx -ge 0) { Write-Host $txt.Substring($idx, [Math]::Min(420, $txt.Length - $idx)) ; Write-Host '-----' }
}
