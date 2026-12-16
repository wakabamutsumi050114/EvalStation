# start-exam-session-bg.ps1 - automation-friendly candidate session launcher.
#
# Same steps as start-exam-session.ps1 (validate sandbox, bind profile, start
# `dsh --profile exam --port <Port>`), but:
#   * the DSH web process is started DETACHED with its own log file, so the URL
#     with the access token can be read while the exam is running;
#   * this script prints CANDIDATE_PID= and CANDIDATE_URL= as soon as the token
#     URL appears, then waits for the process (use it as a background job);
#   * it never opens a browser - the proctor opens the browser under observation.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts\start-exam-session-bg.ps1 -SessionId exam-...
param(
    [Parameter(Mandatory = $true)][string]$SessionId,
    [int]$Port = 56299,
    [int]$UrlTimeoutSec = 120,
    [switch]$SkipSandboxCheck,
    # This candidate gets their own DSH_HOME under
    # state/candidates/<sessionId>/dsh-home, so their conversation log, history
    # and workspace cache are NOT in the shared ~/.dsh. SharedHome is disabled
    # for RC3 because it also re-introduces credential cross-exposure.
    [switch]$SharedHome,
    [string]$CredentialRef = '',
    [string]$CredentialSourceHome = ''
)

$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_redact.ps1')
. (Join-Path $PSScriptRoot '_process_env.ps1')
. (Join-Path $PSScriptRoot '_dsh.ps1')
$logDir = Join-Path $proj 'state\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$outLog = Join-Path $logDir ("candidate-" + $SessionId + ".out.log")
$errLog = Join-Path $logDir ("candidate-" + $SessionId + ".err.log")
$pidFile = Join-Path $logDir ("candidate-" + $SessionId + ".pid")
$utf8 = [System.Text.UTF8Encoding]::new($false)

