# status-report.ps1 - one-command snapshot of the exam environment (READ-ONLY).
#
# Hand this to a fresh session/agent as the FIRST command: it answers "where are
# we right now" without touching anything.
#
#   powershell -ExecutionPolicy Bypass -File scripts\status-report.ps1
param()
$ErrorActionPreference = 'Continue'
$proj = Split-Path -Parent $PSScriptRoot

function Line([string]$k, $v) { Write-Host ("{0,-26} {1}" -f $k, $v) }

# Listener discovery has TWO sources on purpose. Get-NetTCPConnection uses CIM and
# fails with "Access denied" in a restricted/agent shell; the old version turned
# that failure into a false "CLOSED" / "none" (measured 2026-12-11). Fall back to
# netstat, and if neither works return $null so the caller prints UNKNOWN.
function Get-ListeningPorts {
    try {
        # The leading comma stops PowerShell from unrolling an empty array into
        # "no output" (which the caller would read as $null == "could not query").
        return ,@(Get-NetTCPConnection -State Listen -ErrorAction Stop | Select-Object -ExpandProperty LocalPort)
    } catch {
        try {
            $text = netstat -ano
            if ($LASTEXITCODE -ne 0) { return $null }
            $ports = foreach ($line in $text) {
                if ($line -match 'LISTENING') {
                    $m = [regex]::Match($line, ':(\d+)\s+\S+\s+LISTENING')
                    if ($m.Success) { [int]$m.Groups[1].Value }
                }
            }
            return ,@($ports | Sort-Object -Unique)
        } catch { return $null }
    }
}

function ListenText($ports, [int]$port) {
    if ($null -eq $ports) { return 'UNKNOWN' }
    if (@($ports) -contains $port) { return 'LISTENING' }
    return 'CLOSED'
}

function Invoke-CimCount([string]$filter, [scriptblock]$predicate) {
    try {
        $items = @(Get-CimInstance Win32_Process -Filter $filter -ErrorAction Stop)
        return @($items | Where-Object $predicate).Count
    } catch { return $null }
}

function Http([string]$url) {
    try { $r = Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 5; return [int]$r.StatusCode } catch { return 0 }
}

Write-Host "== exam environment status $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') =="
Line 'project' $proj

Write-Host ""
Write-Host '-- services --'
$listen = Get-ListeningPorts
Line 'OpenSandbox server 18123' (ListenText $listen 18123)
Line '  health' (Http 'http://127.0.0.1:18123/health')
Line 'operator console 18124' (ListenText $listen 18124)
Line '  api/health' (Http 'http://127.0.0.1:18124/api/health')

Write-Host ""
Write-Host '-- policy --'
$polFile = Join-Path $proj 'config\exam-policy.json'
if (Test-Path $polFile) {
    $pol = Get-Content $polFile -Raw | ConvertFrom-Json
    Line 'log_full_argv' $pol.log_full_argv
    Line 'require_disk_quota' $pol.require_disk_quota
    Line 'network default' $pol.network.default_action
    Line 'exec timeout / calls' ($pol.sandbox.exec_timeout_seconds.ToString() + 's / ' + $pol.sandbox.max_exec_calls)
} else { Line 'policy' 'MISSING' }

Write-Host ""
Write-Host '-- state dirs --'
$answers = @(Get-ChildItem (Join-Path $proj 'answers') -Directory -ErrorAction SilentlyContinue)
$cands = @(Get-ChildItem (Join-Path $proj 'state\candidates') -Directory -ErrorAction SilentlyContinue)
Line 'answers/ dirs' $answers.Count
Line 'state/candidates dirs' $cands.Count
Line 'session records' (@(Get-ChildItem (Join-Path $proj 'state\sessions') -Filter '*.json' -ErrorAction SilentlyContinue).Count)

Write-Host ""
Write-Host '-- batch --'
$batchFile = Join-Path $proj 'state\batch\current.json'
if (Test-Path $batchFile) {
    $batch = Get-Content $batchFile -Raw | ConvertFrom-Json
    Line 'batch started' $batch.started_at
    foreach ($s in @($batch.sessions)) {
        $alive = $false
        if ($s.candidate_pid) { $alive = [bool](Get-Process -Id $s.candidate_pid -ErrorAction SilentlyContinue) }
        Line ('  ' + $s.id) ('sandbox=' + $s.sandbox + ' port=' + $s.port + ' alive=' + $alive)
    }
    Line 'proctor pid' $batch.proctor_pid
} else { Line 'batch' 'none prepared' }

Write-Host ""
Write-Host '-- ports 56299-56310 --'
$used = @()
if ($null -ne $listen) { $used = @($listen | Where-Object { $_ -ge 56299 -and $_ -le 56310 }) }
Line 'in use' ($(if ($null -eq $listen) { 'UNKNOWN (cannot query listeners)' } elseif ($used.Count) { ($used -join ',') } else { 'none' }))

Write-Host ""
Write-Host '-- leftovers --'
$edges = Invoke-CimCount "Name='msedge.exe'" { $_.CommandLine -like '*exam-browser-*' }
Line 'exam browser windows' ($(if ($null -eq $edges) { 'UNKNOWN (CIM unavailable)' } else { $edges }))
$procs = Invoke-CimCount "Name='powershell.exe'" { $_.CommandLine -match 'proctor-monitor\.ps1|proctor-tick\.ps1|start-exam-session-bg\.ps1|start-proctor-session\.ps1' }
Line 'exam-related powershell' ($(if ($null -eq $procs) { 'UNKNOWN (CIM unavailable)' } else { $procs }))

Write-Host ""
Write-Host '-- DSH profiles --'
$profiles = @(Get-ChildItem (Join-Path $env:USERPROFILE '.dsh\profiles') -Directory -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name)
Line 'profiles' ($profiles -join ', ')

Write-Host ""
Write-Host '-- recent reports --'
Get-ChildItem (Join-Path $proj 'reports') -Filter '*.md' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 6 | ForEach-Object { Write-Host ('  ' + $_.LastWriteTime.ToString('MM-dd HH:mm') + '  ' + $_.Name) }

Write-Host ""
Write-Host '-- next step hint --'
Write-Host '  fresh exam      : powershell -File scripts\exam-batch.ps1 -Action prepare -Sessions <fresh-ids> -Package packages\proctor-run-2026 -AutoCut'
Write-Host '  after exam      : powershell -File scripts\exam-batch.ps1 -Action teardown'
Write-Host '  preflight only  : powershell -File scripts\preflight-exam.ps1'
Write-Host '  isolation check : powershell -File scripts\verify-conversation-isolation.ps1'
Write-Host '  read handover   : docs\12-*.md (handover document)'

# A status tool must not exit 0 while a check is unmeasured: callers gate on the
# exit code. UNKNOWN => 1 (the output already says which line is UNKNOWN).
$unknown = 0
if ($null -eq $listen) { $unknown++ }
if ($null -eq $edges) { $unknown++ }
if ($null -eq $procs) { $unknown++ }
if ($unknown -gt 0) {
    Write-Host ''
    Write-Host ("WARNING: " + $unknown + " check(s) could not be measured (UNKNOWN); exit 1.") -ForegroundColor Yellow
    exit 1
}
exit 0
