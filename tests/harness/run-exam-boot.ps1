# run-exam-boot.ps1 - TEST ONLY: boot the exam restriction layer and dump its tool registry.
#
# Composition: @deepseek-ai/dsh-base + @deepseek-ai/dsh-headless (app surface so the
# process can boot and exit) + the profile patch from ~/.dsh/profiles/exam (all host
# tool plugins disabled, exam gateway inserted with a bound session) + dsh-exam-probe
# (records every tool registration; registers no tool itself).
#
# The model call fails with MISSING_CREDENTIAL on purpose: the measurement happens
# during mount, before the model request. Exit code is therefore 1 and is expected.
param(
    [string]$SessionId = 'examprof-20261211-a01'
)

$ErrorActionPreference = 'Stop'
# this script lives in <project>/tests/harness, so the project root is two levels up
$proj = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$profileRoot = Join-Path $env:USERPROFILE '.dsh\profiles'
$boot = Join-Path $profileRoot 'exam-boot'
$utf8 = New-Object System.Text.UTF8Encoding($false)

# 1) regenerate the real exam profile (BOM-free writes, current distro/paths)
& powershell -ExecutionPolicy Bypass -File (Join-Path $proj 'scripts\install-exam-profile.ps1') -SessionId $SessionId -Force | Out-Null

# 2) rebuild the test profile layer
if (-not (Test-Path $boot)) { New-Item -ItemType Directory -Force -Path $boot | Out-Null }
$manifest = @{
    name = 'dsh-profile-exam-boot'
    private = $true
    description = 'TEST ONLY: exam restriction layer + headless app surface + registry probe.'
    dependencies = @{
        'dsh-exam-gateway' = 'link:' + ((Join-Path $proj 'exam-gateway') -replace '\\', '/')
        'dsh-exam-probe' = 'link:' + ((Join-Path $proj 'tests\harness\exam-probe') -replace '\\', '/')
    }
    dsh = @{ profile = @{ bundles = @('@deepseek-ai/dsh-base', '@deepseek-ai/dsh-headless') } }
}
[System.IO.File]::WriteAllText((Join-Path $boot 'package.json'), ($manifest | ConvertTo-Json -Depth 8), $utf8)

New-Item -ItemType Directory -Force -Path (Join-Path $boot 'node_modules') | Out-Null
if (Test-Path (Join-Path $boot 'node_modules\dsh-exam-gateway')) { Remove-Item -Recurse -Force (Join-Path $boot 'node_modules\dsh-exam-gateway') }
if (Test-Path (Join-Path $boot 'node_modules\dsh-exam-probe')) { Remove-Item -Recurse -Force (Join-Path $boot 'node_modules\dsh-exam-probe') }
Copy-Item -Recurse (Join-Path $profileRoot 'exam\node_modules\dsh-exam-gateway') (Join-Path $boot 'node_modules\dsh-exam-gateway')
Copy-Item -Recurse (Join-Path $proj 'tests\harness\exam-probe') (Join-Path $boot 'node_modules\dsh-exam-probe')

$patch = [System.IO.File]::ReadAllText((Join-Path $profileRoot 'exam\cordis.patch.yml'), $utf8)
$probePatch = "# --- TEST ONLY: registry probe (measurement, registers no tool) -------------`n- insert:`n    - id: exam-probe`n      name: 'dsh-exam-probe'`n`n"
[System.IO.File]::WriteAllText((Join-Path $boot 'cordis.patch.yml'), $probePatch + $patch, $utf8)
New-Item -ItemType Directory -Force -Path (Join-Path $proj 'tmp\exam-workspace') | Out-Null

# 3) boot and collect
# project path comes from the caller, never hardcoded
$env:EXAM_PROBE_OUT = Join-Path $proj 'tests\harness\out'
New-Item -ItemType Directory -Force -Path $env:EXAM_PROBE_OUT | Out-Null
$probeFile = Join-Path $proj 'tests\harness\out\tool-registry.json'
Remove-Item $probeFile -ErrorAction SilentlyContinue
. (Join-Path $proj 'tests\harness\dsh-lib.ps1')
$res = Invoke-Dsh @('--profile', 'exam-boot', 'headless', '--json', 'noop')
Write-Host "boot exit=$($res.ExitCode) (expected 1: no model credentials in this composition)"
$activationWarnings = ($res.Stderr -split "`n" | Where-Object { $_ -match 'did not activate|pending|MISSING_CREDENTIAL' })
Write-Host '--- activation warnings ---'
if ($activationWarnings) { $activationWarnings -join "`n" } else { '(none)' }
Write-Host '--- registry ---'
if (Test-Path $probeFile) { Get-Content $probeFile -Raw } else { 'NO PROBE FILE' }
