# run-proctor-web-surface.ps1 - TEST ONLY: measure the AI proctor's tool surface on the
# REAL composition (dsh-base + dsh-web-app + proctor profile patch + probe).
#
# Expected result: the only tools are the proctor_* set. If pwsh/read/write/exam_exec
# appear, the proctor would be able to influence a candidate and must not be used.
param(
    [int]$WaitSec = 45,
    [int]$Port = 18131
)

$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$profileRoot = Join-Path $env:USERPROFILE '.dsh\profiles'
$name = 'proctor-web'
$dir = Join-Path $profileRoot $name
$utf8 = New-Object System.Text.UTF8Encoding($false)
# project path comes from the caller, never hardcoded
$env:EXAM_PROBE_OUT = Join-Path $proj 'tests\harness\out'
New-Item -ItemType Directory -Force -Path $env:EXAM_PROBE_OUT | Out-Null
$probeFile = Join-Path $proj 'tests\harness\out\tool-registry.json'

& powershell -ExecutionPolicy Bypass -File (Join-Path $proj 'scripts\install-proctor-profile.ps1') `
    -SessionId 'exam-proctor-demo' -HttpPort 0 -DebugPort 0 -Force | Out-Null

if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
New-Item -ItemType Directory -Force -Path (Join-Path $dir 'node_modules') | Out-Null
$manifest = @{
    name = "dsh-profile-$name"
    private = $true
    description = 'TEST ONLY: proctor restriction layer on the web app + registry probe.'
    dependencies = @{
        'dsh-proctor-gateway' = 'link:' + ((Join-Path $proj 'proctor-gateway') -replace '\\', '/')
        'dsh-exam-probe' = 'link:' + ((Join-Path $proj 'tests\harness\exam-probe') -replace '\\', '/')
    }
    dsh = @{ profile = @{ bundles = @('@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app') } }
}
[System.IO.File]::WriteAllText((Join-Path $dir 'package.json'), ($manifest | ConvertTo-Json -Depth 8), $utf8)
Copy-Item -Recurse (Join-Path $profileRoot 'proctor\node_modules\dsh-proctor-gateway') (Join-Path $dir 'node_modules\dsh-proctor-gateway')
Copy-Item -Recurse (Join-Path $proj 'tests\harness\exam-probe') (Join-Path $dir 'node_modules\dsh-exam-probe')
$patch = "# --- TEST ONLY: surface probe ------------------------------------------------`n- insert:`n    - id: exam-probe`n      name: 'dsh-exam-probe'`n`n" + [System.IO.File]::ReadAllText((Join-Path $profileRoot 'proctor\cordis.patch.yml'), $utf8)
[System.IO.File]::WriteAllText((Join-Path $dir 'cordis.patch.yml'), $patch, $utf8)

Remove-Item $probeFile -ErrorAction SilentlyContinue
Remove-Item (Join-Path $proj 'tests\harness\out\probe-exec.flag') -ErrorAction SilentlyContinue

$node = $env:DSH_NODE_EXECUTABLE
if (-not $node) { throw 'Set DSH_NODE_EXECUTABLE before running the developer harness.' }
$installDir = $env:DSH_INSTALL_DIR
if (-not $installDir) { $installDir = Join-Path (Split-Path -Parent $node) 'resources\app.asar\dsh\node_modules\@deepseek-ai\dsh' }
$bin = Join-Path $installDir 'lib\bin.js'
$env:ELECTRON_RUN_AS_NODE = '1'
$startInfo = New-Object System.Diagnostics.ProcessStartInfo
$startInfo.FileName = $node
$startInfo.Arguments = '"' + $bin + '" --profile ' + $name + ' --port ' + $Port
$startInfo.WorkingDirectory = $proj
$startInfo.UseShellExecute = $false
$startInfo.RedirectStandardOutput = $true
$startInfo.RedirectStandardError = $true

$deadline = (Get-Date).AddSeconds($WaitSec)
$process = [System.Diagnostics.Process]::Start($startInfo)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    if (Test-Path $probeFile) { break }
}
try { if (-not $process.HasExited) { $process.Kill() } } catch { }
Start-Sleep -Milliseconds 300
$stderr = ''
try { $stderr = $process.StandardError.ReadToEnd() } catch { }
$stdout = ''
try { $stdout = $process.StandardOutput.ReadToEnd() } catch { }
Write-Host "boot exit=$($process.ExitCode)"
if ($stdout) {
    $gatewayLines = @($stdout -split "`n" | Where-Object { $_ -match 'proctor-gateway' })
    if ($gatewayLines) { Write-Host '--- gateway log ---'; $gatewayLines | ForEach-Object { Write-Host $_ } }
}
if ($stderr) {
    $errLines = @($stderr -split "`n" | Where-Object { $_.Trim() } | Select-Object -First 8)
    if ($errLines) { Write-Host '--- stderr (first 8 lines) ---'; $errLines | ForEach-Object { Write-Host $_ } }
}

if (-not (Test-Path $probeFile)) {
    Write-Host 'FAIL: NO PROBE FILE (boot did not reach tool registration)'
    exit 1
}
$j = Get-Content $probeFile -Raw | ConvertFrom-Json
$names = @()
if ($j.globalDefinitions -is [array]) { $names += @($j.globalDefinitions) }
foreach ($a in @($j.agents)) { if ($a.definitions -is [array]) { $names += @($a.definitions) } }
foreach ($a in @($j.capturedAgents)) { if ($a.definitions -is [array]) { $names += @($a.definitions) } }
$names = @($names | Where-Object { $_ } | Sort-Object -Unique)

Write-Host '--- agent-visible tool surface ---'
Write-Host ("phase=" + $j.phase)
Write-Host ("tools (" + $names.Count + "): " + ($names -join ', '))

$allowed = @('proctor_status', 'proctor_read', 'proctor_audit', 'proctor_page', 'proctor_transcript', 'proctor_flag', 'proctor_cut', 'proctor_terminate')
$unexpected = @($names | Where-Object { $allowed -notcontains $_ })
$missing = @($allowed | Where-Object { $names -notcontains $_ })
$dangerous = @($names | Where-Object { $_ -match '^(pwsh|bash|read|write|edit|glob|grep|web_|subagent|workflow|schedule_|office_|exam_)' })

Write-Host ''
Write-Host ("PASS allowed-only = " + ($unexpected.Count -eq 0))
if ($unexpected.Count -gt 0) { Write-Host ("  UNEXPECTED: " + ($unexpected -join ', ')) -ForegroundColor Red }
Write-Host ("PASS no-dangerous  = " + ($dangerous.Count -eq 0))
if ($dangerous.Count -gt 0) { Write-Host ("  DANGEROUS: " + ($dangerous -join ', ')) -ForegroundColor Red }
if ($missing.Count -gt 0) { Write-Host ("  MISSING (check): " + ($missing -join ', ')) -ForegroundColor Yellow }
$ok = ($unexpected.Count -eq 0) -and ($dangerous.Count -eq 0)
Write-Host ''
if ($ok) { Write-Host 'RESULT: PASS' -ForegroundColor Green } else { Write-Host 'RESULT: FAIL' -ForegroundColor Red }
exit $(if ($ok) { 0 } else { 1 })
