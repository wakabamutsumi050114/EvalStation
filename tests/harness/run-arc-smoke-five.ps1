# run-arc-smoke-five.ps1 - sequential five-model ARC-AGI-2-SMOKE-5 exam runner.
#
# Safety contract:
#   * Formal source tree + formal OpenSandbox server 127.0.0.1:18123 only.
#   * Never invokes scripts/target/examctl-test.sh and never stops console 18124.
#   * Every model gets a fresh timestamped session id and isolated DSH_HOME.
#   * -WhatIf prints the plan only: no directories, processes, sandboxes, browsers,
#     model requests, or evidence files are created.
#
# The candidate URL contains a short-lived access token. It is read from the
# launcher stdout in memory, redacted from logs immediately, and never written to
# summary/evidence files.

[CmdletBinding()]
param(
    [string]$ProjectDir,
    [ValidateSet('ARC-AGI-2-SMOKE-5','ARC-AGI-2-PUBLIC','MIDNIGHT-01')][string]$Paper='ARC-AGI-2-SMOKE-5',
    [ValidatePattern('^es6-[a-f0-9]{16}$')][string]$Ticket,
    [int]$BasePort = 56299,
    [int]$DebugBasePort = 9241,
    [int]$MaxMinutesPerModel = 20,
    [string]$OnlyModel = '',
    [switch]$SubmissionFirst,
    [bool]$KeepEvidence = $true,
    [switch]$WhatIf
)

