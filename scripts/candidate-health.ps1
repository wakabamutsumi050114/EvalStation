# candidate-health.ps1 - read-only stall/dead detection for one candidate session.
#
# Context: in the 3+2 rehearsal one candidate (w1a) had a frozen page: the DSH
# process and its HTTP port were fine, but the session log held only the file
# header (0 messages, ~447 bytes) and the sandbox had 0 candidate actions. A
# frozen page produces no error anywhere, so a human/operator needs a cheap
# verdict. This script reports one, from evidence only (no writes, no kills).
#
#   powershell -File scripts\candidate-health.ps1 -SessionId exam-b1
#   powershell -File scripts\candidate-health.ps1 -SessionId exam-b1 -Json
#
# Exit codes: 0 HEALTHY, 1 STALLED, 2 DEAD, 3 UNKNOWN (not enough evidence).
param(
    [Parameter(Mandatory = $true)][string]$SessionId,
    [int]$Port = 0,
    [int]$BrowserPid = 0,
    [int]$StallSec = 600,
    [string]$DshHome = '',
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent $PSScriptRoot
$batchFile = Join-Path $proj 'state\batch\current.json'
$sessionFile = Join-Path $proj ('state\sessions\' + $SessionId + '.json')
$bid = @{ id = $SessionId; port = 0; browser_pid = 0 }

if (Test-Path -LiteralPath $batchFile) {
    try {
        $batch = Get-Content -LiteralPath $batchFile -Raw | ConvertFrom-Json
        foreach ($s in @($batch.sessions)) {
            if ($s.id -eq $SessionId) {
                if (-not $Port) { $Port = [int]$s.port }
                if (-not $BrowserPid) { $BrowserPid = [int]$s.browser_pid }
                break
            }
        }
    } catch { }
}

if (-not $DshHome) {
    $candidateHome = Join-Path $proj ('state\candidates\' + $SessionId + '\dsh-home')
    if (Test-Path -LiteralPath $candidateHome) { $DshHome = $candidateHome }
}

function Test-PortOpen([int]$p) {
    if ($p -le 0) { return $null }
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect('127.0.0.1', $p, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne(1500)) { return $false }
        $client.EndConnect($iar)
        return $true
    } catch { return $false }
    finally { $client.Close() }
}

function Get-ProcessAlive([int]$procId) {
    if ($procId -le 0) { return $null }
    return [bool](Get-Process -Id $procId -ErrorAction SilentlyContinue)
}

$now = Get-Date
$sessionExists = Test-Path -LiteralPath $sessionFile
$sessionStatus = ''
$sandboxId = ''
if ($sessionExists) {
    try {
        $rec = Get-Content -LiteralPath $sessionFile -Raw | ConvertFrom-Json
        $sessionStatus = [string]$rec.status
        $sandboxId = [string]$rec.sandbox_id
    } catch { }
}

$dshPid = 0
$pidFile = Join-Path $proj ('state\logs\candidate-' + $SessionId + '.pid')
if (Test-Path -LiteralPath $pidFile) {
    $rawPid = (Get-Content -LiteralPath $pidFile -Raw).Trim()
    [void][int]::TryParse($rawPid, [ref]$dshPid)
}
$dshAlive = Get-ProcessAlive $dshPid
$browserAlive = Get-ProcessAlive $BrowserPid
$portOpen = Test-PortOpen $Port

# Newest DSH transcript frame set for this candidate session.
$transcriptPath = ''
$transcriptBytes = 0
$transcriptAgeSec = $null
$messageHint = 0
if ($DshHome) {
    $sessionsRoot = Join-Path $DshHome 'sessions'
    if (Test-Path -LiteralPath $sessionsRoot) {
        $best = $null
        foreach ($f in Get-ChildItem -LiteralPath $sessionsRoot -Recurse -File -Filter '*.jsonl.zstd' -ErrorAction SilentlyContinue) {
            if (-not $best -or $f.LastWriteTime -gt $best.LastWriteTime) { $best = $f }
        }
        if ($best) {
            $transcriptPath = $best.FullName
            $transcriptBytes = [int64]$best.Length
            $transcriptAgeSec = [math]::Round(($now - $best.LastWriteTime).TotalSeconds)
        }
    }
}

# Most recent audited action for this session (sandbox side).
$auditAgeSec = $null
$auditLast = ''
$auditFile = Join-Path $proj 'state\audit.jsonl'
if (Test-Path -LiteralPath $auditFile) {
    $needle = '"session": "' + $SessionId + '"'
    $tail = Get-Content -LiteralPath $auditFile -Tail 400 -ErrorAction SilentlyContinue
    foreach ($line in $tail) {
        if ($line -notlike ('*' + $needle + '*')) { continue }
        try {
            $ev = $line | ConvertFrom-Json
            $ts = [datetimeoffset]::Parse([string]$ev.ts)
            $age = [math]::Round(($now - $ts.LocalDateTime).TotalSeconds)
            if ($null -eq $auditAgeSec -or $age -lt $auditAgeSec) { $auditAgeSec = $age; $auditLast = [string]$ev.action }
        } catch { }
    }
}

$idleCandidates = @()
foreach ($v in @($transcriptAgeSec, $auditAgeSec)) { if ($null -ne $v) { $idleCandidates += [int]$v } }
$idleSec = $null
if ($idleCandidates.Count -gt 0) { $idleSec = ($idleCandidates | Measure-Object -Minimum).Minimum }

$verdict = 'UNKNOWN'
$reason = ''
if (-not $sessionExists) {
    $verdict = 'UNKNOWN'
    $reason = 'no session record on this host'
}
elseif ($sessionStatus -ne 'active') {
    $verdict = 'UNKNOWN'
    $reason = 'session status is ' + $sessionStatus + ' (health is only defined while active)'
}
elseif ($portOpen -eq $false -and $Port -gt 0) {
    $verdict = 'DEAD'
    $reason = 'port ' + $Port + ' is not listening'
}
elseif ($dshAlive -eq $false) {
    $verdict = 'DEAD'
    $reason = 'candidate DSH process ' + $dshPid + ' is gone'
}
elseif ($null -ne $idleSec -and $idleSec -ge $StallSec) {
    $verdict = 'STALLED'
    if ($transcriptBytes -lt 1024) {
        $reason = 'no candidate activity for ' + $idleSec + 's and the transcript is only ' + $transcriptBytes + ' bytes (header only - the w1a failure mode)'
    }
    else {
        $reason = 'no candidate activity for ' + $idleSec + 's (threshold ' + $StallSec + 's)'
    }
}
elseif ($portOpen -eq $true) {
    $verdict = 'HEALTHY'
    $reason = 'port listening, process alive, recent activity (' + $idleSec + 's ago)'
}
else {
    $verdict = 'UNKNOWN'
    $reason = 'not enough evidence (no port, no process pid, no transcript)'
}

$detail = [ordered]@{
    session_id = $SessionId
    verdict = $verdict
    reason = $reason
    session_status = $sessionStatus
    sandbox_id = $sandboxId
    port = $Port
    port_listening = $portOpen
    dsh_pid = $dshPid
    dsh_alive = $dshAlive
    browser_pid = $BrowserPid
    browser_alive = $browserAlive
    dsh_home = $DshHome
    transcript_path = $transcriptPath
    transcript_bytes = $transcriptBytes
    idle_seconds = $idleSec
    last_audit_action = $auditLast
    stall_threshold_sec = $StallSec
}
if ($Json) {
    $detail | ConvertTo-Json -Depth 4
}
else {
    $idleText = if ($null -eq $idleSec) { '?' } else { [string]$idleSec + 's' }
    $portText = if ($null -eq $portOpen) { 'n/a' } else { [string]$portOpen }
    Write-Host ('CANDIDATE ' + $SessionId + ' VERDICT=' + $verdict + ' idle=' + $idleText + ' transcript=' + $transcriptBytes + 'B port=' + $portText + ' dsh_alive=' + $dshAlive)
    Write-Host ('  ' + $reason)
}
switch ($verdict) {
    'HEALTHY' { exit 0 }
    'STALLED' { exit 1 }
    'DEAD' { exit 2 }
    default { exit 3 }
}
