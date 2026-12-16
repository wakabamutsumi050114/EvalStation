# preflight-exam.ps1 - 考试前 5 分钟自检（业务状态只读；临时 home 自建自清）
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts\preflight-exam.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\preflight-exam.ps1 -SkipModelCheck
#
# 退出码：0 = 全部通过（黄灯项不影响开考）；1 = 有红灯，不能开考。
param(
    [string]$SessionId = '',        # 可选：指定后就检查该场次是否已存在/已绑定
    [switch]$SkipModelCheck,        # 跳过模型路由/凭据 ref 与 Web 启动探测
    [int]$Port = 56299,
    [string]$CredentialSourceHome = '',
    [string]$CandidateCredentialRef = 'QUEN_API_KEY',
    [string]$ProctorCredentialRef = 'PROCTOR_API_KEY'
)

$ErrorActionPreference = 'Continue'
$proj = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_redact.ps1')
. (Join-Path $PSScriptRoot '_process_env.ps1')
. (Join-Path $PSScriptRoot '_wsl.ps1')
. (Join-Path $PSScriptRoot '_dsh.ps1')
$utf8 = New-Object System.Text.UTF8Encoding($false)
$red = 0; $yellow = 0
$rows = New-Object System.Collections.Generic.List[object]

function Check([string]$name, [bool]$ok, [string]$detail, [switch]$WarnOnly) {
    $level = if ($ok) { 'PASS' } elseif ($WarnOnly) { 'WARN' } else { 'FAIL' }
    if ($level -eq 'FAIL') { $script:red++ }
    if ($level -eq 'WARN') { $script:yellow++ }
    $rows.Add([pscustomobject]@{ Level = $level; Check = $name; Detail = $detail })
    Write-Host ("{0,-5} {1,-28} {2}" -f $level, $name, $detail)
}