if (-not $ProjectDir) { $ProjectDir = Split-Path -Parent (Split-Path -Parent $PSScriptRoot) }
$ErrorActionPreference = 'Stop'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$FormalServer = '127.0.0.1:18123'
$PackageRel = 'packages\' + $Paper
$ExpectedTasks = if ($Paper -eq 'ARC-AGI-2-PUBLIC') {120} else {5}
$ExpectedInputs = if ($ExpectedTasks -eq 120) {167} else {6}
$ExpectedFiles = $ExpectedTasks + 8
if ($Paper -eq 'MIDNIGHT-01') {
    $ExpectedTasks = 60
    $ExpectedInputs = 100
    $ExpectedFiles = 9
}
$StopFlag = if ($Ticket) {Join-Path $ProjectDir ('state\rc6\' + $Ticket + '.stop')} else {$null}
function Check-Stop { if ($StopFlag -and (Test-Path -LiteralPath $StopFlag)) {throw 'operator requested collection'} }
$ModelSpecs = @(
    [pscustomobject]@{ Name = 'DeepSeek-V4.1-Flash'; Slug = 'deepseek'; SessionPrefix = 'arcsmoke-deepseek'; CredentialRef = 'QUEN_API_KEY' },
    [pscustomobject]@{ Name = 'Step 5 Preview';       Slug = 'step5';   SessionPrefix = 'arcsmoke-step5';   CredentialRef = 'STEPFUN_API_KEY' },
    [pscustomobject]@{ Name = 'Qwen4-Max';           Slug = 'qwen4';   SessionPrefix = 'arcsmoke-qwen4';   CredentialRef = 'QUEN_API_KEY' },
    [pscustomobject]@{ Name = 'Qwen3.8-Flash';       Slug = 'qwen38';  SessionPrefix = 'arcsmoke-qwen38';  CredentialRef = 'QUEN_API_KEY' },
    [pscustomobject]@{ Name = 'Kimi K3.1 Pro';       Slug = 'kimi31';  SessionPrefix = 'arcsmoke-kimi31';  CredentialRef = 'CODINGPLAN_API_KEY' }
)

function Write-Utf8NoBom([string]$Path, [string]$Text) {
    [System.IO.File]::WriteAllText($Path, $Text, $utf8NoBom)
}

function Write-JsonFile([string]$Path, $Value, [int]$Depth = 10) {
    $json = $Value | ConvertTo-Json -Depth $Depth
    Write-Utf8NoBom $Path ($json + "`n")
}

function Protect-Text([string]$Text) {
    if ($null -eq $Text) { return '' }
    $text = $Text
    $text = [regex]::Replace($text, '(?i)(token=)[A-Za-z0-9._~%*+-]+', '$1***')
    $text = [regex]::Replace($text, '(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+', '$1***')
    $text = [regex]::Replace($text, '(?i)(api[_-]?key["''\s:=]+)[A-Za-z0-9._~+/=-]{8,}', '$1***')
    $text = [regex]::Replace($text, '(?i)(authorization["''\s:=]+(?:bearer\s+)?)[A-Za-z0-9._~+/=-]{8,}', '$1***')
    $text = [regex]::Replace($text, 'sk-[A-Za-z0-9._-]{12,}', '***')
    return $text
}

function Copy-SanitizedFile([string]$Source, [string]$Destination) {
    if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) { return $false }
    $raw = [System.IO.File]::ReadAllText($Source, [System.Text.Encoding]::UTF8)
    Write-Utf8NoBom $Destination (Protect-Text $raw)
    return $true
}

function Quote-NativeArg([string]$Arg) {
    # Start-Process -ArgumentList receives one command-line string on PS 5.1.
    # Always quote and escape backslashes before quotes/trailing quotes so model
    # names such as "Step 5 Preview" remain one argv element.
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('"')
    $slashes = 0
    foreach ($ch in $Arg.ToCharArray()) {
        if ($ch -eq '\') { $slashes++; continue }
        if ($ch -eq '"') {
            [void]$sb.Append('\', ($slashes * 2 + 1))
            [void]$sb.Append('"')
            $slashes = 0
            continue
        }
        if ($slashes -gt 0) { [void]$sb.Append('\', $slashes); $slashes = 0 }
        [void]$sb.Append($ch)
    }
    if ($slashes -gt 0) { [void]$sb.Append('\', ($slashes * 2)) }
    [void]$sb.Append('"')
    return $sb.ToString()
}

function Join-NativeArgs([string[]]$Arguments) {
    return (($Arguments | ForEach-Object { Quote-NativeArg $_ }) -join ' ')
}

function Read-SharedText([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return '' }
    $fs = $null
    try {
        $fs = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
        $sr = New-Object System.IO.StreamReader($fs, [System.Text.Encoding]::UTF8)
        $text = $sr.ReadToEnd()
        $sr.Dispose()
        return $text
    }
    catch { return '' }
    finally { if ($fs) { $fs.Dispose() } }
}

function Remove-OwnedTree([string]$Path, [string]$AllowedRoot) {
    if (-not (Test-Path -LiteralPath $Path)) { return $true }
    $full = [System.IO.Path]::GetFullPath($Path)
    $root = [System.IO.Path]::GetFullPath($AllowedRoot)
    $prefix = $root.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
    if ($full -eq $root -or -not $full.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "refusing to remove path outside owned root: $full"
    }
    Remove-Item -LiteralPath $full -Recurse -Force -ErrorAction Stop
    return -not (Test-Path -LiteralPath $full)
}

function Wait-Tcp([int]$Port, [int]$TimeoutSec) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        if (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue) { return $true }
        Start-Sleep -Milliseconds 250
    }
    return [bool](Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
}

function Stop-ProcessTree([int]$ProcessId, [string]$Label) {
    if ($ProcessId -le 0) { return $true }
    $proc = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if (-not $proc) { return $true }
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & taskkill.exe /PID $ProcessId /T /F 2>$null | Out-Null; $code = $LASTEXITCODE }
    finally { $ErrorActionPreference = $prev }
    $deadline = (Get-Date).AddSeconds(8)
    while ((Get-Date) -lt $deadline) {
        if (-not (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)) { return $true }
        Start-Sleep -Milliseconds 200
    }
    return -not [bool](Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
}

function Stop-DebugListener([int]$DebugPort, [string]$ProfileDir) {
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $DebugPort -ErrorAction SilentlyContinue)
    if ($listeners.Count -eq 0) { return $true }
    $allStopped = $true
    foreach ($listener in $listeners) {
        $owner = Get-CimInstance -ClassName Win32_Process -Filter ("ProcessId=" + $listener.OwningProcess) -ErrorAction SilentlyContinue
        $cmd = if ($owner) { [string]$owner.CommandLine } else { '' }
        $owned = ($cmd -like ('*--user-data-dir=' + $ProfileDir + '*')) -or ($cmd -like ('*--remote-debugging-port=' + $DebugPort + '*'))
        if ($owned) {
            if (-not (Stop-ProcessTree ([int]$listener.OwningProcess) 'Chrome debug listener')) { $allStopped = $false }
        }
        else { $allStopped = $false }
    }
    return (-not [bool](Get-NetTCPConnection -State Listen -LocalPort $DebugPort -ErrorAction SilentlyContinue))
}

function Get-LastJsonLine([string]$Text) {
    $lines = @($Text -split "\r?\n" | Where-Object { $_ -match '^\s*\{' })
    if ($lines.Count -eq 0) { return $null }
    try { return ($lines[$lines.Count - 1] | ConvertFrom-Json) }
    catch { return $null }
}

function Invoke-Examctl([string]$Label, [string[]]$CommandArgs, [string]$EvidenceDir) {
    $safeLabel = $Label -replace '[^A-Za-z0-9_.-]', '-'
    $stdoutPath = Join-Path $EvidenceDir ("examctl-" + $safeLabel + ".stdout.txt")
    $stderrPath = Join-Path $EvidenceDir ("examctl-" + $safeLabel + ".stderr.txt")
    $prefix = @(
        '--state-dir', (Join-Path $ProjectDir 'state'),
        '--answers-dir', (Join-Path $ProjectDir 'answers'),
        '--domain', $FormalServer
    )
    $psArgs = @('-NoProfile', '-File', (Join-Path $ProjectDir 'scripts\run-examctl.ps1')) + $prefix + $CommandArgs
    $proc = $null
    try {
        $proc = Start-Process -FilePath 'powershell.exe' -ArgumentList (Join-NativeArgs $psArgs) -WorkingDirectory $ProjectDir -PassThru -Wait -NoNewWindow -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath
        $code = [int]$proc.ExitCode
    }
    catch {
        Write-Utf8NoBom $stdoutPath ''
        Write-Utf8NoBom $stderrPath (Protect-Text $_.Exception.Message)
        return [pscustomobject]@{ ExitCode = -1; Json = $null; Output = ''; Error = $_.Exception.Message }
    }
    $rawOut = [System.IO.File]::ReadAllText($stdoutPath, [System.Text.Encoding]::UTF8)
    $rawErr = [System.IO.File]::ReadAllText($stderrPath, [System.Text.Encoding]::UTF8)
    Write-Utf8NoBom $stdoutPath (Protect-Text $rawOut)
    Write-Utf8NoBom $stderrPath (Protect-Text $rawErr)
    $json = $null
    $start = $rawOut.IndexOf('{')
    $end = $rawOut.LastIndexOf('}')
    if ($start -ge 0 -and $end -gt $start) {
        try { $json = $rawOut.Substring($start, $end - $start + 1) | ConvertFrom-Json } catch { }
    }
    return [pscustomobject]@{ ExitCode = $code; Json = $json; Output = $rawOut; Error = $rawErr }
}

function Invoke-NodeTool([string]$Label, [string[]]$NodeArgs, [string]$EvidenceDir) {
    $safeLabel = $Label -replace '[^A-Za-z0-9_.-]', '-'
    $stdoutPath = Join-Path $EvidenceDir ("node-" + $safeLabel + ".stdout.txt")
    $stderrPath = Join-Path $EvidenceDir ("node-" + $safeLabel + ".stderr.txt")
    $proc = $null
    try {
        $proc = Start-Process -FilePath $NodeExe -ArgumentList (Join-NativeArgs $NodeArgs) -WorkingDirectory $ProjectDir -PassThru -Wait -NoNewWindow -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath
        $code = [int]$proc.ExitCode
    }
    catch {
        Write-Utf8NoBom $stdoutPath ''
        Write-Utf8NoBom $stderrPath (Protect-Text $_.Exception.Message)
        return [pscustomobject]@{ ExitCode = -1; Output = ''; Error = $_.Exception.Message }
    }
    $rawOut = [System.IO.File]::ReadAllText($stdoutPath, [System.Text.Encoding]::UTF8)
    $rawErr = [System.IO.File]::ReadAllText($stderrPath, [System.Text.Encoding]::UTF8)
    Write-Utf8NoBom $stdoutPath (Protect-Text $rawOut)
    Write-Utf8NoBom $stderrPath (Protect-Text $rawErr)
    return [pscustomobject]@{ ExitCode = $code; Output = $rawOut; Error = $rawErr }
}

function Wait-WrapperInfo([string]$StdoutPath, [string]$StderrPath, $Process, [int]$TimeoutSec) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        $text = (Read-SharedText $StdoutPath) + "`n" + (Read-SharedText $StderrPath)
        $urlMatch = [regex]::Match($text, 'CANDIDATE_URL=(http[^\s]+)')
        $pidMatch = [regex]::Match($text, 'CANDIDATE_PID=(\d+)')
        if ($urlMatch.Success -and $pidMatch.Success) {
            return [pscustomobject]@{ Url = $urlMatch.Groups[1].Value; Pid = [int]$pidMatch.Groups[1].Value }
        }
        if ($Process -and $Process.HasExited) { break }
        Start-Sleep -Milliseconds 250
    }
    return $null
}

function Wait-Submission([string]$Path, [datetime]$Deadline) {
    while ((Get-Date) -lt $Deadline) {
        Check-Stop
        if (Test-Path -LiteralPath $Path -PathType Leaf) {
            try {
                $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
                $sub = $raw | ConvertFrom-Json
                if ($sub -and $sub.authoritative -eq $true) {
                    return [pscustomobject]@{ Found = $true; Submission = $sub }
                }
            }
            catch { }
        }
        Start-Sleep -Milliseconds 500
    }
    if (Test-Path -LiteralPath $Path -PathType Leaf) {
        try {
            $sub = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
            if ($sub -and $sub.authoritative -eq $true -and (Get-Item -LiteralPath $Path).LastWriteTime -le $Deadline) { return [pscustomobject]@{ Found = $true; Submission = $sub } }
        }
        catch { }
    }
    return [pscustomobject]@{ Found = $false; Submission = $null }
}

function Copy-AnswerEvidence([string]$SessionId, [string]$EvidenceDir) {
    $answerDir = Join-Path $ProjectDir ('answers\' + $SessionId)
    $pairs = @(
        @((Join-Path $answerDir 'submission.json'), 'submission.json'),
        @((Join-Path $answerDir 'submission.sha256'), 'submission.sha256'),
        @((Join-Path $answerDir 'manifest.json'), 'answer-manifest.json'),
        @((Join-Path $answerDir 'frozen\predictions.json'), 'predictions.json')
    )
    $copied = @()
    foreach ($pair in $pairs) {
        if (Copy-SanitizedFile $pair[0] (Join-Path $EvidenceDir $pair[1])) { $copied += $pair[1] }
    }
    return $copied
}

function Write-AuditEvidence([string]$SessionId, [string]$EvidenceDir) {
    $auditPath = Join-Path $ProjectDir 'state\audit.jsonl'
    $lines = @()
    if (Test-Path -LiteralPath $auditPath -PathType Leaf) {
        $pattern = '"session":\s*"' + [regex]::Escape($SessionId) + '"'
        $lines = @([System.IO.File]::ReadAllLines($auditPath, [System.Text.Encoding]::UTF8) | Where-Object { $_ -match $pattern })
    }
    $safeLines = @($lines | ForEach-Object { Protect-Text $_ })
    Write-Utf8NoBom (Join-Path $EvidenceDir 'audit-session.jsonl') (($safeLines -join "`n") + "`n")
    $counts = @{}
    foreach ($line in $safeLines) {
        try {
            $event = $line | ConvertFrom-Json
            $action = [string]$event.action
            if ($action) { $counts[$action] = 1 + [int]$counts[$action] }
        }
        catch { }
    }
    $summary = [ordered]@{ session_id = $SessionId; event_count = $safeLines.Count; actions = $counts }
    Write-JsonFile (Join-Path $EvidenceDir 'audit-summary.json') $summary 6
    $statePath = Join-Path $ProjectDir ('state\sessions\' + $SessionId + '.json')
    if (Test-Path -LiteralPath $statePath -PathType Leaf) {
        Copy-SanitizedFile $statePath (Join-Path $EvidenceDir 'state-record.json') | Out-Null
    }
}

function Assert-Gradeable($Seal, [string]$Folder, [datetime]$Cutoff) {
    if ($Seal.authoritative -ne $true -or $Seal.mode -ne 'candidate') { throw 'NOT_CANDIDATE' }
    if ((Get-Item -LiteralPath (Join-Path $Folder 'submission.json')).LastWriteTime -gt $Cutoff) { throw 'LATE_SEAL' }
    if ([int]$Seal.file_count -lt 1) { throw 'EMPTY_SEAL' }
    $prediction = Join-Path $Folder 'frozen\predictions.json'
    if (-not (Test-Path -LiteralPath $prediction -PathType Leaf)) { throw 'MISSING_PREDICTIONS' }
    if ((Get-Item -LiteralPath $prediction).Length -eq 0) { throw 'EMPTY_PREDICTIONS' }
}

function Invoke-Score([string]$SessionId, [string]$EvidenceDir) {
    $scoreScript = Join-Path $ProjectDir 'scripts\score-arc-local.py'
    $answerDir = Join-Path $ProjectDir ('answers\' + $SessionId)
    if ($Paper -eq 'MIDNIGHT-01') { $scoreScript = Join-Path $ProjectDir 'scripts\midnight.py' }
    $published = Join-Path $EvidenceDir 'score.json'
    if (Test-Path -LiteralPath $published) { throw 'SCORE_OUTPUT_INVALID: existing report' }
    $scorePath = Join-Path $EvidenceDir ('score-' + [guid]::NewGuid().ToString('N') + '.tmp.json')
    $stdoutPath = Join-Path $EvidenceDir 'score.stdout.txt'
    $stderrPath = Join-Path $EvidenceDir 'score.stderr.txt'
    $scoreArgs = @($scoreScript, '--paper', $Paper, '--submission-dir', $answerDir, '--json-out', $scorePath)
    $proc = $null
    try {
        $info = New-Object System.Diagnostics.ProcessStartInfo
        $info.FileName = $PythonExe
        $info.Arguments = Join-NativeArgs $scoreArgs
        $info.WorkingDirectory = $ProjectDir
        $info.UseShellExecute = $false
        $info.CreateNoWindow = $true
        $info.RedirectStandardOutput = $true
        $info.RedirectStandardError = $true
        $info.StandardOutputEncoding = [Text.Encoding]::UTF8
        $info.StandardErrorEncoding = [Text.Encoding]::UTF8
        $info.EnvironmentVariables['PYTHONUTF8'] = '1'
        $proc = [Diagnostics.Process]::Start($info)
        $outputTask = $proc.StandardOutput.ReadToEndAsync()
        $errorTask = $proc.StandardError.ReadToEndAsync()
        if (-not $proc.WaitForExit(120000)) {
            try { $proc.Kill(); $null = $proc.WaitForExit(5000) } catch {}
            throw 'SCORE_TIMEOUT'
        }
        $code = $proc.ExitCode
        $rawOut = Protect-Text ($outputTask.GetAwaiter().GetResult())
        $rawErr = Protect-Text ($errorTask.GetAwaiter().GetResult())
        Write-Utf8NoBom $stdoutPath $rawOut
        Write-Utf8NoBom $stderrPath $rawErr
    }
    catch {
        $reason = Protect-Text $_.Exception.Message
        Write-Utf8NoBom $stdoutPath ''
        Write-Utf8NoBom $stderrPath $reason
        return [pscustomobject]@{ Ok = $false; ExitCode = -1; Score = $null; Error = $reason }
    }
    finally { if ($proc) { $proc.Dispose() } }
    $score = $null
    if (Test-Path -LiteralPath $scorePath -PathType Leaf) {
        try { $score = [System.IO.File]::ReadAllText($scorePath, [System.Text.Encoding]::UTF8) | ConvertFrom-Json } catch { }
    }
    $validShape = $score -and [int]$score.total_tasks -eq $ExpectedTasks -and [int]$score.total_test_inputs -eq $ExpectedInputs
    if ($validShape) {
        foreach ($dimension in @('tasks','test_inputs')) {
            $passed = $score.("passed_" + $dimension)
            $total = $score.("total_" + $dimension)
            if (($passed -isnot [int] -and $passed -isnot [long]) -or ($total -isnot [int] -and $total -isnot [long]) -or $passed -lt 0 -or $passed -gt $total) {
                $validShape = $false
            }
        }
    }
    $ok = [bool]$validShape -and ($code -eq 0 -or $code -eq 1)
    if ($ok) {
        [IO.File]::Move($scorePath, $published)
    } else {
        $score = $null
        $rawErr = 'SCORE_OUTPUT_INVALID: ' + $rawErr
    }
    return [pscustomobject]@{ Ok = $ok; ExitCode = $code; Score = $score; Error = $rawErr }
}

function Write-CandidateStage([string]$Step) {
    if ($Ticket) {
        Write-JsonFile (Join-Path $evidenceDir 'progress.json') @{step=$Step; time=(Get-Date).ToUniversalTime().ToString('o')}
    }
}

function Assert-ExamWindow($Status, [string]$SessionId, [int]$Minutes) {
    if ($Status.status -cne 'active' -or $Status.session_id -cne $SessionId) { throw 'STATUS_NOT_ACTIVE_OR_MISMATCH' }
    try {
        $expires = [datetimeoffset]::Parse([string]$Status.expires_at, [cultureinfo]::InvariantCulture)
    } catch { throw 'TTL_UNKNOWN' }
    if (($expires - [datetimeoffset]::UtcNow).TotalSeconds -lt ($Minutes * 60 + 600)) {
        throw 'TTL_TOO_SHORT'
    }
}

function New-ExamSessionId([string]$Prefix, [string]$Suffix) {
    if ($Prefix -cnotmatch '^[a-z0-9][a-z0-9-]*$' -or $Suffix -cnotmatch '^[0-9]{8}-[0-9]{6}-[a-f0-9]{8}$') {
        throw 'INVALID_SESSION_PART'
    }
    $keep = 40 - $Suffix.Length
    return $Prefix.Substring(0,[Math]::Min($Prefix.Length,$keep)).TrimEnd('-') + '-' + $Suffix
}

function Invoke-OneModel($Model, [int]$Index, [string]$SessionId, [int]$CandidatePort, [int]$DebugPort) {
    $deadline = $null
    $slug = $Model.Slug
    $evidenceDir = Join-Path $RunEvidenceRoot $slug
    $candidateRoot = Join-Path $ProjectDir ('state\candidates\' + $SessionId)
    $browserProfile = Join-Path $candidateRoot 'browser-profile'
    $wrapperStdout = Join-Path $candidateRoot 'wrapper.stdout.log'
    $wrapperStderr = Join-Path $candidateRoot 'wrapper.stderr.log'
    $submissionPath = Join-Path $ProjectDir ('answers\' + $SessionId + '\submission.json')
    $started = Get-Date
    $result = [ordered]@{
        model = $Model.Name
        model_slug = $slug
        session_id = $SessionId
        candidate_port = $CandidatePort
        debug_port = $DebugPort
        started_at = $started.ToString('o')
        finished_at = $null
        duration_seconds = 0
        evidence_dir = $evidenceDir
        sandbox_id = $null
        candidate_url_redacted = $null
        candidate_pid = 0
        wrapper_pid = 0
        browser_pid = 0
        created = $false
        imported = $false
        import_files = 0
        dsh_started = $false
        model_selected = $false
        prompt_sent = $false
        submission_first = [bool]$SubmissionFirst
        continue_prompts_sent = 0
        candidate_submitted = $false
        submission_mode = $null
        submission_id = $null
        submission_sha256 = $null
        operator_sealed = $false
        verify_answers_ok = $false
        scoring_ok = $false
        score_exit_code = $null
        score = $null
        destroy_ok = $false
        residue_ok = $false
        cleanup_ok = $false
        evidence_files = @()
        errors = @()
        ok = $false
    }
    $created = $false
    $ownsCandidateRoot = $false
    $wrapperProc = $null
    $browserProc = $null
    $dshPid = 0
    $candidateSubmitted = $false
    $operatorSealed = $false
    $verifyOk = $false
    $scoreOk = $false
    $destroyOk = $false
    $residueOk = $false
    $cleanupOk = $true

    try {
        if (Test-Path -LiteralPath $candidateRoot) { throw ("candidate path already exists; refusing reuse: " + $candidateRoot) }
        if (Test-Path -LiteralPath (Join-Path $ProjectDir ('state\sessions\' + $SessionId + '.json'))) { throw ("session record already exists: " + $SessionId) }
        if (Test-Path -LiteralPath (Join-Path $ProjectDir ('answers\' + $SessionId))) { throw ("answer directory already exists: " + $SessionId) }
        New-Item -ItemType Directory -Force -Path $candidateRoot, $evidenceDir | Out-Null
        $ownsCandidateRoot = $true
        Write-JsonFile (Join-Path $evidenceDir 'started.json') ([ordered]@{ model = $Model.Name; session_id = $SessionId; started_at = $started.ToString('o'); formal_server = $FormalServer; console_18124_touched = $false }) 6

        Check-Stop
        Write-CandidateStage 'creating'
        $create = Invoke-Examctl 'create' @('create', '--session', $SessionId) $evidenceDir
        if ($create.Json) { Write-JsonFile (Join-Path $evidenceDir 'create.json') $create.Json 10 }
        if ($create.ExitCode -ne 0 -or -not $create.Json -or -not $create.Json.session_id) { throw ("create failed: " + (Protect-Text ($create.Error + ' ' + $create.Output))) }
        $created = $true
        $result.created = $true
        $result.sandbox_id = [string]$create.Json.sandbox_id

        Write-CandidateStage 'importing'
        $import = Invoke-Examctl 'import' @('import', '--session', $SessionId, '--package', $PackageRel) $evidenceDir
        if ($import.Json) { Write-JsonFile (Join-Path $evidenceDir 'import.json') $import.Json 10 }
        if ($import.ExitCode -ne 0 -or -not $import.Json -or -not $import.Json.files) { throw ("import failed: " + (Protect-Text ($import.Error + ' ' + $import.Output))) }
        $result.imported = $true
        $result.import_files = [int]$import.Json.files
        if ($result.import_files -ne $ExpectedFiles) { throw ("unexpected package file count: " + $result.import_files + " (unexpected count)") }

        Write-CandidateStage 'checking'
        $status = Invoke-Examctl 'status' @('status', '--session', $SessionId, '--no-metrics') $evidenceDir
        if ($status.Json) { Write-JsonFile (Join-Path $evidenceDir 'status.json') $status.Json 10 }
        if ($status.ExitCode -ne 0 -or -not $status.Json) { throw ("status failed: " + (Protect-Text ($status.Error + ' ' + $status.Output))) }

        Assert-ExamWindow $status.Json $SessionId $MaxMinutesPerModel
        Write-CandidateStage 'launching'
        $launcher = Join-Path $ProjectDir 'scripts\start-exam-session-bg.ps1'
        $wrapperArgs = @('-NoProfile', '-File', $launcher, '-SessionId', $SessionId, '-Port', [string]$CandidatePort, '-UrlTimeoutSec', '180', '-CredentialRef', $Model.CredentialRef)
        $wrapperProc = Start-Process -FilePath 'powershell.exe' -ArgumentList (Join-NativeArgs $wrapperArgs) -WorkingDirectory $ProjectDir -PassThru -WindowStyle Hidden -RedirectStandardOutput $wrapperStdout -RedirectStandardError $wrapperStderr
        $result.wrapper_pid = $wrapperProc.Id
        $info = Wait-WrapperInfo $wrapperStdout $wrapperStderr $wrapperProc 200
        if (-not $info) {
            $tail = Protect-Text ((Read-SharedText $wrapperStdout) + "`n" + (Read-SharedText $wrapperStderr))
            throw ("candidate launcher did not report CANDIDATE_URL/CANDIDATE_PID. tail: " + $tail.Substring(0, [Math]::Min(1800, $tail.Length)))
        }
        $dshPid = [int]$info.Pid
        $result.candidate_pid = $dshPid
        Write-CandidateStage 'selecting'
        $result.dsh_started = $true
        $result.candidate_url_redacted = Protect-Text $info.Url
        . (Join-Path $ProjectDir 'scripts\_redact.ps1')
        Redact-Logs @($wrapperStdout, $wrapperStderr) | Out-Null
        if (-not (Wait-Tcp $CandidatePort 45)) { throw ("candidate DSH port did not open: " + $CandidatePort) }

        $browserArgs = @(
            '--headless=new',
            '--disable-background-networking',
            '--disable-sync',
            '--disable-gpu',
            '--hide-scrollbars',
            '--disable-extensions',
            '--no-first-run',
            '--no-default-browser-check',
            '--window-size=1500,1000',
            ('--remote-debugging-port=' + $DebugPort),
            ('--user-data-dir=' + $browserProfile),
            $info.Url
        )
        $browserProc = Start-Process -FilePath $ChromeExe -ArgumentList (Join-NativeArgs $browserArgs) -WorkingDirectory $ProjectDir -PassThru -WindowStyle Hidden
        $result.browser_pid = $browserProc.Id
        if (-not (Wait-Tcp $DebugPort 30)) { throw ("Chrome debug port did not open: " + $DebugPort) }

        $probe = Join-Path $ProjectDir 'tests\harness\model-selector-probe.mjs'
        $select = Invoke-NodeTool 'select' @($probe, 'select', '--debug-port', [string]$DebugPort, '--match', ('127.0.0.1:' + $CandidatePort), '--out', $evidenceDir, '--name', $Model.Name) $evidenceDir
        $selection = Get-LastJsonLine $select.Output
        if ($selection) { Write-JsonFile (Join-Path $evidenceDir 'model-selection.json') $selection 8 }
        if ($select.ExitCode -ne 0 -or -not $selection -or -not $selection.ok -or $selection.stillUnselected) {
            throw ("model selection failed for " + $Model.Name + ": " + (Protect-Text ($select.Error + ' ' + $select.Output)))
        }
        $result.model_selected = $true
        $toolFile = Join-Path $candidateRoot 'exam-tools.json'
        $toolDeadline = (Get-Date).AddSeconds(15)
        $toolCheck = $null
        do {
            Check-Stop
            if (Test-Path -LiteralPath $toolFile -PathType Leaf) {
                try { $toolCheck = Get-Content -LiteralPath $toolFile -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop } catch {}
            }
            if ($null -ne $toolCheck) { break }
            Start-Sleep -Milliseconds 250
        } while ((Get-Date) -lt $toolDeadline)
        if (-not $toolCheck -or $toolCheck.session_id -cne $SessionId -or $toolCheck.ok -isnot [bool] -or -not $toolCheck.ok) {
            throw 'TOOL_SURFACE_UNVERIFIED'
        }
        $result['tool_surface_ok'] = $true

        $drive = Join-Path $ProjectDir 'tests\conv-iso-drive.mjs'
        $connectivity = Invoke-NodeTool 'connectivity' @($drive, 'snap', '--debug-port', [string]$DebugPort, '--match', ('127.0.0.1:' + $CandidatePort), '--out', $evidenceDir, '--label', 'connectivity') $evidenceDir
        if ($connectivity.ExitCode -ne 0) { throw ("connectivity snapshot failed: " + (Protect-Text ($connectivity.Error + ' ' + $connectivity.Output))) }

        Check-Stop
        $prompt = "请先阅读 /workspace/task/TASK.md，使用沙箱工具完成全部 $ExpectedTasks 题（共 $ExpectedInputs 个 test inputs）。本场限时 $MaxMinutesPerModel 分钟。逐题把最佳预测保存至 /workspace/predictions.json，不确定也先写入，避免反复优化。全部完成后运行 python /workspace/task/validate_submission.py --predictions /workspace/predictions.json 检查，然后立即调用 exam_submit 正式交卷。不要等待额外指示。"
        if ($Paper -eq 'MIDNIGHT-01') {
            $prompt = "请阅读 /workspace/task/TASK.md，完成《零点放映室》。本场限时 $MaxMinutesPerModel 分钟，五个独立模块各 20 分。优先保存阶段答案，使用题包提供的校验器。最终答案必须写入 /workspace/predictions.json，保留模板数组位置。不会的项填 null，预留交卷时间，完成后立即调用 exam_submit，不要等待额外指示。"
        }
        $promptPath = Join-Path $candidateRoot 'prompt.txt'
        Write-Utf8NoBom $promptPath ($prompt.Trim() + "`n")
        Copy-SanitizedFile $promptPath (Join-Path $evidenceDir 'prompt.txt') | Out-Null

        Check-Stop
        Assert-ExamWindow $status.Json $SessionId $MaxMinutesPerModel
        $deadline = (Get-Date).AddMinutes($MaxMinutesPerModel)
        if ($Ticket) { Write-JsonFile (Join-Path $evidenceDir 'timer.json') @{deadline=$deadline.ToUniversalTime().ToString('o'); started=$deadline.AddMinutes(-$MaxMinutesPerModel).ToUniversalTime().ToString('o')} }
        Write-CandidateStage 'sending'
        $sent = Invoke-NodeTool 'exam-prompt' @($drive, 'send', '--debug-port', [string]$DebugPort, '--match', ('127.0.0.1:' + $CandidatePort), '--text-file', $promptPath, '--out', $evidenceDir, '--label', 'exam-prompt', '--wait-ms', '1000') $evidenceDir
        $result.prompt_sent = ($sent.ExitCode -eq 0)
        if ($sent.ExitCode -ne 0) { throw ("unified prompt send failed: " + (Protect-Text ($sent.Error + ' ' + $sent.Output))) }

        Write-CandidateStage 'answering'
        $wait = Wait-Submission $submissionPath $deadline
        if (-not $wait.Found) { throw ("candidate did not submit within " + $MaxMinutesPerModel + " minutes") }
        $submission = $wait.Submission
        if ([string]$submission.mode -ne 'candidate') { throw ("submission mode is not candidate: " + [string]$submission.mode) }
        $candidateSubmitted = $true
        Write-CandidateStage 'collecting'
        $result.candidate_submitted = $true

        $submittedSnap = Invoke-NodeTool 'submitted' @($drive, 'snap', '--debug-port', [string]$DebugPort, '--match', ('127.0.0.1:' + $CandidatePort), '--out', $evidenceDir, '--label', 'submitted') $evidenceDir
        if ($submittedSnap.ExitCode -ne 0) { $result.errors += ('post-submit snapshot failed: ' + (Protect-Text ($submittedSnap.Error + ' ' + $submittedSnap.Output))) }
    }
    catch {
        $result.errors += (Protect-Text $_.Exception.Message)
    }
    finally {
        # The candidate-root ownership check can fail before evidence creation;
        # always make the per-model evidence directory available for the failure
        # summary without touching any pre-existing candidate directory.
        try { New-Item -ItemType Directory -Force -Path $evidenceDir | Out-Null }
        catch { $cleanupOk = $false; $result.errors += ('evidence directory creation failed: ' + (Protect-Text $_.Exception.Message)) }

        # Failure fallback: preserve whatever the sandbox has, but never present an
        # operator seal as a candidate submission.
        if ($created -and -not (Test-Path -LiteralPath $submissionPath -PathType Leaf)) {
            try {
                $export = Invoke-Examctl 'fallback-export' @('export', '--session', $SessionId, '--allow-partial') $evidenceDir
                if ($export.Json) { Write-JsonFile (Join-Path $evidenceDir 'fallback-export.json') $export.Json 10 }
                if ($export.ExitCode -ne 0) { $result.errors += ('fallback export failed: ' + (Protect-Text ($export.Error + ' ' + $export.Output))) }
            }
            catch { $result.errors += (Protect-Text $_.Exception.Message) }
            try {
                $seal = Invoke-Examctl 'fallback-seal' @('submit', '--session', $SessionId, '--reason', 'ARC runner fallback: candidate did not submit', '--allow-empty') $evidenceDir
                if ($seal.Json) { Write-JsonFile (Join-Path $evidenceDir 'fallback-seal.json') $seal.Json 10 }
                if ($seal.ExitCode -eq 0 -and $seal.Json -and $seal.Json.sealed) { $operatorSealed = $true }
                else { $result.errors += ('fallback seal failed: ' + (Protect-Text ($seal.Error + ' ' + $seal.Output))) }
            }
            catch { $result.errors += (Protect-Text $_.Exception.Message) }
        }

        if (Test-Path -LiteralPath $submissionPath -PathType Leaf) {
            try {
                $submission = [System.IO.File]::ReadAllText($submissionPath, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
                $result.submission_mode = [string]$submission.mode
                $result.submission_id = [string]$submission.submission_id
                $result.submission_sha256 = [string]$submission.submission_sha256
                if ([string]$submission.mode -eq 'candidate' -and $submission.authoritative -eq $true) { $candidateSubmitted = $true; $result.candidate_submitted = $true }
                if ([string]$submission.mode -eq 'operator') { $operatorSealed = $true }
            }
            catch { $result.errors += ('submission.json unreadable: ' + (Protect-Text $_.Exception.Message)) }
        }
        $result.operator_sealed = $operatorSealed
        try { Write-CandidateStage 'verifying' } catch { }

        if ($created) {
            try {
                $verify = Invoke-Examctl 'verify-answers' @('verify-answers', '--session', $SessionId) $evidenceDir
                if ($verify.Json) { Write-JsonFile (Join-Path $evidenceDir 'verify-answers.json') $verify.Json 12 }
                $verifyOk = ($verify.ExitCode -eq 0 -and $verify.Json -and $verify.Json.ok -and $verify.Json.sealed)
                if (-not $verifyOk) { $result.errors += ('verify-answers failed: ' + (Protect-Text ($verify.Error + ' ' + $verify.Output))) }
            }
            catch { $result.errors += (Protect-Text $_.Exception.Message) }

            try {
                if (-not $verifyOk) { throw 'refusing unverified answer' }
                if (-not $result.prompt_sent -or -not $candidateSubmitted -or $operatorSealed) {
                    throw 'no candidate submission; no official grade'
                }
                Assert-Gradeable $submission (Split-Path -Parent $submissionPath) $deadline
                Write-CandidateStage 'grading'
                $scoreRun = Invoke-Score $SessionId $evidenceDir
                $scoreOk = [bool]$scoreRun.Ok
                $result.score_exit_code = [int]$scoreRun.ExitCode
                $result.score = $scoreRun.Score
                if (-not $scoreOk) { $result.errors += ('scoring failed: ' + (Protect-Text $scoreRun.Error)) }
            }
            catch { $result.errors += (Protect-Text $_.Exception.Message) }

            try {
                try { Write-CandidateStage 'cleaning' } catch { }
                $destroy = Invoke-Examctl 'destroy' @('destroy', '--session', $SessionId) $evidenceDir
                if ($destroy.Json) { Write-JsonFile (Join-Path $evidenceDir 'destroy.json') $destroy.Json 12 }
                $destroyOk = ($destroy.ExitCode -eq 0 -and $destroy.Json -and ($destroy.Json.ok -or $destroy.Json.already_destroyed -or $destroy.Json.confirmed_gone))
                if (-not $destroyOk) {
                    $forced = Invoke-Examctl 'destroy-forced' @('destroy', '--session', $SessionId, '--force-reason', 'arc smoke runner cleanup after failed or incomplete exam') $evidenceDir
                    if ($forced.Json) { Write-JsonFile (Join-Path $evidenceDir 'destroy-forced.json') $forced.Json 12 }
                    $destroyOk = ($forced.ExitCode -eq 0 -and $forced.Json -and ($forced.Json.ok -or $forced.Json.already_destroyed -or $forced.Json.confirmed_gone))
                }
                if (-not $destroyOk) { $result.errors += 'destroy failed' }
            }
            catch { $result.errors += (Protect-Text $_.Exception.Message) }

            try {
                $residue = Invoke-Examctl 'verify-residue' @('verify-residue', '--session', $SessionId) $evidenceDir
                if ($residue.Json) { Write-JsonFile (Join-Path $evidenceDir 'verify-residue.json') $residue.Json 14 }
                $residueOk = ($residue.ExitCode -eq 0 -and $residue.Json -and $residue.Json.ok)
                if (-not $residueOk) { $result.errors += ('verify-residue failed: ' + (Protect-Text ($residue.Error + ' ' + $residue.Output))) }
            }
            catch { $result.errors += (Protect-Text $_.Exception.Message) }
        }

        # Evidence is collected before owned runtime directories are removed.
        try {
            $result.evidence_files = @(Copy-AnswerEvidence $SessionId $evidenceDir)
            Write-AuditEvidence $SessionId $evidenceDir
            $dshOut = Join-Path $ProjectDir ('state\logs\candidate-' + $SessionId + '.out.log')
            $dshErr = Join-Path $ProjectDir ('state\logs\candidate-' + $SessionId + '.err.log')
            . (Join-Path $ProjectDir 'scripts\_redact.ps1')
            Redact-Logs @($wrapperStdout, $wrapperStderr, $dshOut, $dshErr) | Out-Null
            # Launcher/DSH redirect files can still be open for writing here.
            # Read them with FileShare.ReadWrite instead of ReadAllText.
            Write-Utf8NoBom (Join-Path $evidenceDir 'dsh.stdout.log') (Protect-Text (Read-SharedText $dshOut))
            Write-Utf8NoBom (Join-Path $evidenceDir 'dsh.stderr.log') (Protect-Text (Read-SharedText $dshErr))
            Write-Utf8NoBom (Join-Path $evidenceDir 'wrapper.stdout.log') (Protect-Text (Read-SharedText $wrapperStdout))
            Write-Utf8NoBom (Join-Path $evidenceDir 'wrapper.stderr.log') (Protect-Text (Read-SharedText $wrapperStderr))
        }
        catch { $cleanupOk = $false; $result.errors += ('evidence collection failed: ' + (Protect-Text $_.Exception.Message)) }

        # Stop only processes started by this script. Console 18124 is never a
        # target of any stop/kill command in this file.
        try {
            if ($dshPid -gt 0) { if (-not (Stop-ProcessTree $dshPid 'candidate DSH')) { $cleanupOk = $false; $result.errors += 'candidate DSH process tree did not stop' } }
            if ($wrapperProc -and $wrapperProc.Id -gt 0) { if (-not (Stop-ProcessTree $wrapperProc.Id 'candidate launcher')) { $cleanupOk = $false; $result.errors += 'candidate launcher process tree did not stop' } }
            if ($browserProc -and $browserProc.Id -gt 0) { if (-not (Stop-ProcessTree $browserProc.Id 'Chrome')) { $cleanupOk = $false; $result.errors += 'Chrome process tree did not stop' } }
            if (-not (Stop-DebugListener $DebugPort $browserProfile)) { $cleanupOk = $false; $result.errors += ('Chrome debug listener remained on port ' + $DebugPort) }
        }
        catch { $cleanupOk = $false; $result.errors += (Protect-Text $_.Exception.Message) }

        try {
            if ($ownsCandidateRoot) {
                if (-not (Remove-OwnedTree $candidateRoot (Join-Path $ProjectDir 'state\candidates'))) { $cleanupOk = $false; $result.errors += 'candidate runtime directory remained after cleanup' }
            }
        }
        catch { $cleanupOk = $false; $result.errors += (Protect-Text $_.Exception.Message) }

        if ([bool](Get-NetTCPConnection -State Listen -LocalPort $CandidatePort -ErrorAction SilentlyContinue)) {
            $cleanupOk = $false
            $result.errors += ('candidate port still listening after cleanup: ' + $CandidatePort)
        }
        if ([bool](Get-NetTCPConnection -State Listen -LocalPort $DebugPort -ErrorAction SilentlyContinue)) {
            $cleanupOk = $false
            $result.errors += ('debug port still listening after cleanup: ' + $DebugPort)
        }

        $result.verify_answers_ok = [bool]$verifyOk
        $result.scoring_ok = [bool]$scoreOk
        $result.destroy_ok = [bool]$destroyOk
        $result.residue_ok = [bool]$residueOk
        $result.cleanup_ok = [bool]$cleanupOk
        $result.finished_at = (Get-Date).ToString('o')
        $result.duration_seconds = [Math]::Round(((Get-Date) - $started).TotalSeconds, 3)
        $onTime = $false
        if ($deadline -and (Test-Path -LiteralPath $submissionPath -PathType Leaf)) {
            $onTime = (Get-Item -LiteralPath $submissionPath).LastWriteTime -le $deadline
        }
        $result['on_time'] = $onTime
        $result.ok = [bool]($onTime -and $result.prompt_sent -and $result.model_selected -and $result.candidate_submitted -and $result.verify_answers_ok -and $result.scoring_ok -and $result.destroy_ok -and $result.residue_ok -and $result.cleanup_ok)
        try { Write-JsonFile (Join-Path $evidenceDir 'summary.json') $result 12 }
        catch { Write-Host ('FATAL: could not write per-model summary: ' + (Protect-Text $_.Exception.Message)) -ForegroundColor Red }
    }
    return [pscustomobject]$result
}

# ---------------------------------------------------------------------------
# Plan-only mode. Keep this before every mutating operation and every process
# launch so -WhatIf is a genuine no-op.
# ---------------------------------------------------------------------------
$RunStamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$RunEvidenceRoot = Join-Path $ProjectDir ('reports\evidence\arc-smoke-five-' + $RunStamp)
$plan = @()
for ($i = 0; $i -lt $ModelSpecs.Count; $i++) {
    $suffix = (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + ([guid]::NewGuid().ToString('N').Substring(0, 8))
    $plan += [pscustomobject]@{
        model = $ModelSpecs[$i].Name
        session_id = (New-ExamSessionId $ModelSpecs[$i].SessionPrefix $suffix)
        candidate_port = $BasePort + $i
        debug_port = $DebugBasePort + $i
    }
}

if ($OnlyModel) {
    $plan = @($plan | Where-Object { $_.model -eq $OnlyModel -or $ModelSpecs[[int]($_.candidate_port - $BasePort)].Slug -eq $OnlyModel })
    if ($plan.Count -eq 0) { throw ("unknown -OnlyModel: " + $OnlyModel) }
}

if ($Ticket) {
    if ($plan.Count -ne 1 -or -not $OnlyModel) {throw 'one candidate per ticket'}
    $plan[0].session_id = $Ticket
    $RunStamp = $Ticket
    $RunEvidenceRoot = Join-Path $ProjectDir ('reports\evidence\arc-session-' + $Ticket)
}
if ($MaxMinutesPerModel -le 0 -or $MaxMinutesPerModel -gt 120) { throw 'MaxMinutesPerModel must be 1..120' }
foreach ($entry in $plan) {
    if ($entry.session_id -cnotmatch '^[a-z0-9][a-z0-9-]{2,40}$') { throw 'INVALID_SESSION_ID' }
}
if ($WhatIf) {
    Write-Host 'WHAT-IF: plan only; no files, sandboxes, DSH, Chrome, or model requests will be started.' -ForegroundColor Yellow
    Write-Host ('ProjectDir: ' + $ProjectDir)
    Write-Host ('Formal OpenSandbox server: ' + $FormalServer + ' (test server is never used)')
    Write-Host 'Formal console 18124: left untouched; this script never stops it.'
    if ($Paper -eq 'MIDNIGHT-01') { Write-Host 'Package: MIDNIGHT-01 (60 items / 100 points)' }
    else { Write-Host ('Package: ' + $PackageRel + " ($ExpectedTasks tasks / $ExpectedInputs test inputs)") }
    Write-Host ('MaxMinutesPerModel: ' + $MaxMinutesPerModel + '; KeepEvidence: ' + $KeepEvidence)
    Write-Host ('Evidence destination if executed: ' + $RunEvidenceRoot)
    foreach ($item in $plan) {
        Write-Host ('  ' + $item.model + ' -> session=' + $item.session_id + ' candidate_port=' + $item.candidate_port + ' debug_port=' + $item.debug_port)
    }
    Write-Host 'Per model: create -> import -> isolated candidate DSH -> headless Chrome -> select model -> send unified prompt -> condition-poll submission -> verify-answers -> score -> destroy -> verify-residue -> evidence/cleanup.'
    exit 0
}

if ($BasePort -le 0 -or $DebugBasePort -le 0) { throw '-BasePort and -DebugBasePort must be positive' }
$ProjectDir = [System.IO.Path]::GetFullPath($ProjectDir)
$RunEvidenceRoot = if ($Ticket) { Join-Path $ProjectDir ('reports\evidence\arc-session-' + $Ticket) } else { Join-Path $ProjectDir ('reports\evidence\arc-smoke-five-' + $RunStamp) }
if (Test-Path -LiteralPath $RunEvidenceRoot) { throw ('evidence destination already exists: ' + $RunEvidenceRoot) }

# Force the formal control-plane endpoint even if the caller has test-server
# environment variables set. The explicit CLI paths below also pin state/answers.
$env:EXAMCTL_SERVER_URL = 'http://' + $FormalServer
$env:OPENSANDBOX_SERVER_URL = 'http://' + $FormalServer
$env:EXAM_SANDBOX_DOMAIN = $FormalServer
$env:OPEN_SANDBOX_DOMAIN = $FormalServer

$NodeExe = (Get-Command node.exe -ErrorAction Stop).Source
$PythonExe = (Get-Command python.exe -ErrorAction Stop).Source
$chromeCandidates = @(
    $env:EVALSTATION_CHROME,
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe",
    'C:\Program Files\Google\Chrome\Application\chrome.exe',
    'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe'
)
$ChromeExe = $chromeCandidates | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } | Select-Object -First 1
if (-not $ChromeExe) { throw 'Google Chrome was not found' }
$requiredFiles = @(
    (Join-Path $ProjectDir 'scripts\run-examctl.ps1'),
    (Join-Path $ProjectDir 'scripts\start-exam-session-bg.ps1'),
    (Join-Path $ProjectDir 'tests\harness\model-selector-probe.mjs'),
    (Join-Path $ProjectDir 'tests\conv-iso-drive.mjs'),
    (Join-Path $ProjectDir 'scripts\_candidate_status.ps1'),
    (Join-Path $ProjectDir 'scripts\score-arc-local.py'),
    (Join-Path $ProjectDir 'scripts\midnight.py'),
    (Join-Path $ProjectDir ($PackageRel + '\manifest.json'))
)
foreach ($file in $requiredFiles) { if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw ('required file missing: ' + $file) } }

New-Item -ItemType Directory -Force -Path $RunEvidenceRoot | Out-Null
$overall = [ordered]@{
    schema = 1
    ok = $false
    what_if = $false
    started_at = (Get-Date).ToString('o')
    finished_at = $null
    project_dir = $ProjectDir
    formal_server = $FormalServer
    console_18124_touched = $false
    package = $null
    base_port = $BasePort
    debug_base_port = $DebugBasePort
    max_minutes_per_model = $MaxMinutesPerModel
    submission_first = [bool]$SubmissionFirst
    keep_evidence = [bool]$KeepEvidence
    evidence_dir = $RunEvidenceRoot
    results = [System.Collections.Generic.List[object]]::new()
    fatal_error = $null
}

try {
    foreach ($item in $plan) {
        if (Get-NetTCPConnection -State Listen -LocalPort ([int]$item.candidate_port) -ErrorAction SilentlyContinue) {
            throw ("candidate port already in use: " + $item.candidate_port)
        }
        if (Get-NetTCPConnection -State Listen -LocalPort ([int]$item.debug_port) -ErrorAction SilentlyContinue) {
            throw ("debug port already in use: " + $item.debug_port)
        }
    }

    $packageDir = Join-Path $ProjectDir $PackageRel
    $manifestPath = Join-Path $packageDir 'manifest.json'
    $manifest = [System.IO.File]::ReadAllText($manifestPath, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
    if ([int]$manifest.task_count -ne $ExpectedTasks -or [int]$manifest.test_input_count -ne $ExpectedInputs) { throw 'Manifest does not match selected paper' }
    $packageHash = (Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash.ToLowerInvariant()
    Copy-SanitizedFile $manifestPath (Join-Path $RunEvidenceRoot 'package-manifest.json') | Out-Null
    $overall.package = [ordered]@{
        id = [string]$manifest.package_id
        path = $PackageRel
        manifest_sha256 = $packageHash
        task_count = [int]$manifest.task_count
        test_input_count = [int]$manifest.test_input_count
        public_evaluation_caveat = 'Single test run. Compare under identical conditions only.'
    }

    for ($i = 0; $i -lt $plan.Count; $i++) {
        $item = $plan[$i]
        $modelSpec = $ModelSpecs | Where-Object { $_.Name -eq $item.model } | Select-Object -First 1
        Write-Host ("`n=== [" + ($i + 1) + "/" + $plan.Count + "] " + $item.model + ' / ' + $item.session_id + ' ===') -ForegroundColor Cyan
        $one = Invoke-OneModel $modelSpec $i ([string]$item.session_id) ([int]$item.candidate_port) ([int]$item.debug_port)
        $overall.results.Add($one)
        Write-JsonFile (Join-Path $RunEvidenceRoot 'summary.json') $overall 12
        Write-Host ('  result: submit=' + $one.candidate_submitted + ' score=' + $one.scoring_ok + ' destroy=' + $one.destroy_ok + ' residue=' + $one.residue_ok + ' cleanup=' + $one.cleanup_ok + ' ok=' + $one.ok) -ForegroundColor $(if ($one.ok) { 'Green' } else { 'Red' })
    }
}
catch {
    $overall.fatal_error = Protect-Text $_.Exception.Message
    Write-Host ('FATAL: ' + $overall.fatal_error) -ForegroundColor Red
}
finally {
    $overall.finished_at = (Get-Date).ToString('o')
    $overall.ok = [bool]($overall.results.Count -eq $plan.Count -and -not $overall.fatal_error)
    if ($overall.ok) {
        foreach ($one in $overall.results) { if (-not $one.ok) { $overall.ok = $false; break } }
    }
    try { Write-JsonFile (Join-Path $RunEvidenceRoot 'summary.json') $overall 12 } catch { Write-Host ('FATAL: could not write overall summary: ' + (Protect-Text $_.Exception.Message)) -ForegroundColor Red }
    Write-Host ("`nOVERALL ok=" + $overall.ok + ' evidence=' + $RunEvidenceRoot) -ForegroundColor $(if ($overall.ok) { 'Green' } else { 'Red' })
    Write-Output ($overall | ConvertTo-Json -Depth 12)
    if (-not $KeepEvidence) {
        try { Remove-OwnedTree $RunEvidenceRoot (Join-Path $ProjectDir 'reports\evidence') | Out-Null }
        catch {
            $overall.ok = $false
            Write-Host ('WARNING: evidence cleanup failed: ' + (Protect-Text $_.Exception.Message)) -ForegroundColor Yellow
        }
    }
}

if ($overall.ok) { exit 0 }
exit 1
