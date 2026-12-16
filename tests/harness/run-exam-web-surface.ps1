# run-exam-web-surface.ps1 - TEST ONLY: measure the tool surface on the REAL
# candidate composition (dsh-base + dsh-web-app + exam profile patch + probe).
#
# Boots the web app on port 18130, lets the probe capture the Agent's visible tool
# set, then kills the process. No model call, no credentials.
param(
    [string]$SessionId = 'examprof-20261211-a01',
    [int]$WaitSec = 40
)

$ErrorActionPreference = 'Stop'
# this script lives in <project>/tests/harness, so the project root is two levels up
$proj = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
. (Join-Path $proj 'scripts\_process_env.ps1')
. (Join-Path $proj 'scripts\_redact.ps1')
$sourceHome = if ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $env:USERPROFILE '.dsh' }
$profileRoot = Join-Path $sourceHome 'profiles'
$name = 'exam-web'
$dir = Join-Path $profileRoot $name
$utf8 = New-Object System.Text.UTF8Encoding($false)
# project path comes from the caller, never hardcoded
$probeRoot = Join-Path $proj ('tests\harness\out\surface-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
$env:EXAM_PROBE_OUT = $probeRoot
New-Item -ItemType Directory -Force -Path $env:EXAM_PROBE_OUT | Out-Null
$probeFile = Join-Path $probeRoot 'tool-registry.json'

& powershell -ExecutionPolicy Bypass -File (Join-Path $proj 'scripts\install-exam-profile.ps1') -SessionId $SessionId -DshHome $sourceHome -Force | Out-Null

if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
New-Item -ItemType Directory -Force -Path (Join-Path $dir 'node_modules') | Out-Null
$manifest = @{
    name = "dsh-profile-$name"
    private = $true
    description = 'TEST ONLY: exam restriction layer on the web app + registry probe.'
    dependencies = @{
        'dsh-exam-gateway' = 'link:' + ((Join-Path $proj 'exam-gateway') -replace '\\', '/')
        'dsh-exam-probe' = 'link:' + ((Join-Path $proj 'tests\harness\exam-probe') -replace '\\', '/')
    }
    dsh = @{ profile = @{ bundles = @('@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app') } }
}
[System.IO.File]::WriteAllText((Join-Path $dir 'package.json'), ($manifest | ConvertTo-Json -Depth 8), $utf8)
Copy-Item -Recurse (Join-Path $profileRoot 'exam\node_modules\dsh-exam-gateway') (Join-Path $dir 'node_modules\dsh-exam-gateway')
Copy-Item -Recurse (Join-Path $proj 'tests\harness\exam-probe') (Join-Path $dir 'node_modules\dsh-exam-probe')
$patch = "# --- TEST ONLY: surface probe ------------------------------------------------`n- insert:`n    - id: exam-probe`n      name: 'dsh-exam-probe'`n`n" + [System.IO.File]::ReadAllText((Join-Path $profileRoot 'exam\cordis.patch.yml'), $utf8)
[System.IO.File]::WriteAllText((Join-Path $dir 'cordis.patch.yml'), $patch, $utf8)

Remove-Item $probeFile -ErrorAction SilentlyContinue
Remove-Item (Join-Path $proj 'tests\harness\out\probe-exec.flag') -ErrorAction SilentlyContinue

$node = $env:DSH_NODE_EXECUTABLE
if (-not $node) { throw 'Set DSH_NODE_EXECUTABLE before running the developer harness.' }
$installDir = $env:DSH_INSTALL_DIR
if (-not $installDir) { $installDir = Join-Path (Split-Path -Parent $node) 'resources\app.asar\dsh\node_modules\@deepseek-ai\dsh' }
$bin = Join-Path $installDir 'lib\bin.js'
$outFile = [System.IO.Path]::GetTempFileName()
$errFile = [System.IO.Path]::GetTempFileName()
$process = Start-ExamChildProcess -FilePath $node -ArgumentList @('"' + $bin + '" --profile ' + $name + ' --port 18130') -WorkingDirectory $sourceHome -DshHome $sourceHome -PassThru -NoNewWindow -RedirectStandardOutput $outFile -RedirectStandardError $errFile
$deadline = (Get-Date).AddSeconds($WaitSec)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    if (Test-Path $probeFile) { break }
}
try { if (-not $process.HasExited) { $process.Kill() } } catch { }
Start-Sleep -Milliseconds 300
$stderr = Protect-Text ([System.IO.File]::ReadAllText($errFile, [System.Text.Encoding]::UTF8))
Remove-Item -LiteralPath $outFile, $errFile -ErrorAction SilentlyContinue
Write-Host 'boot probe completed'
if ($stderr) { Write-Host '--- stderr (first 10 lines) ---'; ($stderr -split "`n" | Select-Object -First 10) -join "`n" }
Write-Host '--- agent tool surface ---'
if (Test-Path $probeFile) {
    $j = Get-Content $probeFile -Raw | ConvertFrom-Json
    Write-Host "phase=$($j.phase)"
    $j.capturedAgents | ForEach-Object { "agent=$($_.id) count=$($_.definitions.Count)`n  $($_.definitions -join ', ')" }
} else { 'NO PROBE FILE' }
