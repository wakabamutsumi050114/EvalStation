# prepare-candidate-browser.ps1 - optionally preselect a model, then open a
# normal candidate browser with the same dedicated profile and NO debug port.
# Selector interaction only: it never types a prompt or calls a model.
param(
    [Parameter(Mandatory = $true)][string]$Url,
    [Parameter(Mandatory = $true)][string]$Model,
    [string]$Label = '',
    [int]$DshPort = 56299,
    [int]$SelectionDebugPort = 0,
    [string]$OutDir = ''
)

$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_dsh.ps1')
if (-not $Label) { $Label = 'cand-' + (Get-Random -Minimum 1000 -Maximum 9999) }
$edgeCandidates = @(
    'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    'C:\Program Files\Microsoft\Edge\Application\msedge.exe'
)
$edge = $edgeCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $edge) { throw 'msedge.exe not found' }
$profileDir = Join-Path $env:TEMP ('exam-browser-' + $Label)
New-Item -ItemType Directory -Force -Path $profileDir | Out-Null
if ($SelectionDebugPort -le 0) { $SelectionDebugPort = Get-Random -Minimum 9300 -Maximum 9500 }
if (-not $OutDir) { $OutDir = Join-Path $proj ('state\logs\model-select-' + $Label) }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

function Wait-Tcp([int]$port, [int]$timeoutSec) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) { return $true }
        Start-Sleep -Milliseconds 250
    }
    return $false
}

$selectionArgs = @(
    '--headless=new', '--disable-gpu', '--disable-extensions', '--no-first-run',
    '--no-default-browser-check', '--window-size=1500,1000',
    ('--remote-debugging-port=' + $SelectionDebugPort),
    ('--user-data-dir=' + $profileDir), $Url
)
$selectionProcess = Start-Process -FilePath $edge -ArgumentList $selectionArgs -PassThru
$selected = $false
try {
    if (-not (Wait-Tcp $SelectionDebugPort 30)) { throw 'selection browser debug port did not open' }
    $env:ELECTRON_RUN_AS_NODE = '1'
    $node = (Resolve-DshRuntime).NodeExecutable
    $probe = Join-Path $proj 'tests\harness\model-selector-probe.mjs'
    $outFile = Join-Path $OutDir 'selection.json'
    $errFile = Join-Path $OutDir 'selection.err.log'
    $argLine = @(
        ('"' + $probe + '"'), 'select', '--debug-port', [string]$SelectionDebugPort,
        '--match', ('127.0.0.1:' + $DshPort), '--out', ('"' + $OutDir + '"'),
        '--name', ('"' + $Model + '"')
    ) -join ' '
    $p = Start-Process -FilePath $node -ArgumentList $argLine -PassThru -Wait -NoNewWindow -RedirectStandardOutput $outFile -RedirectStandardError $errFile
    if ($p.ExitCode -ne 0) { throw ('model selection failed: ' + [System.IO.File]::ReadAllText($errFile)) }
    $result = [System.IO.File]::ReadAllText($outFile) | ConvertFrom-Json
    $selected = [bool]$result.ok -and -not [bool]$result.stillUnselected
    if (-not $selected) { throw 'model selector did not confirm the requested model' }
}
catch {
    Write-Host ('MODEL_SELECTION_WARNING=' + $_.Exception.Message)
}
finally {
    & taskkill.exe /PID $selectionProcess.Id /T /F 2>$null | Out-Null
    Start-Sleep -Milliseconds 500
}

$browserArgs = @(
    '--no-first-run', '--no-default-browser-check', '--disable-extensions',
    '--window-size=1500,1000', ('--user-data-dir=' + $profileDir), $Url
)
$browser = Start-Process -FilePath $edge -ArgumentList $browserArgs -PassThru
Write-Host ('BROWSER_PID=' + $browser.Id)
Write-Host ('USER_DATA_DIR=' + $profileDir)
Write-Host ('MODEL_SELECTED=' + $(if ($selected) { $Model } else { 'manual-required' }))
Write-Host ('DEBUG_PORT=none')
if (-not $selected) { exit 3 }
exit 0
