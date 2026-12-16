# exam-batch.ps1 - prepare/teardown one batch of candidate exams (designed for 3+2).
#
# One command prepares a whole batch: sandboxes, task packages, command-level audit,
# per-candidate isolated DSH_HOME + browser, one AI proctor bound to the batch, the
# proctor tick, and one fallback monitor per candidate. Teardown does the four-step
# collection per candidate and restores the environment.
#
#   3+2 usage:
#     powershell -File scripts\exam-batch.ps1 -Action prepare  -Sessions exam-b1,exam-b2,exam-b3 -Package packages\proctor-run-2026
#     # ... exam ...
#     powershell -File scripts\exam-batch.ps1 -Action teardown
#     powershell -File scripts\exam-batch.ps1 -Action prepare  -Sessions exam-b4,exam-b5 -Package packages\proctor-run-2026
#     # ... exam ...
#     powershell -File scripts\exam-batch.ps1 -Action teardown
#
#   powershell -File scripts\exam-batch.ps1 -Action status
#
# Options: -BasePort 56299 (candidates take BasePort, +1, +2...), -ProctorPort 56310,
#          -ProctorDebugPort 9225, -AutoCut (fallback monitor cuts on confirmed rules),
#          -NoProctor (candidates only), -SkipPrompt (do not auto-send the proctor prompt),
#          -KeepConsole (console-driven flow: do not stop/restart 18124).
param(
    [Parameter(Mandatory = $true)][ValidateSet('prepare', 'teardown', 'status')][string]$Action,
    [string[]]$Sessions = @(),
    [string]$Package = 'packages\proctor-run-2026',
    [int]$BasePort = 56299,
    [int]$ProctorPort = 56310,
    [int]$ProctorDebugPort = 9225,
    [switch]$AutoCut,
    [switch]$NoProctor,
    [switch]$SkipPrompt,
    # Simulated candidates: keep sandboxes + DSH sessions but open NO browser
    # windows (no model is driven; answers are written through examctl). Saves
    # ~300-500 MB per candidate on a memory-tight host.
    [switch]$NoBrowser,
    # Reliability guard: a frozen candidate page (w1a in the 3+2 rehearsal) was
    # traced to memory pressure. Abort before creating anything when free memory
    # is below this floor; -AllowLowMemory is the explicit override.
    [double]$MinFreeMemGb = 1.0,
    [switch]$AllowLowMemory,
    # Called by the operator console: it is the thing that owns the console
    # process, so the console must NOT be stopped mid-prepare (the UI stops it
    # itself at "start exam") and teardown must not try to restart it.
    [switch]$KeepConsole,
    [switch]$Json,
    # RC3: every candidate receives only this one provider ref. Use a separate
    # batch/invocation when candidates need different providers.
    [string]$CandidateCredentialRef = 'QUEN_API_KEY',
    [string]$ProctorCredentialRef = 'PROCTOR_API_KEY',
    [string]$CandidateModel = ''
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$stateDir = Join-Path $root 'state\batch'
$logDir = Join-Path $root 'state\logs'
New-Item -ItemType Directory -Force -Path $stateDir, $logDir | Out-Null
$utf8 = New-Object System.Text.UTF8Encoding($false)
. (Join-Path $PSScriptRoot '_redact.ps1')
. (Join-Path $PSScriptRoot '_dsh.ps1')

# powershell -File "-Sessions a,b" arrives as one string; split it.
if ($Sessions.Count -eq 1 -and $Sessions[0] -like '*,*') { $Sessions = @($Sessions[0].Split(',') | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }

function Step([string]$label) { if (-not $Json) { Write-Host ("`n== " + $label + " ==") -ForegroundColor Cyan } }
function Ok([string]$msg) { if (-not $Json) { Write-Host ("   OK  " + $msg) -ForegroundColor Green } }
function Warn([string]$msg) { if (-not $Json) { Write-Host ("   !!  " + $msg) -ForegroundColor Yellow } }
function Emit-Json($obj) { $obj | ConvertTo-Json -Depth 12 -Compress }
function Write-JobStatus([string]$status, [string]$errorMessage = '') {
    $jobPath = Join-Path $stateDir 'job.json'
    $sessions = @()
    if (Test-Path -LiteralPath (Join-Path $stateDir 'current.json')) {
        try { $batch = Load-BatchState; if ($batch) { $sessions = @($batch.sessions) } } catch { }
    }
    $job = [ordered]@{
        schema = 1
        action = $Action
        status = $status
        updated_at = (Get-Date).ToString('o')
        error = $errorMessage
        sessions = $sessions
        proctor_pid = if ($batch) { $batch.proctor_pid } else { 0 }
        proctor_url = if ($batch) { $batch.proctor_url } else { '' }
        evidence_dir = if ($batch) { $batch.evidence_dir } else { '' }
    }
    [System.IO.File]::WriteAllText($jobPath, ($job | ConvertTo-Json -Depth 12), $utf8)
}

# Native commands (wsl.exe/powershell) write warnings to stderr. With
# $ErrorActionPreference='Stop' PS 5.1 turns that into a terminating
# NativeCommandError (MEASURED 2026-12-12: it aborted the batch at "stop console").
# These wrappers run natives under 'Continue' and return their output.
function Invoke-Ps([string[]]$psArgs) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { return (& powershell @psArgs 2>&1) }
    finally { $ErrorActionPreference = $prev }
}

function Invoke-NodeTool([string[]]$nodeArgs) {
    $nodeExe = (Resolve-DshRuntime).NodeExecutable
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $so = Join-Path $env:TEMP ('node-out-' + [guid]::NewGuid().ToString('N') + '.txt')
    $se = $so + '.err'
    try {
        $env:ELECTRON_RUN_AS_NODE = '1'
        $p = Start-Process -FilePath $nodeExe -ArgumentList $nodeArgs -PassThru -Wait -NoNewWindow -RedirectStandardOutput $so -RedirectStandardError $se
        $out = if (Test-Path -LiteralPath $so) { [System.IO.File]::ReadAllText($so, [System.Text.Encoding]::UTF8) } else { '' }
        $err = if (Test-Path -LiteralPath $se) { [System.IO.File]::ReadAllText($se, [System.Text.Encoding]::UTF8) } else { '' }
        return ($out + "`n" + $err)
    }
    finally {
        Remove-Item -LiteralPath $so, $se -ErrorAction SilentlyContinue
        $ErrorActionPreference = $prev
    }
}

function Read-SharedText([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return '' }
    $fs = $null
    try {
        $fs = [System.IO.File]::Open($path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
        $sr = New-Object System.IO.StreamReader($fs, [System.Text.Encoding]::UTF8)
        $t = $sr.ReadToEnd(); $sr.Dispose(); return $t
    }
    catch { return '' }
    finally { if ($fs) { $fs.Dispose() } }
}

function Wait-Pattern([string]$path, [string]$pattern, [int]$timeoutSec = 120) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        $text = Read-SharedText $path
        $m = [regex]::Match($text, $pattern)
        if ($m.Success) { return $m.Groups[1].Value }
        Start-Sleep -Milliseconds 500
    }
    return $null
}

