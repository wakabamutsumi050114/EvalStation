# start-proctor-session.ps1 - launch the AI proctor DSH session (native DSH, restricted tools).
#
# The proctor profile exposes ONLY proctor_* tools (read-only monitoring, flag,
# cut/terminate). It cannot write into the candidate sandbox or conversation.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts\start-proctor-session.ps1 -Port 56310
#   powershell -ExecutionPolicy Bypass -File scripts\start-proctor-session.ps1 -Port 56310 -NoOpen
param(
    [int]$Port = 56310,
    [string]$LogTag = '',
    [int]$UrlTimeoutSec = 120,
    [switch]$NoOpen,
    [string]$DshHome = '',
    [string]$CredentialRef = 'PROCTOR_API_KEY',
    [string]$CredentialSourceHome = ''
)

$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_redact.ps1')
. (Join-Path $PSScriptRoot '_process_env.ps1')
. (Join-Path $PSScriptRoot '_dsh.ps1')
$logDir = Join-Path $proj 'state\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
if (-not $LogTag) { $LogTag = 'proctor' }
$outLog = Join-Path $logDir ($LogTag + '.out.log')
$errLog = Join-Path $logDir ($LogTag + '.err.log')
$pidFile = Join-Path $logDir ($LogTag + '.pid')
$utf8 = New-Object System.Text.UTF8Encoding($false)

if (-not $DshHome) { $DshHome = Join-Path $proj 'state\proctor\dsh-home' }
$sourceHome = if ($CredentialSourceHome) { $CredentialSourceHome } elseif ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $env:USERPROFILE '.dsh' }
New-Item -ItemType Directory -Force -Path $DshHome | Out-Null
if (Test-Path -LiteralPath (Join-Path $DshHome '.env')) { throw 'unexpected .env in isolated proctor DSH_HOME; refusing ambient credential fallback' }
$python = (Get-Command python.exe -ErrorAction Stop).Source
$provOut = & $python (Join-Path $proj 'scripts\provision_credentials.py') --source-home $sourceHome --target-home $DshHome --ref $CredentialRef 2>&1
if ($LASTEXITCODE -ne 0) {
    throw ('proctor credential provisioning failed: ' + ((($provOut | ForEach-Object { "$_" }) -join "`n")))
}
Write-Host ("PROCTOR_DSH_HOME=" + $DshHome)
Write-Host ("PROCTOR_CREDENTIAL_REF=" + $CredentialRef)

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

$dsh = Resolve-DshRuntime
$node = $dsh.NodeExecutable
$bin = $dsh.BinPath

try {
    Set-Content -LiteralPath $outLog -Value '' -Encoding ASCII
    Set-Content -LiteralPath $errLog -Value '' -Encoding ASCII
}
catch {
    throw ('cannot truncate ' + $outLog + ' - another proctor DSH is probably still running (check state\logs\' + $LogTag + '.pid): ' + $_.Exception.Message)
}

$argList = '"' + $bin + '" --profile proctor --port ' + $Port + $(if ($NoOpen) { ' --no-open' } else { '' })
$proc = Start-ExamChildProcess -FilePath $node -ArgumentList @($argList) -WorkingDirectory $DshHome -DshHome $DshHome -PassThru `
    -NoNewWindow -RedirectStandardOutput $outLog -RedirectStandardError $errLog
[System.IO.File]::WriteAllText($pidFile, [string]$proc.Id, $utf8)
Write-Host ("PROCTOR_PID=" + $proc.Id)

$deadline = (Get-Date).AddSeconds($UrlTimeoutSec)
$url = $null
while ((Get-Date) -lt $deadline) {
    $all = (Read-SharedText $outLog) + (Read-SharedText $errLog)
    $m = [regex]::Match($all, 'dsh web:\s*(http://127\.0\.0\.1:\d+/\?token=[A-Za-z0-9._~%-]+)')
    if ($m.Success) { $url = $m.Groups[1].Value; break }
    if ($proc.HasExited) { break }
    Start-Sleep -Milliseconds 500
}
if (-not $url) {
    Write-Host 'no token URL appeared. log tail:' -ForegroundColor Red
    foreach ($f in @($outLog, $errLog)) { if (Test-Path -LiteralPath $f) { Get-Content -LiteralPath $f -Tail 25 | ForEach-Object { Protect-Text $_ } } }
    exit 1
}
Write-Host ("PROCTOR_URL=" + $url)
$maskedLogs = Redact-Logs @($outLog, $errLog)
if ($maskedLogs.Count -gt 0) { Write-Host ("token masked in: " + ($maskedLogs -join ', ')) }
Write-Host 'AI proctor is running. Open the URL, then verify the tool list is only proctor_*.'
Write-Host 'to stop: kill the PID above (or end this job).'
$proc.WaitForExit()
Write-Host ("proctor exited with code " + $proc.ExitCode)
exit 0
