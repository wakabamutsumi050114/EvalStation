# install-exam-profile.ps1 - create the exam-mode DSH profile (ADDITIVE).
#
# This does NOT modify the existing "desktop" profile. It creates a new
# profiles\exam\ directory. Because it writes outside the session workspace,
# it must be approved by the operator before running.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File install-exam-profile.ps1 -SessionId exam-20261127-a-01
#
# After it runs you MUST start a NEW session on the exam profile and verify the
# tool list (the script prints the checklist).
param(
    [string]$SessionId = '',
    [string]$Distro = '',
    [switch]$Force,
    [switch]$ScaffoldOnly,
    # Per-candidate data root. When set, the profile is written under
    # <DshHome>/profiles/exam instead of the shared ~/.dsh, so this candidate's
    # session log / history / workspace cache live in their own directory and
    # cannot be listed by another candidate's browser page.
    [string]$DshHome = ''
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_wsl.ps1')
if (-not $Distro) { $Distro = Resolve-ExamDistro }
$project = Split-Path -Parent $PSScriptRoot
$sourceHome = if ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $env:USERPROFILE '.dsh' }
$dshHome = if ($DshHome) { $DshHome } else { $sourceHome }

# Credentials are deliberately NOT copied or hardlinked here. The launcher
# provisions exactly one provider ref into the isolated home with
# provision_credentials.py before this script creates the profile scaffold.
if ($dshHome -ne $sourceHome) {
    Write-Host "isolated DSH_HOME: $dshHome"
    New-Item -ItemType Directory -Force -Path $dshHome | Out-Null
}
$profileDir = Join-Path $dshHome 'profiles\exam'

if (-not $ScaffoldOnly) {
    if (-not $SessionId) {
        throw "-SessionId is required (or use -ScaffoldOnly to create the profile without binding a candidate)"
    }
    if (-not ($SessionId -match '^[a-z0-9][a-z0-9-]{2,40}$')) {
        throw "SessionId must match ^[a-z0-9][a-z0-9-]{2,40}$ (got '$SessionId')"
    }
}

if ((Test-Path $profileDir) -and -not $Force) {
    throw "Profile already exists: $profileDir  (re-run with -Force to overwrite the patch files)"
}

Write-Host "creating exam profile at $profileDir"
New-Item -ItemType Directory -Force -Path $profileDir | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $profileDir 'node_modules') | Out-Null

# 1) Profile manifest: only dsh-base + the exam gateway.
$manifest = [ordered]@{
    name         = 'dsh-profile-exam'
    private      = $true
    description  = 'Exam-mode DSH profile: sandbox-only tool surface (dsh-exam-gateway).'
    dependencies = [ordered]@{
        'dsh-exam-gateway' = 'link:' + ((Join-Path $project 'exam-gateway') -replace '\\', '/')
    }
    dsh          = [ordered]@{
        profile = [ordered]@{
            # ONLY dsh-base is a bundle here. dsh-exam-gateway is a *plugin*, not a
            # bundle: it is declared as a dependency and mounted by the profile
            # patch below with this candidate's session id. Listing it as a bundle
            # too made it mount twice (once with an empty sessionId from its own
            # cordis.patch.yml, once with the bound id from the profile patch) -
            # measured with `dsh --profile exam --dump-config` on 2026-12-11.
            # web-app is the app surface a candidate actually uses. The exam patch
            # disables the preset registry + every tool plugin, so the surface stays
            # at the five exam_* tools (measured 2026-12-11 on this composition).
            bundles = @('@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app')
        }
    }
}
# PS 5.1's `-Encoding UTF8` writes a BOM. DSH parses package.json with JSON.parse
# and does NOT strip a BOM, so a BOM here makes the profile fail to boot at all
# ("SyntaxError: Unexpected token '﻿'"). Write BOM-free UTF-8 explicitly.
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$manifestPath = Join-Path $profileDir 'package.json'
[System.IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 8) + "`n", $utf8NoBom)