# --- per-candidate DSH_HOME (conversation + credential isolation) -----------
if ($SharedHome) {
    throw '-SharedHome is disabled for RC3: use a fresh isolated candidate DSH_HOME.'
}
$sourceHome = if ($CredentialSourceHome) { $CredentialSourceHome } elseif ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $env:USERPROFILE '.dsh' }
if ($SessionId -notmatch '^[a-z0-9][a-z0-9-]{2,40}$') {
    throw "SessionId must match ^[a-z0-9][a-z0-9-]{2,40}$ (got '$SessionId')"
}
if (-not $CredentialRef) {
    throw '-CredentialRef is required. Provision exactly one provider ref; never copy the whole credentials file.'
}
$dshHome = Join-Path $proj ('state\candidates\' + $SessionId + '\dsh-home')
New-Item -ItemType Directory -Force -Path $dshHome | Out-Null
if (Test-Path -LiteralPath (Join-Path $dshHome '.env')) { throw 'unexpected .env in isolated candidate DSH_HOME; refusing ambient credential fallback' }
Write-Host ("DSH_HOME: " + $dshHome + ' (per-candidate, isolated)')

# 1) the sandbox must exist and be active
if (-not $SkipSandboxCheck) {
    . (Join-Path $PSScriptRoot '_candidate_status.ps1')
    $st = Get-ExamCandidateStatus -SessionId $SessionId
    Write-Host ("sandbox: " + $st.sandbox_id + " state=" + $st.sandbox_state + " expires=" + $st.expires_at)
}

# 2) Provision one credential ref, then bind the exam profile INSIDE this
# candidate's isolated DSH_HOME. No whole-file copy or hardlink is performed.
Write-Host ("provisioning single credential ref: " + $CredentialRef)
$python = (Get-Command python.exe -ErrorAction Stop).Source
$provOut = & $python (Join-Path $proj 'scripts\provision_credentials.py') --source-home $sourceHome --target-home $dshHome --ref $CredentialRef 2>&1
if ($LASTEXITCODE -ne 0) {
    throw ('credential provisioning failed: ' + ((($provOut | ForEach-Object { "$_" }) -join "`n")))
}
Write-Host ("binding " + (Join-Path $dshHome 'profiles\exam') + " ...")
& powershell -NoProfile -File (Join-Path $PSScriptRoot 'install-exam-profile.ps1') -SessionId $SessionId -DshHome $dshHome -Force | Out-Null

if ($LASTEXITCODE -ne 0) { throw 'isolated exam profile setup failed' }

# 3) start `dsh --profile exam` detached, logs to files
$dsh = Resolve-DshRuntime
$node = $dsh.NodeExecutable
$bin = $dsh.BinPath
# NOTE: do not Test-Path $bin here. When DSH ships inside app.asar, PowerShell
# cannot see the archive contents, but the Electron binary (ELECTRON_RUN_AS_NODE=1)
# can. Pass the path through: a missing file surfaces in the boot log instead.
if ($bin -notmatch '\.asar\\' -and -not (Test-Path -LiteralPath $bin)) { throw "dsh bin.js not found: $bin" }

Set-Content -LiteralPath $outLog -Value '' -Encoding ASCII
Set-Content -LiteralPath $errLog -Value '' -Encoding ASCII

# Start-Process -RedirectStandardOutput writes straight into the log files, so
# the boot log can be tailed while the process runs (no PowerShell runspace is
# needed on a threadpool thread, unlike ReadToEndAsync().ContinueWith).
$argList = '"' + $bin + '" --profile exam --port ' + $Port + ' --no-open'
$proc = Start-ExamChildProcess -FilePath $node -ArgumentList @($argList) -WorkingDirectory $dshHome -DshHome $dshHome -PassThru `
    -NoNewWindow -RedirectStandardOutput $outLog -RedirectStandardError $errLog
[System.IO.File]::WriteAllText($pidFile, [string]$proc.Id, $utf8)

Write-Host ("CANDIDATE_PID=" + $proc.Id)
Write-Host ("CANDIDATE_DSH_HOME=" + $dshHome)

# Start-Process -RedirectStandardOutput holds the log files open for writing, so
# [System.IO.File]::ReadAllText (FileShare.Read) FAILS with "used by another
# process" and the URL is never seen. MEASURED 2026-12-11: that bug made this
# wrapper report "no token URL" although the session was up. Read with
# FileShare.ReadWrite instead.
function Read-SharedText([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return '' }
    $fs = $null
    try {
        $fs = [System.IO.File]::Open($path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
        $sr = New-Object System.IO.StreamReader($fs, [System.Text.Encoding]::UTF8)
        $text = $sr.ReadToEnd()
        $sr.Dispose()
        return $text
    }
    catch { return '' }
    finally { if ($fs) { $fs.Dispose() } }
}

$deadline = (Get-Date).AddSeconds($UrlTimeoutSec)
$url = $null
while ((Get-Date) -lt $deadline) {
    $all = ''
    foreach ($f in @($outLog, $errLog)) { $all += (Read-SharedText $f) }
    $m = [regex]::Match($all, 'dsh web:\s*(http://127\.0\.0\.1:\d+/\?token=[A-Za-z0-9._~%-]+)')
    if ($m.Success) { $url = $m.Groups[1].Value; break }
    if ($proc.HasExited) { break }
    Start-Sleep -Milliseconds 500
}

if (-not $url) {
    Write-Host 'no token URL appeared. log tail:' -ForegroundColor Red
    foreach ($f in @($outLog, $errLog)) {
        if (Test-Path -LiteralPath $f) {
            Write-Host ("--- " + $f + " ---")
            Get-Content -LiteralPath $f -Tail 25 | ForEach-Object { Write-Host (Protect-Text $_) }
        }
    }
    exit 1
}

Write-Host ("CANDIDATE_URL=" + $url)
# The token is now known to the caller; mask it in the redirected log so it does
# not sit on disk for another same-account process to pick up.
$maskedLogs = Redact-Logs @($outLog, $errLog)
if ($maskedLogs.Count -gt 0) { Write-Host ("token masked in: " + ($maskedLogs -join ', ')) }
Write-Host 'candidate process is running; this script now waits for it.'
Write-Host 'to stop it: kill the PID above, or Ctrl+C this job.'

$proc.WaitForExit()
Write-Host ("candidate process exited with code " + $proc.ExitCode)
if (Test-Path -LiteralPath $errLog) { Get-Content -LiteralPath $errLog -Tail 10 | ForEach-Object { Write-Host ("ERR " + (Protect-Text $_)) } }
exit 0
