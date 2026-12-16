# open-candidate-browser.ps1 - open a candidate page in a DEDICATED browser window.
#
# By default NO DevTools port is exposed: the AI proctor reads the conversation
# from the candidate's isolated DSH_HOME (proctor_transcript), so there is no
# remote-control channel on the machine that another local process could attach to.
# Pass -DebugPort only when you explicitly want live page snapshots (proctor_page);
# that re-opens a local control channel, so it is opt-in.
#
#   powershell -File scripts\open-candidate-browser.ps1 -Url "http://127.0.0.1:56299/?token=..."
#   powershell -File scripts\open-candidate-browser.ps1 -Url "..." -DebugPort 9226   # optional
param(
    [Parameter(Mandatory = $true)][string]$Url,
    [int]$DebugPort = 0,
    [string]$Label = ''
)

$ErrorActionPreference = 'Stop'
if (-not $Label) { $Label = 'candidate-' + (Get-Random -Minimum 1000 -Maximum 9999) }

$edgeCandidates = @(
    'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    'C:\Program Files\Microsoft\Edge\Application\msedge.exe'
)
$edge = $edgeCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $edge) { throw 'msedge.exe not found' }

$profileDir = Join-Path $env:TEMP ('exam-browser-' + $Label)
New-Item -ItemType Directory -Force -Path $profileDir | Out-Null

# --disable-extensions: a reused profile pulled extensions (e.g. Tampermonkey) into
# the page during testing, which is not acceptable for an exam client.
$argList = @(
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-extensions',
    '--window-size=1500,1000',
    "--user-data-dir=$profileDir"
)
if ($DebugPort -gt 0) {
    $argList += "--remote-debugging-port=$DebugPort"
    Write-Host ("DEBUG_PORT=" + $DebugPort + "  (opt-in: exposes a local control channel)")
} else {
    Write-Host 'DEBUG_PORT=none  (proctor reads the transcript from the candidate DSH_HOME)'
}
$argList += $Url

$proc = Start-Process -FilePath $edge -ArgumentList $argList -PassThru
Write-Host ("BROWSER_PID=" + $proc.Id)
Write-Host ("USER_DATA_DIR=" + $profileDir)
Write-Host 'candidate page opened.'