function Read-SharedText([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return '' }
    $fs = $null
    try {
        $fs = [System.IO.File]::Open($path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
        $sr = New-Object System.IO.StreamReader($fs, [System.Text.Encoding]::UTF8)
        $text = $sr.ReadToEnd(); $sr.Dispose(); return $text
    }
    catch { return '' }
    finally { if ($fs) { $fs.Dispose() } }
}

Write-Host "== 考试前自检 $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') =="
Write-Host ""

# 1) WSL + Docker
$distro = Resolve-ExamDistro
$wsl = & wsl.exe -d $distro -- true 2>&1
Check 'WSL 可用' ($LASTEXITCODE -eq 0) "wsl -d $distro 退出码 $LASTEXITCODE"
$docker = (& wsl -d $distro -- docker version --format '{{.Server.Version}}' 2>$null) -join ''
Check 'Docker 守护进程' ([bool]($docker -match '^\d+\.')) "server version=$docker"

# 2) OpenSandbox server + 操作台
function HttpCode([string]$url) {
    try { return (Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 6).StatusCode } catch { return 0 }
}
$serverCode = HttpCode 'http://127.0.0.1:18123/health'
Check 'OpenSandbox server(18123)' ($serverCode -eq 200) "HTTP $serverCode"
$consoleCode = HttpCode 'http://127.0.0.1:18124/api/health'
Check '操作台(18124)' ($consoleCode -eq 200) "HTTP $consoleCode"
if ($consoleCode -eq 200) {
    try {
        $h = (Invoke-WebRequest 'http://127.0.0.1:18124/api/health' -UseBasicParsing -TimeoutSec 6).Content | ConvertFrom-Json
        Check '操作台看 server healthy' ([bool]$h.healthy) "healthy=$($h.healthy)"
        Check '磁盘配额警示存在' (-not [bool]$h.policy.require_disk_quota) "require_disk_quota=$($h.policy.require_disk_quota)（本机不强制，属已知限制）" -WarnOnly
    } catch { Check '操作台看 server healthy' $false "读取 health 失败: $($_.Exception.Message)" }
}

# 3) 没有进行中的考试
if ($consoleCode -eq 200) {
    try {
        $j = (curl.exe -s 'http://127.0.0.1:18124/api/sessions') | ConvertFrom-Json
        $active = @($j.sessions | Where-Object { $_.status -eq 'active' })
        Check '没有进行中的场次' ($active.Count -eq 0) "active=$($active.Count)$(if($active.Count){' -> ' + (($active | ForEach-Object session_id) -join ',')})"
        if ($SessionId) {
            $mine = $j.sessions | Where-Object { $_.session_id -eq $SessionId }
            Check "目标场次 $SessionId 未存在" ($null -eq $mine) $(if ($mine) { "已存在（status=$($mine.status)）" } else { '可用' })
        }
    } catch { Check '没有进行中的场次' $false "读取 sessions 失败" }
}

# 4) 答案目录为空（上一场已清理）
$answers = Join-Path $proj 'answers'
$leftover = @(Get-ChildItem $answers -Directory -ErrorAction SilentlyContinue)
Check 'answers/ 没有旧答卷' ($leftover.Count -eq 0) "$($leftover.Count) 个子目录$($(if($leftover.Count){' -> ' + (($leftover | ForEach-Object Name) -join ',')}))"
Check 'answers/ 目录存在' (Test-Path $answers) $answers

# 5) 题包
$packages = Join-Path $proj 'packages'
$pkgs = @(Get-ChildItem $packages -ErrorAction SilentlyContinue)
Check 'packages/ 有题包' ($pkgs.Count -gt 0) "$($pkgs.Count) 项：$(($pkgs | ForEach-Object Name) -join ', ')" -WarnOnly
$arcPackage = Join-Path $packages 'ARC-AGI-2-PUBLIC'
$arcPycs = @(Get-ChildItem -LiteralPath $arcPackage -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue)
Check 'ARC 题包无字节码' ($arcPycs.Count -eq 0) "$($arcPycs.Count) 个 .pyc$($(if($arcPycs.Count){' -> ' + (($arcPycs | ForEach-Object Name) -join ',')}))"

# 6) exam profile template (the launcher creates the real per-candidate profile)
$profileManifest = Join-Path $proj 'exam-profile\package.json'
if (Test-Path $profileManifest) {
    $raw = [System.IO.File]::ReadAllBytes($profileManifest)
    $bom = ($raw.Length -ge 3 -and $raw[0] -eq 0xEF -and $raw[1] -eq 0xBB -and $raw[2] -eq 0xBF)
    Check 'profile package.json 无 BOM' (-not $bom) "bom=$bom（有 BOM 会启动失败）"
    try {
        $m = [System.IO.File]::ReadAllText($profileManifest, $utf8) | ConvertFrom-Json
        $bundles = @($m.dsh.profile.bundles)
        Check 'profile 含 web-app bundle' ($bundles -contains '@deepseek-ai/dsh-web-app') ($bundles -join ', ')
    } catch { Check 'profile package.json 可解析' $false "JSON 解析失败: $($_.Exception.Message)" }
} else {
    Check 'exam profile 模板存在' $false "$profileManifest 不存在"
}

# 7) 磁盘余量（考官机）
$drive = (Get-Item $proj).PSDrive.Name
$free = [math]::Round((Get-PSDrive $drive).Free / 1GB, 1)
Check "磁盘 ${drive}: 剩余 > 10GB" ($free -gt 10) "${free} GB" -WarnOnly

# 8) examctl 自检（配置不变量）
$out = powershell -ExecutionPolicy Bypass -File (Join-Path $proj 'scripts\run-examctl.ps1') selftest 2>$null
$json = ($out | Where-Object { $_ -match '^\{' } | Select-Object -First 1)
if ($json) {
    $r = $json | ConvertFrom-Json
    Check 'examctl selftest' ([bool]$r.ok) "ok=$($r.ok) checks=$($r.checks.Count)"
} else {
    Check 'examctl selftest' $false '没有拿到 JSON（检查 WSL/venv/state）'
}

# 9) RC3 model route / credential-ref checks and a credential-free Web boot.
# The old boot-only "loaded N model(s)" probe was the source of the historical
# WARN=1: DSH loads that listing lazily when a browser client connects. It is no
# longer used as a credential verdict. Real values are never printed or loaded
# into the boot probe.
if (-not $SkipModelCheck) {
    $sourceHome = if ($CredentialSourceHome) { $CredentialSourceHome } elseif ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $env:USERPROFILE '.dsh' }
    $python = (Get-Command python.exe -ErrorAction Stop).Source
    $checkTarget = Join-Path $env:TEMP ('rc3-preflight-check-' + [guid]::NewGuid().ToString('N'))
    foreach ($ref in @($CandidateCredentialRef, $ProctorCredentialRef)) {
        $provOut = & $python (Join-Path $proj 'scripts\provision_credentials.py') --source-home $sourceHome --target-home $checkTarget --ref $ref --check-only 2>&1
        $hasRef = ($LASTEXITCODE -eq 0)
        Check ("单一凭据 ref " + $ref) $hasRef $(if ($hasRef) { 'ref 存在（不打印、不复制）' } else { '缺少或不可解析；请为考生/监考分别配置' })
    }

    $examPatch = Join-Path $proj 'exam-profile\cordis.patch.yml'
    $proctorPatch = Join-Path $proj 'proctor-profile\cordis.patch.yml'
    $patchText = if (Test-Path -LiteralPath $examPatch) { [System.IO.File]::ReadAllText($examPatch) } else { '' }
    $proctorText = if (Test-Path -LiteralPath $proctorPatch) { [System.IO.File]::ReadAllText($proctorPatch) } else { '' }
    $modelIds = @('deepseek-v4.1-flash-1017', 'step-5-preview', 'qwen4-max', 'qwen3.8-flash', 'kimi-k3-1-pro-261024')
    $missingModels = @($modelIds | Where-Object { -not $patchText.Contains($_) })
    Check '五模型路由模板完整' ($missingModels.Count -eq 0) $(if ($missingModels.Count -eq 0) { '5 个模型 id 均已配置' } else { '缺少：' + ($missingModels -join ', ') })
    $requiredDisabled = @('session-log-deepseek', 'session-telemetry-otel', 'settings-controller', 'workspace-files', 'terminal-controller')
    $missingHardening = @($requiredDisabled | Where-Object { -not ($patchText -match ('(?m)^- id: ' + [regex]::Escape($_) + '\r?\n  disabled: true')) -or -not ($proctorText -match ('(?m)^- id: ' + [regex]::Escape($_) + '\r?\n  disabled: true')) })
    Check 'RC3 考生/监考加固行完整' ($missingHardening.Count -eq 0) $(if ($missingHardening.Count -eq 0) { '遥测、settings 与宿主文件 Remote 均已关闭' } else { '缺少：' + ($missingHardening -join ', ') })
    Check '监考专用 provider ref' ($proctorText -match 'apiKeyEnv:\s*PROCTOR_API_KEY') 'proctor profile 只声明 PROCTOR_API_KEY'

    $dsh = Resolve-DshRuntime
    $node = $dsh.NodeExecutable
    $bin = $dsh.BinPath
    $bootHome = Join-Path $env:TEMP ('rc3-preflight-home-' + [guid]::NewGuid().ToString('N'))
    $o = Join-Path $env:TEMP ('rc3-preflight-' + [guid]::NewGuid().ToString('N') + '.out.txt')
    $e = Join-Path $env:TEMP ('rc3-preflight-' + [guid]::NewGuid().ToString('N') + '.err.txt')
    $p = $null
    try {
        & powershell -ExecutionPolicy Bypass -NoProfile -File (Join-Path $proj 'scripts\install-exam-profile.ps1') -ScaffoldOnly -DshHome $bootHome -Force | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'temporary exam profile scaffold failed' }
        $p = Start-ExamChildProcess -FilePath $node -ArgumentList @('"' + $bin + '" --profile exam --port ' + $Port + ' --no-open') -WorkingDirectory $bootHome -DshHome $bootHome -PassThru -NoNewWindow -RedirectStandardOutput $o -RedirectStandardError $e
        $deadline = (Get-Date).AddSeconds(30)
        $hasUrl = $false
        while ((Get-Date) -lt $deadline) {
            $all = (Protect-Text (Read-SharedText $o)) + (Protect-Text (Read-SharedText $e))
            if ($all -match 'dsh web:\s*http://127\.0\.0\.1:' + $Port + '/\?token=') { $hasUrl = $true; break }
            if ($p.HasExited) { break }
            Start-Sleep -Milliseconds 500
        }
        Check 'exam profile Web 能启动（无凭据探针）' $hasUrl $(if ($hasUrl) { '临时隔离 home 启动成功；未加载真实凭据' } else { '未看到 dsh web URL' })
    }
    catch { Check 'exam profile Web 能启动（无凭据探针）' $false (Protect-Text $_.Exception.Message) }
    finally {
        try { if ($p -and -not $p.HasExited) { $p.Kill() } } catch { }
        Remove-Item -LiteralPath $o, $e -ErrorAction SilentlyContinue
        $resolvedBoot = [System.IO.Path]::GetFullPath($bootHome)
        $tempRoot = [System.IO.Path]::GetFullPath($env:TEMP).TrimEnd('\') + '\'
        if ($resolvedBoot.StartsWith($tempRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            Remove-Item -LiteralPath $resolvedBoot -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

# 10) 上一场考生的独立数据目录是否已清理（里面有考生对话，不清会残留到下一场）
$candRoot = Join-Path $proj 'state\candidates'
if (Test-Path $candRoot) {
    $left = @(Get-ChildItem $candRoot -Directory -ErrorAction SilentlyContinue)
    Check '考生独立数据目录已清理' ($left.Count -eq 0) $(if ($left.Count -eq 0) { 'state\candidates 为空' } else { '有 ' + $left.Count + ' 个旧考生 home，归档后删除：' + (($left | ForEach-Object Name) -join ',') }) -WarnOnly
}
else {
    Check '考生独立数据目录已清理' $true 'state\candidates 不存在（无需清理）'
}
# 11) 对话隔离脚本存在（双人考试开考前自己再跑一次做实测）
Check '对话隔离检查脚本存在' (Test-Path (Join-Path $proj 'scripts\verify-conversation-isolation.ps1')) 'scripts\verify-conversation-isolation.ps1'

Write-Host ''
Write-Host ("== 结果：FAIL={0} WARN={1} ==" -f $red, $yellow)
Write-Host ''
Write-Host '说明：'
Write-Host '  - FAIL 必须清零才能开考；WARN 是已知/不影响开考的项（例如磁盘配额本机不强制）。'
Write-Host '  - 不创建沙箱、不改正式 profile、不写 answers/；Web 探针只使用临时隔离 home，结束后删除。'
exit $(if ($red -gt 0) { 1 } else { 0 })