function Wait-Tcp([int]$port, [int]$timeoutSec = 30) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) { return $true }
        Start-Sleep -Milliseconds 400
    }
    return $false
}

function Invoke-Examctl([string[]]$argv) {
    $base = @('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', (Join-Path $PSScriptRoot 'run-examctl.ps1'))
    $out = Invoke-Ps ($base + $argv)
    $text = ($out | ForEach-Object { "$_" }) -join "`n"
    $start = $text.IndexOf('{'); $end = $text.LastIndexOf('}')
    if ($start -ge 0 -and $end -gt $start) {
        try { return ($text.Substring($start, $end - $start + 1) | ConvertFrom-Json) } catch { }
    }
    return $null
}

function Load-BatchState {
    $f = Join-Path $stateDir 'current.json'
    if (-not (Test-Path -LiteralPath $f)) { return $null }
    return (Get-Content -LiteralPath $f -Raw | ConvertFrom-Json)
}

function Save-BatchState($obj) {
    [System.IO.File]::WriteAllText((Join-Path $stateDir 'current.json'), ($obj | ConvertTo-Json -Depth 10), $utf8)
    $status = if ($Action -eq 'prepare') { 'preparing' } elseif ($Action -eq 'teardown') { 'stopping' } else { 'status' }
    Write-JobStatus $status
}

function Stop-PidSafe([int]$procId, [string]$what) {
    if (-not $procId) { return }
    $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
    if (-not $p) { return }
    Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 300
    if (Get-Process -Id $procId -ErrorAction SilentlyContinue) { Warn ("could not stop " + $what + " pid=" + $procId) }
    else { Ok ("stopped " + $what + " pid=" + $procId) }
}

# =============================================================================
trap {
    $message = $_.Exception.Message
    try { Write-JobStatus 'failed' $message } catch { }
    if ($Json) { Emit-Json @{ ok = $false; status = 'failed'; error = $message; sessions = @() } }
    else { Write-Host ('BATCH FAILED: ' + $message) -ForegroundColor Red }
    exit 1
}

