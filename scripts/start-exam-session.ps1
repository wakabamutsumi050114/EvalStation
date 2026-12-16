# start-exam-session.ps1 - 一键：绑定考生 profile + 启动考生专用 DSH Web 会话
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts\start-exam-session.ps1 -SessionId exam-20261212-a-01
#   powershell -ExecutionPolicy Bypass -File scripts\start-exam-session.ps1 -SessionId exam-... -Port 56300 -NoOpen
#
# 做的事（按顺序）：
#   1) 校验 session id 形状、确认沙箱已存在且 active（考官必须先用操作台/CLI create）
#   2) 重新生成 ~/.dsh/profiles/exam/ 并绑定这个 session id（每个考生一个，禁止复用）
#   3) 用 --profile exam 启动 DSH Web，只占 127.0.0.1；打印带 token 的地址
#   4) 前台运行：这个窗口就是"考生会话进程"，Ctrl+C 或关窗口 = 结束考生会话
#
# 注意：这个窗口里跑的是考生模型 Host。只把选定的一个 provider ref 写入本考生
# 隔离 DSH_HOME；不复制整份凭据，不继承宿主 provider 环境变量。沙箱里没有宿主工具。
param(
    [Parameter(Mandatory = $true)][string]$SessionId,
    [int]$Port = 56299,
    [switch]$NoOpen,
    [switch]$SkipSandboxCheck,
    [switch]$SharedHome,
    # Exactly one provider ref is provisioned into this candidate's isolated
    # DSH_HOME. There is intentionally no "copy all credentials" default.
    [string]$CredentialRef = '',
    [string]$CredentialSourceHome = ''
)

$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_wsl.ps1')
. (Join-Path $PSScriptRoot '_redact.ps1')
. (Join-Path $PSScriptRoot '_process_env.ps1')
. (Join-Path $PSScriptRoot '_dsh.ps1')
$distro = Resolve-ExamDistro

if ($SessionId -notmatch '^[a-z0-9][a-z0-9-]{2,40}$') {
    throw "SessionId 必须匹配 ^[a-z0-9][a-z0-9-]{2,40}$（小写、数字、连字符），收到 '$SessionId'"
}

# 每考生独立 DSH_HOME：会话记录/历史/工作区缓存都落在自己的目录里，
# 两个考生的对话互相不可见（这是双人考试对话隔离的关键）。
if ($SharedHome) {
    throw '-SharedHome is disabled for RC3: candidate credentials and conversations must stay in an isolated DSH_HOME.'
}
$sourceHome = if ($CredentialSourceHome) { $CredentialSourceHome } elseif ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $env:USERPROFILE '.dsh' }
if (-not $CredentialRef) {
    throw '-CredentialRef is required. Provision exactly one provider ref (for example QUEN_API_KEY); never copy the whole credentials file.'
}
$dshHome = Join-Path $proj ('state\candidates\' + $SessionId + '\dsh-home')
New-Item -ItemType Directory -Force -Path $dshHome | Out-Null
if (Test-Path -LiteralPath (Join-Path $dshHome '.env')) { throw 'unexpected .env in isolated candidate DSH_HOME; refusing ambient credential fallback' }
Write-Host ("DSH_HOME: " + $dshHome + '（每考生隔离）')

Write-Host "== 准备考生会话 $SessionId =="

# 1) 沙箱必须在、且 active
if (-not $SkipSandboxCheck) {
    . (Join-Path $PSScriptRoot '_candidate_status.ps1')
    $st = Get-ExamCandidateStatus -SessionId $SessionId
    Write-Host "   沙箱：$($st.sandbox_id)  state=$($st.sandbox_state)  expires=$($st.expires_at)"
}

# 2) Provision exactly one credential ref, then bind the profile in this
# candidate's own DSH_HOME. The source document is never modified or printed.
Write-Host ("   分配单一凭据 ref：" + $CredentialRef)
$python = (Get-Command python.exe -ErrorAction Stop).Source
$provOut = & $python (Join-Path $proj 'scripts\provision_credentials.py') --source-home $sourceHome --target-home $dshHome --ref $CredentialRef 2>&1
if ($LASTEXITCODE -ne 0) {
    throw ('credential provisioning failed: ' + ((($provOut | ForEach-Object { "$_" }) -join "`n")))
}
Write-Host ("   绑定 profile（" + (Join-Path $dshHome 'profiles\exam') + "）...")
& powershell -ExecutionPolicy Bypass -File (Join-Path $proj 'scripts\install-exam-profile.ps1') -SessionId $SessionId -DshHome $dshHome -Force | Out-Null

# 3) Start the candidate Web session with a minimal environment. Provider keys
# from the operator shell are not inherited by this process.
$dsh = Resolve-DshRuntime
$node = $dsh.NodeExecutable
$bin = $dsh.BinPath

$appArgs = '--profile exam --port ' + $Port
if ($NoOpen) { $appArgs += ' --no-open' }

Write-Host ""
Write-Host "== 考生会话启动 ==" -ForegroundColor Green
Write-Host "   窗口里的 URL（含 token）就是考生要打开的地址；默认会自动打开浏览器。"
Write-Host ("   凭据来源：隔离 DSH_HOME 中的单一 ref " + $CredentialRef + "（不继承宿主 provider 环境变量）。")
Write-Host "   结束考生会话：Ctrl+C（然后按官网步骤 export/destroy）。"
Write-Host ""

$outFile = [System.IO.Path]::GetTempFileName()
$errFile = [System.IO.Path]::GetTempFileName()
try {
    $proc = Start-ExamChildProcess -FilePath $node -ArgumentList @('"' + $bin + '" ' + $appArgs) -WorkingDirectory $dshHome -DshHome $dshHome -RedirectStandardOutput $outFile -RedirectStandardError $errFile -PassThru -NoNewWindow -Wait
    $proc.WaitForExit()
    $stdout = Protect-Text ([System.IO.File]::ReadAllText($outFile, [System.Text.Encoding]::UTF8))
    $stderr = Protect-Text ([System.IO.File]::ReadAllText($errFile, [System.Text.Encoding]::UTF8))
}
finally {
    Remove-Item -LiteralPath $outFile, $errFile -ErrorAction SilentlyContinue
}

Write-Host ""
Write-Host "== 考生会话已结束（exit=$($proc.ExitCode)）==" -ForegroundColor Yellow
if ($stdout) { Write-Host '--- 启动输出 ---'; ($stdout -split "`n" | Select-Object -First 10) -join "`n" }
if ($stderr) { Write-Host '--- 错误输出（前 10 行）---'; ($stderr -split "`n" | Select-Object -First 10) -join "`n" }
Write-Host ""
Write-Host "下一步（考官）："
Write-Host "  1) export 答卷:   powershell -File scripts\run-examctl.ps1 export --session $SessionId"
Write-Host "  2) 复核答卷:      powershell -File scripts\run-examctl.ps1 verify-answers --session $SessionId"
Write-Host "  3) 销毁沙箱:      powershell -File scripts\run-examctl.ps1 destroy --session $SessionId"
Write-Host "  4) 残留校验:      powershell -File scripts\run-examctl.ps1 verify-residue --session $SessionId"