# 2) Patch layer: disable every host-facing tool id, fail-closed approvals.
Copy-Item (Join-Path $project 'exam-profile\cordis.patch.yml') (Join-Path $profileDir 'cordis.patch.yml') -Force
# The shipped patch carries a decoy workspaceRoot pointing at the author's machine.
# Rewrite it to THIS project so the profile keeps working when the project moves.
$workspaceDecoy = Join-Path $project 'tmp\exam-workspace'
New-Item -ItemType Directory -Force -Path $workspaceDecoy | Out-Null
$patchFile = Join-Path $profileDir 'cordis.patch.yml'
$patchText = [System.IO.File]::ReadAllText($patchFile)
$wsPath = ($workspaceDecoy -replace '\\', '/')
$patchText = $patchText -replace "(?m)^(\s*)workspaceRoot:\s*'[^']*'", ('$1' + "workspaceRoot: '" + $wsPath + "'")
[System.IO.File]::WriteAllText($patchFile, $patchText, $utf8NoBom)

# 3) Gateway plugin, with this candidate's session id bound in config.
$gatewayDir = Join-Path $profileDir 'node_modules\dsh-exam-gateway'
Write-Host "linking gateway into $gatewayDir"
if (Test-Path $gatewayDir) { Remove-Item -Recurse -Force $gatewayDir }
Copy-Item -Recurse (Join-Path $project 'exam-gateway') $gatewayDir

$gatewayPatch = @"
- insert:
    - id: exam-gateway
      name: 'dsh-exam-gateway'
      config:
        sessionId: '$SessionId'
        runner: 'wsl'
        wslDistro: '$Distro'
        projectDir: '$(($project -replace '\\', '\\'))'
        defaultTimeoutSec: 120
        maxOutputBytes: 65536
        exposeSubmit: true
        checkExamTools: true
"@
[System.IO.File]::WriteAllText((Join-Path $profileDir 'cordis.gateway.patch.yml'), $gatewayPatch, $utf8NoBom)

# Merge the gateway insert into the profile patch layer (append).
# Only `cordis.patch.yml` is auto-loaded by the launcher (PROFILE_PATCH_FILENAME);
# the separate gateway file above is kept for reference/overlay use.
[System.IO.File]::AppendAllText((Join-Path $profileDir 'cordis.patch.yml'), "`n# --- exam gateway (session-bound) -------------------------------------------`n", $utf8NoBom)
[System.IO.File]::AppendAllText((Join-Path $profileDir 'cordis.patch.yml'), $gatewayPatch, $utf8NoBom)

Write-Host ""
Write-Host "=== DONE. Now do all of this, in order ===" -ForegroundColor Green
Write-Host "1. Create the sandbox for this candidate (proctor side):"
Write-Host "     powershell -File '$project\scripts\run-examctl.ps1' create --session $SessionId"
Write-Host "     powershell -File '$project\scripts\run-examctl.ps1' import --session $SessionId --package <task dir>"
Write-Host "2. Start a NEW session on the exam profile (do NOT reuse an existing session):"
Write-Host "     `$env:DSH_PROFILE = 'exam'; dsh web --port 56299"
Write-Host "3. In that new session, VERIFY the actual tool list. Expected:"
Write-Host "     ONLY exam_exec / exam_read / exam_write / exam_status / exam_submit"
Write-Host "     ABSENT: pwsh, read, write, edit, glob, grep, web_fetch, subagent,"
Write-Host "             workflow, schedule_*, plugin_manager, video_*, audio_*, harness2"
Write-Host "   If any host tool is still present, STOP - the profile is not isolating."
Write-Host "4. After the exam:"
Write-Host "     powershell -File '$project\scripts\run-examctl.ps1' export --session $SessionId"
Write-Host "     powershell -File '$project\scripts\run-examctl.ps1' destroy --session $SessionId"
Write-Host "     powershell -File '$project\scripts\run-examctl.ps1' verify-residue --session $SessionId"
Write-Host ""
Write-Host "NOTE: this profile is additive; the existing 'desktop' profile is untouched." -ForegroundColor Yellow
Write-Host "NOTE: the profile has NOT been boot-tested yet - step 3 is the test." -ForegroundColor Yellow