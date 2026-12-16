# proctor-tick.ps1 - keep the AI proctor awake.
#
# MEASURED 2026-12-12 (rehearsal): a chat-based proctor cannot poll forever - its
# turn ends after a few rounds and it stops observing. This ticker sends a short
# "check now" message to the proctor page at a fixed interval, so the proctor keeps
# doing audit/transcript rounds for the whole exam.
#
# It needs the proctor page to have a DevTools port (start it with
# scripts\open-candidate-browser.ps1 -DebugPort 9225). The proctor page is the
# trusted side; do not reuse that port for a candidate.
#
#   powershell -File scripts\proctor-tick.ps1 -DebugPort 9225 -Match 127.0.0.1:56310 -IntervalSec 90
param(
    [int]$DebugPort = 9225,
    [string]$Match = '127.0.0.1:56310',
    [int]$IntervalSec = 90,
    [int]$MaxMinutes = 180,
    [int]$WaitMs = 45000,
    [string]$Message = 'Continue proctoring: run one check round (proctor_audit + proctor_transcript); if you confirm a violation, handle it per the prompt. Keep it short.',
    [switch]$Once
)

$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot '_redact.ps1')
. (Join-Path $PSScriptRoot '_dsh.ps1')
$node = (Resolve-DshRuntime).NodeExecutable
$driver = Join-Path $proj 'tests\conv-iso-drive.mjs'
if (-not (Test-Path -LiteralPath $driver)) { throw "driver not found: $driver" }
$outDir = Join-Path $proj 'tmp\proctor-tick'
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$logFile = Join-Path $proj 'state\logs\proctor-tick.log'
$utf8 = New-Object System.Text.UTF8Encoding($false)

function Write-TickLog([string]$line) {
    $rec = '[' + (Get-Date -Format 'HH:mm:ss') + '] ' + $line
    [System.IO.File]::AppendAllText($logFile, $rec + "`n", $utf8)
    Write-Host $rec
}

function Invoke-Tick([int]$seq) {
    $label = 'tick-' + $seq
    $stdout = Join-Path $env:TEMP ('tick-out-' + $seq + '.txt')
    $stderr = Join-Path $env:TEMP ('tick-err-' + $seq + '.txt')
    Remove-Item $stdout, $stderr -ErrorAction SilentlyContinue
    $env:ELECTRON_RUN_AS_NODE = '1'
    $argList = @(
        '"' + $driver + '"', 'send',
        '--debug-port', [string]$DebugPort,
        '--match', $Match,
        '--text', ('"' + ($Message -replace '"', '\"') + '"'),
        '--out', ('"' + $outDir + '"'),
        '--label', $label,
        '--wait-ms', [string]$WaitMs
    ) -join ' '
    $p = Start-Process -FilePath $node -ArgumentList $argList -PassThru -Wait -NoNewWindow `
        -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    $err = ''
    if (Test-Path -LiteralPath $stderr) { $err = (Get-Content -LiteralPath $stderr -Raw) }
    $line = 'tick#' + $seq + ' exit=' + $p.ExitCode + $(if ($err) { ' err=' + $err.Trim().Substring(0, [Math]::Min(200, $err.Trim().Length)) } else { '' })
    Write-TickLog $line
    return ($p.ExitCode -eq 0)
}

Write-TickLog ('start port=' + $DebugPort + ' match=' + $Match + ' interval=' + $IntervalSec + 's')
$deadline = (Get-Date).AddMinutes($MaxMinutes)
$seq = 0
$failures = 0
while ((Get-Date) -lt $deadline) {
    $seq++
    $okTick = Invoke-Tick $seq
    if ($okTick) { $failures = 0 } else { $failures++ }
    if ($failures -ge 3) {
        Write-TickLog 'STOP: 3 consecutive failures (is the proctor page still open with its debug port?)'
        exit 2
    }
    if ($Once) { exit 0 }
    Start-Sleep -Seconds $IntervalSec
}
Write-TickLog 'end (max minutes reached)'
exit 0