if ($Action -eq 'status') {
    $batch = Load-BatchState
    if (-not $batch) {
        if ($Json) { Emit-Json @{ ok = $true; status = 'idle'; sessions = @() } }
        else { Write-Host 'no batch state (nothing prepared)' }
        exit 0
    }
    $rows = @()
    foreach ($s in @($batch.sessions)) {
        $st = Invoke-Examctl @('status', '--session', $s.id)
        $alive = $false
        if ($s.candidate_pid) { $alive = [bool](Get-Process -Id $s.candidate_pid -ErrorAction SilentlyContinue) }
        $sub = Join-Path $root ('answers\' + $s.id + '\submission.json')
        $sealed = if (Test-Path -LiteralPath $sub) { 'sealed' } else { 'draft/none' }
        $health = 'unknown'
        $h = Invoke-Ps @('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', (Join-Path $PSScriptRoot 'candidate-health.ps1'), '-SessionId', $s.id, '-Json')
        $htext = ($h | ForEach-Object { "$_" }) -join "`n"
        if ($htext -match '"verdict":\s*"([A-Z]+)"') { $health = $Matches[1] }
        $rows += [ordered]@{ id = $s.id; sandbox = $s.sandbox; state = $(if ($st) { $st.status } else { '?' }); answer = $sealed; health = $health; candidate_pid = $s.candidate_pid; alive = $alive; port = $s.port }
        if (-not $Json) { Write-Host ("  " + $s.id + "  sandbox=" + $s.sandbox + "  state=" + $(if ($st) { $st.status } else { '?' }) + "  answer=" + $sealed + "  health=" + $health + "  candidate_pid=" + $s.candidate_pid + " alive=" + $alive + "  port=" + $s.port) }
    }
    if ($Json) {
        Emit-Json @{ ok = $true; status = 'prepared'; started_at = $batch.started_at; sessions = $rows; proctor_pid = $batch.proctor_pid; proctor_url = $batch.proctor_url }
    }
    elseif ($batch.proctor_pid) { Write-Host ("  proctor pid=" + $batch.proctor_pid + " alive=" + [bool](Get-Process -Id $batch.proctor_pid -ErrorAction SilentlyContinue)) }
    exit 0
}

# =============================================================================
if ($Action -eq 'teardown') {
    $batch = Load-BatchState
    if (-not $batch) {
        if ($Json) { Emit-Json @{ ok = $true; status = 'idle'; sessions = @(); evidence_dir = '' } }
        else { Write-Host 'no batch state to tear down' }
        exit 0
    }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $evidence = Join-Path $root ('reports\evidence\batch-' + $stamp)
    New-Item -ItemType Directory -Force -Path $evidence | Out-Null
    $batch | Add-Member -NotePropertyName evidence_dir -NotePropertyValue $evidence -Force
    Save-BatchState $batch
    $failures = @()
    $sessionResults = @()
    Step 'collect answers (export -> seal -> verify -> destroy -> residue)'
    foreach ($s in @($batch.sessions)) {
        $sid = $s.id
        Step ("-- " + $sid)
        $sessionFailed = $false
        $de = $null
        $rv = $null
        $manifest = Join-Path $root ('answers\' + $sid + '\manifest.json')
        $submission = Join-Path $root ('answers\' + $sid + '\submission.json')
        if (Test-Path -LiteralPath $submission) {
            Ok 'already sealed by the candidate (exam_submit)'
        }
        else {
            if (-not (Test-Path -LiteralPath $manifest)) {
                $ex = Invoke-Examctl @('export', '--session', $sid, '--allow-partial')
                if ($ex -and $ex.ok) { Ok ("exported " + $ex.file_count + " file(s)") }
                else { $msg = 'export failed; attempting operator seal of any existing draft'; Warn $msg; $failures += [ordered]@{ session = $sid; step = 'export'; message = $msg } }
            }
            else { Ok 'draft export present (candidate did not seal)' }
            $se = Invoke-Examctl @('submit', '--session', $sid, '--reason', 'batch teardown: candidate did not submit; operator sealed the existing draft', '--allow-empty')
            if ($se -and $se.ok) { Ok ("sealed " + $se.submission_id + " sha256=" + $se.submission_sha256 + " (" + $se.file_count + " files)") }
            else { $msg = 'seal failed; no authoritative submission'; Warn $msg; $failures += [ordered]@{ session = $sid; step = 'submit'; message = $msg }; $sessionFailed = $true }
        }
        $va = Invoke-Examctl @('verify-answers', '--session', $sid)
        if ($va -and $va.ok -and $va.sealed) { Ok ("verify-answers: sealed=True checked=" + $va.checked + " mismatches=" + $va.mismatches.Count) }
        else { $msg = 'verify-answers failed or artifact is not sealed; preserving sandbox and answers'; Warn $msg; $failures += [ordered]@{ session = $sid; step = 'verify'; message = $msg }; $sessionFailed = $true }
        if (-not $sessionFailed) {
            $de = Invoke-Examctl @('destroy', '--session', $sid)
            if ($de -and $de.ok) { Ok ("destroy confirmed_gone=" + $de.confirmed_gone) }
            else { $msg = 'destroy failed'; Warn $msg; $failures += [ordered]@{ session = $sid; step = 'destroy'; message = $msg }; $sessionFailed = $true }
        }
        if (-not $sessionFailed) {
            $rv = Invoke-Examctl @('verify-residue', '--session', $sid)
            if ($rv -and $rv.ok) { Ok 'residue ok (4/4)' }
            else { $msg = 'residue check failed'; Warn $msg; $failures += [ordered]@{ session = $sid; step = 'residue'; message = $msg }; $sessionFailed = $true }
        }
        $python = (Get-Command python.exe -ErrorAction Stop).Source
        $archiveOut = & $python (Join-Path $PSScriptRoot 'archive_evidence.py') --project $root --session $sid --dest $evidence 2>&1
        if ($LASTEXITCODE -ne 0) {
            $msg = 'whitelisted evidence archive failed; preserving working answers'; $failures += [ordered]@{ session = $sid; step = 'archive'; message = $msg }; $sessionFailed = $true
            Warn ($msg + ': ' + ((($archiveOut | ForEach-Object { "$_" }) -join "`n")))
        }
        else { Ok ('whitelisted evidence archived for ' + $sid) }
        $sessionResults += [ordered]@{ id = $sid; ok = -not $sessionFailed; sealed = [bool]$va.sealed; destroyed = $(if ($de) { [bool]$de.confirmed_gone } else { $false }); residue_ok = $(if ($rv) { [bool]$rv.ok } else { $false }); archived = ($LASTEXITCODE -eq 0) }
    }

    Step 'stop candidate processes / browsers / proctor / tick / monitors'
    foreach ($s in @($batch.sessions)) {
        $pidFile = Join-Path $logDir ('candidate-' + $s.id + '.pid')
        if (Test-Path -LiteralPath $pidFile) {
            $dshPid = 0
            $okParse = [int]::TryParse(([System.IO.File]::ReadAllText($pidFile)).Trim(), [ref]$dshPid)
            if ($okParse) { Stop-PidSafe $dshPid ('candidate DSH ' + $s.id) }
        }
        Stop-PidSafe ([int]$s.candidate_pid) ('candidate wrapper ' + $s.id)
        Stop-PidSafe ([int]$s.browser_pid) ('browser ' + $s.id)
        if ($s.browser_profile) {
            $profile = [System.IO.Path]::GetFullPath([string]$s.browser_profile)
            $ownedRoot = [System.IO.Path]::GetFullPath((Join-Path $env:TEMP 'exam-browser-')) 
            if ($profile.StartsWith($ownedRoot, [System.StringComparison]::OrdinalIgnoreCase) -and (Test-Path -LiteralPath $profile)) {
                Remove-Item -LiteralPath $profile -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }
    $proctorPidFile = Join-Path $logDir 'proctor-batch.pid'
    if (Test-Path -LiteralPath $proctorPidFile) {
        $pdsh = 0
        $okParse2 = [int]::TryParse(([System.IO.File]::ReadAllText($proctorPidFile)).Trim(), [ref]$pdsh)
        if ($okParse2) { Stop-PidSafe $pdsh 'proctor DSH' }
    }
    Stop-PidSafe ([int]$batch.proctor_pid) 'proctor'
    Stop-PidSafe ([int]$batch.proctor_browser_pid) 'proctor browser'
    if ($batch.proctor_browser_profile) {
        $profile = [System.IO.Path]::GetFullPath([string]$batch.proctor_browser_profile)
        $ownedRoot = [System.IO.Path]::GetFullPath((Join-Path $env:TEMP 'exam-browser-'))
        if ($profile.StartsWith($ownedRoot, [System.StringComparison]::OrdinalIgnoreCase) -and (Test-Path -LiteralPath $profile)) { Remove-Item -LiteralPath $profile -Recurse -Force -ErrorAction SilentlyContinue }
    }
    Stop-PidSafe ([int]$batch.tick_pid) 'proctor tick'
    foreach ($mp in @($batch.monitor_pids)) { Stop-PidSafe ([int]$mp) 'monitor' }

    Step 'restore settings and clean up verified sessions only'
    Invoke-Ps @('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', (Join-Path $PSScriptRoot 'exam-audit-mode.ps1'), '-Off') | Out-Null
    Ok 'audit mode restored'
    $failedSessions = @($failures | ForEach-Object { $_.session } | Sort-Object -Unique)
    foreach ($s in @($batch.sessions)) {
        if ($failedSessions -contains $s.id) { Warn ('preserving candidate home and answers for failed session ' + $s.id); continue }
        $cand = Join-Path $root ('state\candidates\' + $s.id)
        if (Test-Path -LiteralPath $cand) {
            $r = [System.IO.Path]::GetFullPath($cand)
            $owned = [System.IO.Path]::GetFullPath((Join-Path $root 'state\candidates')) + [System.IO.Path]::DirectorySeparatorChar
            if ($r.StartsWith($owned, [System.StringComparison]::OrdinalIgnoreCase)) { Remove-Item -LiteralPath $r -Recurse -Force }
        }
        $ans = Join-Path $root ('answers\' + $s.id)
        if (Test-Path -LiteralPath $ans) {
            $r2 = [System.IO.Path]::GetFullPath($ans)
            $ownedAnswers = [System.IO.Path]::GetFullPath((Join-Path $root 'answers')) + [System.IO.Path]::DirectorySeparatorChar
            if ($r2.StartsWith($ownedAnswers, [System.StringComparison]::OrdinalIgnoreCase)) { Remove-Item -LiteralPath $r2 -Recurse -Force }
        }
    }
    if ($failures.Count -eq 0) {
        Ok 'candidate homes and working answer dirs cleaned (evidence archived)'
        $proctorHome = Join-Path $root 'state\proctor\dsh-home'
        if (Test-Path -LiteralPath $proctorHome) {
            $resolvedProctor = [System.IO.Path]::GetFullPath($proctorHome)
            $ownedProctorRoot = [System.IO.Path]::GetFullPath((Join-Path $root 'state\proctor'))
            if ($resolvedProctor.StartsWith($ownedProctorRoot, [System.StringComparison]::OrdinalIgnoreCase)) { Remove-Item -LiteralPath $resolvedProctor -Recurse -Force }
        }
        Remove-Item -LiteralPath (Join-Path $root 'state\proctor-sessions.json') -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath (Join-Path $stateDir 'current.json') -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath (Join-Path $stateDir 'handoff.json') -ErrorAction SilentlyContinue
    }
    if (-not $KeepConsole) {
        Step 'restart operator console'
        Invoke-Ps @('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', (Join-Path $PSScriptRoot 'run-console.ps1')) | Out-Null
        Start-Sleep -Seconds 2
        try { $h = Invoke-WebRequest 'http://127.0.0.1:18124/api/health' -UseBasicParsing -TimeoutSec 8; Ok ('console health=' + $h.StatusCode) } catch { Warn 'console health check failed' }
    }
    $status = if ($failures.Count -eq 0) { 'stopped' } else { 'failed' }
    Write-JobStatus $status ($(if ($failures.Count -gt 0) { 'one or more teardown steps failed; failed sessions were preserved' } else { '' }))
    $summary = [ordered]@{ ok = ($failures.Count -eq 0); status = $status; sessions = $sessionResults; failures = $failures; evidence_dir = $evidence }
    if ($Json) { Emit-Json $summary } else { Write-Host ("`nTEARDOWN " + $(if ($failures.Count -eq 0) { 'DONE' } else { 'FAILED' }) + ". evidence: " + $evidence) -ForegroundColor $(if ($failures.Count -eq 0) { 'Green' } else { 'Red' }) }
    exit $(if ($failures.Count -eq 0) { 0 } else { 1 })
}

# =============================================================================
if ($Action -eq 'prepare') {
    if ($Sessions.Count -eq 0) { throw 'prepare needs -Sessions (e.g. exam-b1,exam-b2,exam-b3)' }
    foreach ($sid in $Sessions) {
        if ($sid -notmatch '^[a-z0-9][a-z0-9-]{2,40}$') { throw "bad session id '$sid'" }
        $prior = Join-Path $root ('state\sessions\' + $sid + '.json')
        if (Test-Path -LiteralPath $prior) { throw ("session id '" + $sid + "' was already used (state\sessions exists). Session ids must be fresh per exam - pick a new one.") }
    }
    if (Test-Path -LiteralPath (Join-Path $stateDir 'current.json')) { throw 'a batch is already prepared; run -Action teardown first' }

    Step 'memory preflight'
    $freeGb = $null
    try {
        $os = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
        $freeGb = [math]::Round([double]$os.FreePhysicalMemory / 1MB, 2)
    } catch { }
    if ($null -eq $freeGb) { Warn 'free memory could not be measured (CIM unavailable); continuing without the guard' }
    elseif ($freeGb -lt $MinFreeMemGb) {
        $msg = 'free memory ' + $freeGb + ' GiB is below the ' + $MinFreeMemGb + ' GiB floor; a candidate page can freeze under memory pressure (w1a). Free memory first, or pass -AllowLowMemory.'
        if ($AllowLowMemory) { Warn ($msg + ' Continuing because -AllowLowMemory was given.') }
        else { throw $msg }
    }
    else { Ok ('free memory ' + $freeGb + ' GiB (floor ' + $MinFreeMemGb + ' GiB)') }

    $batch = [ordered]@{ started_at = (Get-Date).ToString('o'); package = $Package; auto_cut = [bool]$AutoCut; base_port = $BasePort; proctor_port = $ProctorPort; sessions = @(); proctor_pid = 0; proctor_browser_pid = 0; proctor_browser_profile = ''; tick_pid = 0; monitor_pids = @(); proctor_url = '' }
    Save-BatchState $batch
    $port = $BasePort
    $index = 0

    foreach ($sid in $Sessions) {
        $index++
        Step ("create sandbox + import package for " + $sid)
        $cr = Invoke-Examctl @('create', '--session', $sid)
        if (-not ($cr -and $cr.ok)) { throw "create failed for $sid" }
        Ok ("sandbox " + $cr.sandbox_id)
        $im = Invoke-Examctl @('import', '--session', $sid, '--package', $Package)
        if (-not ($im -and $im.ok)) { throw "import failed for $sid" }
        Ok ("package imported: " + $im.files + " files")
        $batch.sessions += [ordered]@{ id = $sid; sandbox = $cr.sandbox_id; port = $port; candidate_pid = 0; browser_pid = 0; url = '' }
        Save-BatchState $batch
        $port++
    }

    if (-not $KeepConsole) {
        Step 'stop operator console (no writable control plane during the exam)'
        Invoke-Ps @('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', (Join-Path $PSScriptRoot 'run-console.ps1'), '-Stop') | Out-Null
        Start-Sleep -Seconds 2
        Ok 'console stopped'
    }
    else {
        Step 'keep operator console (it locks its own write endpoints until "start exam")'
        Ok 'console kept'
    }

    Step 'enable command-level audit'
    Invoke-Ps @('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', (Join-Path $PSScriptRoot 'exam-audit-mode.ps1'), '-On') | Out-Null
    Ok 'log_full_argv=true (restored on teardown)'

    if (-not $NoProctor) {
        Step 'create proctor profile bound to this batch'
        $spec = @($batch.sessions | ForEach-Object { [ordered]@{ id = $_.id; httpPort = $_.port; debugPort = 0 } })
        [System.IO.File]::WriteAllText((Join-Path $root 'state\proctor-sessions.json'), ($spec | ConvertTo-Json -Depth 6), $utf8)
        $proctorHome = Join-Path $root 'state\proctor\dsh-home'
        Invoke-Ps (@('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', (Join-Path $PSScriptRoot 'install-proctor-profile.ps1'), '-SessionsFile', (Join-Path $root 'state\proctor-sessions.json'), '-DshHome', $proctorHome, '-Force')) | Out-Null
        $proctorPatch = Join-Path $proctorHome 'profiles\proctor\cordis.patch.yml'
        $patchText = if (Test-Path -LiteralPath $proctorPatch) { Get-Content -LiteralPath $proctorPatch -Raw } else { '' }
        if ($patchText -notmatch 'proctor-gateway') { throw 'proctor profile was created WITHOUT the gateway insert (install-proctor-profile.ps1 failed) - refusing to start a tool-less proctor' }
        Ok ('proctor profile bound to ' + ($batch.sessions.id -join ', '))

        Step 'start proctor DSH'
        if (Get-NetTCPConnection -State Listen -LocalPort $ProctorPort -ErrorAction SilentlyContinue) {
            throw ('port ' + $ProctorPort + ' is already in use - a previous proctor DSH is still running. Kill state\logs\proctor-batch.pid and retry.')
        }
        # NOTE: distinct from the DSH log that start-proctor-session.ps1 writes
        # (-LogTag proctor-batch => state\logs\proctor-batch.out.log). Using the
        # same path for the wrapper redirect made Set-Content fail with a sharing
        # violation (measured 2026-12-11).
        $pLog = Join-Path $logDir 'proctor-batch-wrapper.out.log'
        $pErr = Join-Path $logDir 'proctor-batch-wrapper.err.log'
        Remove-Item $pLog, $pErr -ErrorAction SilentlyContinue
        $p = Start-Process -FilePath 'powershell' -ArgumentList @('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', (Join-Path $PSScriptRoot 'start-proctor-session.ps1'), '-Port', [string]$ProctorPort, '-NoOpen', '-LogTag', 'proctor-batch', '-DshHome', $proctorHome, '-CredentialRef', $ProctorCredentialRef) -PassThru -WindowStyle Hidden -RedirectStandardOutput $pLog -RedirectStandardError $pErr
        $batch.proctor_pid = $p.Id
        $purl = Wait-Pattern $pLog 'PROCTOR_URL=(http[^\s]+)' 120
        if (-not $purl) { throw 'proctor URL not found; see state\logs\proctor-batch-wrapper.out.log' }
        $batch.proctor_url = ($purl -replace 'token=[^&]+', 'token=***')
        Redact-Logs @($pLog) | Out-Null
        Save-BatchState $batch
        Ok ('proctor pid=' + $p.Id + ' url=' + $batch.proctor_url)

        Step 'open proctor page (debug port for the tick) and start the tick'
        $bout = Join-Path $logDir 'proctor-browser.out.log'
        $berr = Join-Path $logDir 'proctor-browser.err.log'
        $pb = Start-Process -FilePath 'powershell' -ArgumentList @('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', (Join-Path $PSScriptRoot 'open-candidate-browser.ps1'), '-Url', $purl, '-DebugPort', [string]$ProctorDebugPort, '-Label', 'proctor') -PassThru -WindowStyle Hidden -RedirectStandardOutput $bout -RedirectStandardError $berr
        Start-Sleep -Milliseconds 1500
        $pbPid = Wait-Pattern $bout 'BROWSER_PID=(\d+)' 15
        $batch.proctor_browser_pid = if ($pbPid) { [int]$pbPid } else { $pb.Id }
        $proctorProfile = Wait-Pattern $bout 'USER_DATA_DIR=([^\r\n]+)' 5
        if ($proctorProfile) { $batch.proctor_browser_profile = $proctorProfile.Trim() }
        Ok ('proctor browser pid=' + $batch.proctor_browser_pid)
        Save-BatchState $batch
    }

    Step 'start one fallback monitor per candidate'
    foreach ($s in $batch.sessions) {
        $mArgs = @('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', (Join-Path $PSScriptRoot 'proctor-monitor.ps1'), '-SessionId', $s.id, '-MaxMinutes', '120')
        if ($AutoCut) { $mArgs += '-AutoCut' }
        $m = Start-Process -FilePath 'powershell' -ArgumentList $mArgs -PassThru -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logDir ('monitor-' + $s.id + '.out.log')) -RedirectStandardError (Join-Path $logDir ('monitor-' + $s.id + '.err.log'))
        $batch.monitor_pids += $m.Id
        Ok ('monitor ' + $s.id + ' pid=' + $m.Id + $(if ($AutoCut) { ' (AutoCut ON)' } else { ' (read-only)' }))
    }
    Save-BatchState $batch

    Step 'start candidate sessions + open their browsers'
    foreach ($s in $batch.sessions) {
        $cLog = Join-Path $logDir ('candidate-' + $s.id + '.batch.out.log')
        $cErr = Join-Path $logDir ('candidate-' + $s.id + '.batch.err.log')
        Remove-Item $cLog, $cErr -ErrorAction SilentlyContinue
        $c = Start-Process -FilePath 'powershell' -ArgumentList @('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', (Join-Path $PSScriptRoot 'start-exam-session-bg.ps1'), '-SessionId', $s.id, '-Port', [string]$s.port, '-CredentialRef', $CandidateCredentialRef) -PassThru -WindowStyle Hidden -RedirectStandardOutput $cLog -RedirectStandardError $cErr
        $s.candidate_pid = $c.Id
        $curl = Wait-Pattern $cLog 'CANDIDATE_URL=(http[^\s]+)' 150
        if (-not $curl) { throw ('candidate URL not found for ' + $s.id + '; see ' + $cLog) }
        # Do not hand a page to the candidate until the web port is actually
        # listening: opening Edge against a half-ready DSH was one way the page
        # could sit there with an empty session log.
        if (-not (Wait-Tcp ([int]$s.port) 45)) { Warn ('candidate port ' + $s.port + ' is not listening after 45s; opening the page anyway - check state\logs\candidate-' + $s.id + '.out.log') }
        else { Ok ('candidate port ' + $s.port + ' ready') }
        $s.url = ($curl -replace 'token=[^&]+', 'token=***')
        $bLog = Join-Path $logDir ('browser-' + $s.id + '.out.log')
        $bErr = Join-Path $logDir ('browser-' + $s.id + '.err.log')
        if ($NoBrowser) {
            Ok ($s.id + ' port=' + $s.port + ' pid=' + $c.Id + ' browser=skipped (-NoBrowser)')
        }
        else {
            if ($CandidateModel) {
                $browserScript = Join-Path $PSScriptRoot 'prepare-candidate-browser.ps1'
                $browserArgs = @('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', $browserScript, '-Url', $curl, '-Model', $CandidateModel, '-Label', ('cand-' + $s.id), '-DshPort', [string]$s.port)
            }
            else {
                $browserScript = Join-Path $PSScriptRoot 'open-candidate-browser.ps1'
                $browserArgs = @('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', $browserScript, '-Url', $curl, '-Label', ('cand-' + $s.id))
            }
            $b = Start-Process -FilePath 'powershell' -ArgumentList $browserArgs -PassThru -WindowStyle Hidden -RedirectStandardOutput $bLog -RedirectStandardError $bErr
            Start-Sleep -Milliseconds 1500
            $bPid = Wait-Pattern $bLog 'BROWSER_PID=(\d+)' 30
            $s.browser_pid = if ($bPid) { [int]$bPid } else { $b.Id }
            $profile = Wait-Pattern $bLog 'USER_DATA_DIR=([^\r\n]+)' 5
            if ($profile) { $s | Add-Member -NotePropertyName browser_profile -NotePropertyValue $profile.Trim() -Force }
            $modelState = Wait-Pattern $bLog 'MODEL_SELECTED=([^\r\n]+)' 5
            if ($modelState) { $s | Add-Member -NotePropertyName model_selection -NotePropertyValue $modelState.Trim() -Force }
            Ok ($s.id + ' port=' + $s.port + ' pid=' + $c.Id + ' browser=' + $b.Id + ' model=' + $(if ($modelState) { $modelState.Trim() } else { 'unknown' }))
        }
        Redact-Logs @($cLog) | Out-Null
        Save-BatchState $batch
    }

    Save-BatchState $batch

    if (-not $NoProctor -and -not $SkipPrompt) {
        Step 'send the proctor prompt (docs/10) to the proctor page'
        $docFile = Get-ChildItem (Join-Path $root 'docs') -Filter '10-*.md' -File | Select-Object -First 1
        if (-not $docFile) { throw 'docs/10-*.md not found (the proctor prompt document)' }
        $doc = [System.IO.File]::ReadAllText($docFile.FullName)
        # ASCII markers on purpose: this .ps1 must not depend on its own BOM to
        # read a Chinese filename/path (PS 5.1 reads non-BOM scripts as ANSI).
        $startMark = '<!-- PROMPT-START -->'
        $endMark = '<!-- PROMPT-END -->'
        $i = $doc.IndexOf($startMark)
        $j = $doc.IndexOf($endMark)
        if ($i -ge 0 -and $j -gt $i) {
            $body = $doc.Substring($i + $startMark.Length, $j - ($i + $startMark.Length)).Trim()
            $promptFile = Join-Path $stateDir 'proctor-prompt.txt'
            [System.IO.File]::WriteAllText($promptFile, $body, (New-Object System.Text.UTF8Encoding($false)))
            $env:ELECTRON_RUN_AS_NODE = '1'
            $batchOut = Join-Path $root 'tmp\batch'
            New-Item -ItemType Directory -Force -Path $batchOut | Out-Null
            $pick = Invoke-NodeTool @((Join-Path $root 'tests\conv-iso-drive.mjs'), 'pickmodel', '--debug-port', [string]$ProctorDebugPort, '--match', ('127.0.0.1:' + $ProctorPort), '--out', $batchOut, '--label', 'proctor-model', '--name', 'DeepSeek-V4.1-Flash')
            if ($pick -match '"stillUnselected":false') { Ok 'proctor model selected' } else { Warn 'could not auto-select the proctor model; select it manually on the proctor page' }
            $sent = Invoke-NodeTool @((Join-Path $root 'tests\conv-iso-drive.mjs'), 'send', '--debug-port', [string]$ProctorDebugPort, '--match', ('127.0.0.1:' + $ProctorPort), '--text-file', $promptFile, '--out', $batchOut, '--label', 'proctor-prompt', '--wait-ms', '90000')
            if ($sent -match '"submitted":true') { Ok 'proctor prompt sent; expect a ready report from the proctor' } else { Warn 'prompt send may have failed; paste it manually from docs/10' }

            Step 'start the proctor tick (keeps the AI proctor awake)'
            $t = Start-Process -FilePath 'powershell' -ArgumentList @('-ExecutionPolicy', 'Bypass', '-NoProfile', '-File', (Join-Path $PSScriptRoot 'proctor-tick.ps1'), '-DebugPort', [string]$ProctorDebugPort, '-Match', ('127.0.0.1:' + $ProctorPort), '-IntervalSec', '90') -PassThru -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logDir 'proctor-tick.out.log') -RedirectStandardError (Join-Path $logDir 'proctor-tick.err.log')
            $batch.tick_pid = $t.Id
            Save-BatchState $batch
            Ok ('tick pid=' + $t.Id + ' (every 90s)')
        }
        else { Warn 'prompt markers not found in docs/10; paste it manually' }
    }

    Write-JobStatus 'prepared'
    if ($Json) {
        Emit-Json @{ ok = $true; status = 'prepared'; started_at = $batch.started_at; sessions = @($batch.sessions); proctor_pid = $batch.proctor_pid; proctor_url = $batch.proctor_url; evidence_dir = '' }
    }
    else {
        Write-Host "`nBATCH PREPARED" -ForegroundColor Green
        Write-Host ("candidates: " + ($batch.sessions | ForEach-Object { $_.id + '@' + $_.port }) -join ', ')
        if ($batch.proctor_url) { Write-Host ("proctor: " + ($batch.proctor_url -replace 'token=[^&]+', 'token=***')) }
        Write-Host 'watch: state\logs\proctor-batch.out.log, reports\proctor-flags-<id>.jsonl'
    }
    exit 0
}

exit 0
