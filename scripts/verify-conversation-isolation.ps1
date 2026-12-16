# verify-conversation-isolation.ps1 - 双人/多人考试前后检查"对话隔离"（只读）
#
# 背景（2026-12-12 实测）：考试网页曾是完整桌面界面，考生能从左侧历史会话读到宿主机
# 其它会话（含考试设计）。修复方式 = 每个考生一个独立 DSH_HOME
# （state/candidates/<sessionId>/dsh-home），会话记录/历史/工作区缓存都落在自己目录里。
#
# 本脚本只读，检查：
#   1) 每个考生都有自己的 home，且不是共享 ~/.dsh
#   2) 每个 home 的 profile 绑定的是自己的 session id
#   3) 每个 home 里有多少会话记录
#   4) 考生的会话目录是否出现在共享 ~/.dsh 里（出现 = 泄漏）
#   5) 两个考生的会话目录是否互相出现（出现 = 串号）
#   6) 模型凭据是否就位
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts\verify-conversation-isolation.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\verify-conversation-isolation.ps1 -SessionId exam-a,exam-b
#   powershell -ExecutionPolicy Bypass -File scripts\verify-conversation-isolation.ps1 -Json
#
# 退出码：0 = 全部通过（WARN 不影响），1 = 有 FAIL（存在对话泄漏/串号）。
param(
    [string[]]$SessionId = @(),
    [string]$ProjectDir = '',
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
# `powershell -File ... -SessionId a,b` passes "a,b" as ONE string (the comma is
# not parsed by the launcher), so split it here.
if ($SessionId.Count -eq 1 -and $SessionId[0] -like '*,*') {
    $SessionId = @($SessionId[0].Split(',') | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}
if (-not $ProjectDir) { $ProjectDir = Split-Path -Parent $PSScriptRoot }
$sharedHome = if ($env:DSH_HOME) { [System.IO.Path]::GetFullPath($env:DSH_HOME) } else { [System.IO.Path]::GetFullPath((Join-Path $env:USERPROFILE '.dsh')) }
$candRoot = Join-Path $ProjectDir 'state\candidates'

$red = 0; $yellow = 0
$rows = New-Object System.Collections.Generic.List[object]
function Check([string]$name, [bool]$ok, [string]$detail, [switch]$WarnOnly) {
    $level = if ($ok) { 'PASS' } elseif ($WarnOnly) { 'WARN' } else { 'FAIL' }
    if ($level -eq 'FAIL') { $script:red++ }
    if ($level -eq 'WARN') { $script:yellow++ }
    $rows.Add([pscustomobject]@{ Level = $level; Check = $name; Detail = $detail })
    if (-not $Json) { Write-Host ("{0,-5} {1,-30} {2}" -f $level, $name, $detail) }
}

# 候选场次：不指定就自动发现 state/candidates 下的目录
if (-not $SessionId -or $SessionId.Count -eq 0) {
    if (Test-Path $candRoot) {
        $SessionId = @(Get-ChildItem $candRoot -Directory | Sort-Object Name | Select-Object -ExpandProperty Name)
    }
}
if (-not $SessionId -or $SessionId.Count -eq 0) {
    if ($Json) { '{"ok":false,"error":"no candidate home found under state/candidates"}' } else { Write-Host '没有找到任何考生独立 home（state\candidates 为空）。' }
    exit 1
}

if (-not $Json) {
    Write-Host "== 对话隔离检查 $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') =="
    Write-Host ("   共享 home : " + $sharedHome)
    Write-Host ("   考生场次  : " + ($SessionId -join ', '))
    Write-Host ''
}

# 共享 home 下所有会话目录名（递归找 session-* 目录）
$sharedSessionNames = New-Object System.Collections.Generic.HashSet[string]
$sharedSessionsRoot = Join-Path $sharedHome 'sessions'
if (Test-Path $sharedSessionsRoot) {
    Get-ChildItem $sharedSessionsRoot -Directory -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like 'session-*' } |
        ForEach-Object { [void]$sharedSessionNames.Add($_.Name) }
}

$info = @{}
foreach ($sid in $SessionId) {
    if ($sid -notmatch '^[a-z0-9][a-z0-9-]{2,40}$') { Check ("场次 id 合法 " + $sid) $false "不符合 ^[a-z0-9][a-z0-9-]{2,40}$"; continue }
    $homeDir = Join-Path $candRoot (Join-Path $sid 'dsh-home')
    $exists = Test-Path $homeDir
    $fullHome = if ($exists) { [System.IO.Path]::GetFullPath($homeDir) } else { $homeDir }
    Check ("独立 home 存在 " + $sid) ($exists -and ($fullHome -ne $sharedHome)) $(if (-not $exists) { '缺少 state\candidates\' + $sid + '\dsh-home' } else { $fullHome })

    # profile 绑定
    $patch = Join-Path $homeDir 'profiles\exam\cordis.patch.yml'
    $bound = ''
    if (Test-Path $patch) {
        $m = Select-String -LiteralPath $patch -Pattern "sessionId:\s*'([^']+)'" | Select-Object -First 1
        if ($m) { $bound = $m.Matches[0].Groups[1].Value }
    }
    Check ("profile 绑定自己 " + $sid) ($bound -eq $sid) $(if ($bound) { "绑定=$bound" } else { '未找到 sessionId' })

    # RC3: exactly one provider ref and no account-token record in this home.
    $cred = Join-Path $homeDir '.credentials.yaml'
    $oneRef = $false
    $refCount = 0
    if (Test-Path $cred) {
        $credText = [System.IO.File]::ReadAllText($cred)
        $refCount = [regex]::Matches($credText, '(?m)^\s*[A-Z][A-Z0-9_]*_API_KEY\s*:').Count
        $oneRef = ($refCount -eq 1) -and (-not $credText.Contains('deepseek-account-platform'))
    }
    Check ("单一模型凭据 ref " + $sid) $oneRef $(if ($oneRef) { '恰好一个 provider ref；无账号 token record' } else { 'ref 数=' + $refCount + ' 或含账号 record' }) -WarnOnly

    # 会话记录
    $sessionDirs = @()
    $sessionsRoot = Join-Path $homeDir 'sessions'
    if (Test-Path $sessionsRoot) {
        $sessionDirs = @(Get-ChildItem $sessionsRoot -Directory -Recurse -ErrorAction SilentlyContinue | Where-Object { $_.Name -like 'session-*' } | Select-Object -ExpandProperty Name)
    }
    $files = @()
    if (Test-Path $sessionsRoot) { $files = @(Get-ChildItem $sessionsRoot -File -Recurse -ErrorAction SilentlyContinue) }
    Check ("有会话记录 " + $sid) ($sessionDirs.Count -gt 0) ("会话目录 " + $sessionDirs.Count + " 个 / 文件 " + $files.Count + " 个") -WarnOnly
    $info[$sid] = @{ home = $fullHome; sessions = $sessionDirs; bound = $bound }

    # 泄漏到共享 home？
    $leaked = @($sessionDirs | Where-Object { $sharedSessionNames.Contains($_) })
    Check ("未泄漏到共享 home " + $sid) ($leaked.Count -eq 0) $(if ($leaked.Count -eq 0) { '共享 ~/.dsh 里找不到该考生的会话目录' } else { '发现 ' + $leaked.Count + ' 个会话目录出现在共享 home：' + ($leaked -join ',') })
}

# 两两之间是否串号
$ids = @($SessionId | Where-Object { $info.ContainsKey($_) })
for ($i = 0; $i -lt $ids.Count; $i++) {
    for ($j = $i + 1; $j -lt $ids.Count; $j++) {
        $a = $ids[$i]; $b = $ids[$j]
        $sa = New-Object System.Collections.Generic.HashSet[string]
        foreach ($n in $info[$a].sessions) { [void]$sa.Add($n) }
        $cross = @($info[$b].sessions | Where-Object { $sa.Contains($_) })
        Check ("两人会话不串号 " + $a + " / " + $b) ($cross.Count -eq 0) $(if ($cross.Count -eq 0) { '两边会话目录无交集' } else { '有 ' + $cross.Count + ' 个共同会话目录：' + ($cross -join ',') })
    }
}

if ($Json) {
    $payload = [ordered]@{
        ok            = ($red -eq 0)
        fail          = $red
        warn          = $yellow
        shared_home   = $sharedHome
        candidates    = @($ids | ForEach-Object { [ordered]@{ session_id = $_; home = $info[$_].home; bound = $info[$_].bound; session_dirs = $info[$_].sessions.Count } })
        checks        = $rows
    }
    $payload | ConvertTo-Json -Depth 6
} else {
    Write-Host ''
    Write-Host ("== 结果：FAIL={0} WARN={1} ==" -f $red, $yellow)
    Write-Host ''
    Write-Host '说明：'
    Write-Host '  - FAIL 必须清零：说明存在"对话泄漏/串号"。'
    Write-Host '  - WARN 不影响开考（例如考生还没发过消息、凭据缺失）。'
    Write-Host '  - 本脚本只读：不创建/修改任何东西。'
}
exit $(if ($red -gt 0) { 1 } else { 0 })
