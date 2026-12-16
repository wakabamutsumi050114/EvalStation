# run-exam-exec.ps1 - TEST ONLY: prove the exam tools really execute.
#
# Composition: dsh-base + dsh-web-app (an app surface that keeps the process alive
# long enough for wsl/examctl round trips) + the profile patch from
# ~/.dsh/profiles/exam (host tools disabled, gateway inserted with a bound session)
# + dsh-exam-probe in execution mode (tests\harness\out\probe-exec.flag).
#
# The probe calls exam_status / exam_exec / exam_write / exam_read through their
# real tool definitions: gateway -> wsl -> examctl -> the live sandbox. No model
# call is involved, so no credentials are needed. The tool SURFACE itself is
# measured separately on the headless composition (run-exam-boot.ps1), which is
# the cleaner one; this run only proves the execution path works.
param(
    [string]$SessionId = 'examprof-20261211-a01',
    [int]$TimeoutSec = 150
)

$ErrorActionPreference = 'Stop'
# this script lives in <project>/tests/harness, so the project root is two levels up
$proj = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$profileRoot = Join-Path $env:USERPROFILE '.dsh\profiles'
$name = 'exam-exec'
$dir = Join-Path $profileRoot $name
$utf8 = New-Object System.Text.UTF8Encoding($false)
# project path comes from the caller, never hardcoded
$env:EXAM_PROBE_OUT = Join-Path $proj 'tests\harness\out'
New-Item -ItemType Directory -Force -Path $env:EXAM_PROBE_OUT | Out-Null
$probeFile = Join-Path $proj 'tests\harness\out\tool-registry.json'
$flagFile = Join-Path $proj 'tests\harness\out\probe-exec.flag'

& powershell -ExecutionPolicy Bypass -File (Join-Path $proj 'scripts\install-exam-profile.ps1') -SessionId $SessionId -Force | Out-Null

if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
New-Item -ItemType Directory -Force -Path (Join-Path $dir 'node_modules') | Out-Null
$manifest = @{
    name = "dsh-profile-$name"
    private = $true
    description = 'TEST ONLY: exam restriction layer + web app surface + execution probe.'
    dependencies = @{
        'dsh-exam-gateway' = 'link:' + ((Join-Path $proj 'exam-gateway') -replace '\\', '/')
        'dsh-exam-probe' = 'link:' + ((Join-Path $proj 'tests\harness\exam-probe') -replace '\\', '/')
    }
    dsh = @{ profile = @{ bundles = @('@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app') } }
}
[System.IO.File]::WriteAllText((Join-Path $dir 'package.json'), ($manifest | ConvertTo-Json -Depth 8), $utf8)
Copy-Item -Recurse (Join-Path $profileRoot 'exam\node_modules\dsh-exam-gateway') (Join-Path $dir 'node_modules\dsh-exam-gateway')
Copy-Item -Recurse (Join-Path $proj 'tests\harness\exam-probe') (Join-Path $dir 'node_modules\dsh-exam-probe')
$patch = "# --- TEST ONLY: execution probe --------------------------------------------`n- insert:`n    - id: exam-probe`n      name: 'dsh-exam-probe'`n`n" + [System.IO.File]::ReadAllText((Join-Path $profileRoot 'exam\cordis.patch.yml'), $utf8)
[System.IO.File]::WriteAllText((Join-Path $dir 'cordis.patch.yml'), $patch, $utf8)

Remove-Item $probeFile -ErrorAction SilentlyContinue
[System.IO.File]::WriteAllText($flagFile, 'go', $utf8)

$node = $env:DSH_NODE_EXECUTABLE
if (-not $node) { throw 'Set DSH_NODE_EXECUTABLE before running the developer harness.' }
$installDir = $env:DSH_INSTALL_DIR
if (-not $installDir) { $installDir = Join-Path (Split-Path -Parent $node) 'resources\app.asar\dsh\node_modules\@deepseek-ai\dsh' }
$bin = Join-Path $installDir 'lib\bin.js'
$argLine = '"' + $bin + '" --profile ' + $name + ' --port 18130'
$env:ELECTRON_RUN_AS_NODE = '1'
$startInfo = New-Object System.Diagnostics.ProcessStartInfo
$startInfo.FileName = $node
$startInfo.Arguments = $argLine
$startInfo.WorkingDirectory = $proj
$startInfo.UseShellExecute = $false
$startInfo.RedirectStandardOutput = $true
$startInfo.RedirectStandardError = $true

try {
    $process = [System.Diagnostics.Process]::Start($startInfo)
    $stdoutTask = $process.StandardOutput.ReadToEndAsync()
    $stderrTask = $process.StandardError.ReadToEndAsync()
    if (-not $process.WaitForExit($TimeoutSec * 1000)) {
        Write-Host "TIMEOUT after $TimeoutSec s - killing the test process"
        try { $process.Kill() } catch { }
    }
    Write-Host "boot exit=$($process.ExitCode)"
    $stderr = $stderrTask.Result
    if ($stderr) { Write-Host '--- stderr (first 8 lines) ---'; ($stderr -split "`n" | Select-Object -First 8) -join "`n" }
}
finally {
    Remove-Item $flagFile -ErrorAction SilentlyContinue
}

Write-Host '--- execution results ---'
if (Test-Path $probeFile) { Get-Content $probeFile -Raw } else { 'NO PROBE FILE' }
