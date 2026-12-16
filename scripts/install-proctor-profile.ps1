# install-proctor-profile.ps1 - create the AI-proctor DSH profile (ADDITIVE).
#
# The proctor profile is the mirror image of the exam profile:
#   * every host-facing tool plugin is disabled (same list as the exam profile)
#   * the ONLY tool provider left is dsh-proctor-gateway, whose examctl verbs are
#     restricted to status/cat (read-only) and which has no sandbox write tool
#   * it is bound to the candidate sessions it is allowed to observe
#
# Usage (single candidate):
#   powershell -ExecutionPolicy Bypass -File install-proctor-profile.ps1 -SessionId exam-a -HttpPort 56299 -DebugPort 9226
# Usage (two candidates):
#   powershell -ExecutionPolicy Bypass -File install-proctor-profile.ps1 -SessionsFile .\sessions.json
#     sessions.json: [{"id":"exam-a","httpPort":56299,"debugPort":9226},{"id":"exam-b","httpPort":56300,"debugPort":9227}]
param(
    [string]$SessionId = '',
    [int]$HttpPort = 0,
    [int]$DebugPort = 0,
    [string]$SessionsFile = '',
    [string]$DshHome = '',
    [string]$Distro = '',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_wsl.ps1')
. (Join-Path $PSScriptRoot '_dsh.ps1')
if (-not $Distro) { $Distro = Resolve-ExamDistro }
$proj = Split-Path -Parent $PSScriptRoot
$homeRoot = if ($DshHome) { $DshHome } else { Join-Path $proj 'state\proctor\dsh-home' }
$profileDir = Join-Path $homeRoot 'profiles\proctor'
$utf8 = New-Object System.Text.UTF8Encoding($false)

# --- session allowlist -------------------------------------------------------
$sessions = @()
if ($SessionsFile) {
    if (-not (Test-Path -LiteralPath $SessionsFile)) { throw "SessionsFile not found: $SessionsFile" }
    # PS 5.1: `@(Get-Content | ConvertFrom-Json)` wraps the returned Object[] in a
    # ONE-element array, so the loop below would treat the whole array as one
    # session (httpPort became System.Object[]). Normalise explicitly.
    $parsed = Get-Content -LiteralPath $SessionsFile -Raw | ConvertFrom-Json
    if ($parsed -is [System.Array]) { $sessions = $parsed } else { $sessions = @($parsed) }
}
elseif ($SessionId) {
    $sessions = @([pscustomobject]@{ id = $SessionId; httpPort = $HttpPort; debugPort = $DebugPort })
}
if (-not $sessions -or $sessions.Count -eq 0) {
    throw 'give -SessionId (with -HttpPort/-DebugPort) or -SessionsFile'
}
foreach ($s in $sessions) {
    if ($s.id -notmatch '^[a-z0-9][a-z0-9-]{2,40}$') { throw "bad session id '$($s.id)'" }
}

if ((Test-Path $profileDir) -and -not $Force) {
    throw "Proctor profile already exists: $profileDir (re-run with -Force)"
}

Write-Host "creating proctor profile at $profileDir"
New-Item -ItemType Directory -Force -Path $profileDir | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $profileDir 'node_modules') | Out-Null

$manifest = [ordered]@{
    name         = 'dsh-profile-proctor'
    private      = $true
    description  = 'AI proctor profile: read-only monitoring + flag + cut/terminate. No sandbox write tool.'
    dependencies = [ordered]@{
        'dsh-proctor-gateway' = 'link:' + ((Join-Path $proj 'proctor-gateway') -replace '\\', '/')
    }
    dsh          = [ordered]@{
        profile = [ordered]@{
            bundles = @('@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app')
        }
    }
}
[System.IO.File]::WriteAllText((Join-Path $profileDir 'package.json'), ($manifest | ConvertTo-Json -Depth 8) + "`n", $utf8)

# Same host-tool disable layer as the exam profile.
Copy-Item (Join-Path $proj 'proctor-profile\cordis.patch.yml') (Join-Path $profileDir 'cordis.patch.yml') -Force
# Rewrite the decoy workspaceRoot to this project (keeps the profile valid after a move).
$workspaceDecoy = Join-Path $proj 'tmp\exam-workspace'
New-Item -ItemType Directory -Force -Path $workspaceDecoy | Out-Null
$patchFile = Join-Path $profileDir 'cordis.patch.yml'
$patchText = [System.IO.File]::ReadAllText($patchFile)
$wsPath = ($workspaceDecoy -replace '\\', '/')
$patchText = $patchText -replace "(?m)^(\s*)workspaceRoot:\s*'[^']*'", ('$1' + "workspaceRoot: '" + $wsPath + "'")
[System.IO.File]::WriteAllText($patchFile, $patchText, $utf8)

$gatewayDir = Join-Path $profileDir 'node_modules\dsh-proctor-gateway'
if (Test-Path $gatewayDir) { Remove-Item -Recurse -Force $gatewayDir }
Copy-Item -Recurse (Join-Path $proj 'proctor-gateway') $gatewayDir

# --- build the gateway insert (sessions list) --------------------------------
$projFwd = ($proj -replace '\\', '/')
$nodeExe = (Resolve-DshRuntime).NodeExecutable
$nodeFwd = ($nodeExe -replace '\\', '/')

$lines = New-Object System.Collections.Generic.List[string]
$lines.Add('')
$lines.Add('# --- proctor gateway (session allowlist, read-only + cut/terminate) ----------')
$lines.Add('- insert:')
$lines.Add('    - id: proctor-gateway')
$lines.Add('      name: ''dsh-proctor-gateway''')
$lines.Add('      config:')
$lines.Add("        projectDir: '$projFwd'")
$lines.Add("        runner: 'wsl'")
$lines.Add("        wslDistro: '$Distro'")
$lines.Add("        pageObserver: 'scripts/proctor-page.mjs'")
$lines.Add("        nodeExe: '$nodeFwd'")
$lines.Add('        sessions:')
foreach ($s in $sessions) {
    $lines.Add("          - id: '$($s.id)'")
    $lines.Add("            httpPort: $([int]$s.httpPort)")
    $lines.Add("            debugPort: $([int]$s.debugPort)")
}
[System.IO.File]::AppendAllText((Join-Path $profileDir 'cordis.patch.yml'), ($lines -join "`n") + "`n", $utf8)

Write-Host ''
Write-Host '=== PROCTOR PROFILE READY ===' -ForegroundColor Green
Write-Host ("sessions: " + (($sessions | ForEach-Object { $_.id + ' (http ' + $_.httpPort + ', debug ' + $_.debugPort + ')' }) -join '; '))
Write-Host 'Start it with:'
Write-Host ("  powershell -File '$proj\scripts\start-proctor-session.ps1' -Port 56310 -NoOpen")
Write-Host 'Then verify the tool surface is ONLY proctor_* (no pwsh/read/write/exam_exec).'
