# Keep native standard error separate. WSL can warn about localhost/NAT on success.
function Get-ExamCandidateStatus {
    param([Parameter(Mandatory=$true)][ValidatePattern('^[a-z0-9][a-z0-9-]{2,40}$')][string]$SessionId)
    $bridge = Join-Path $PSScriptRoot 'run-examctl.ps1'
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = Join-Path $PSHOME 'powershell.exe'
    if (-not (Test-Path -LiteralPath $info.FileName)) { $info.FileName = 'powershell.exe' }
    $info.Arguments = '-NoProfile -NonInteractive -File "' + $bridge + '" status --session ' + $SessionId + ' --no-metrics'
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $info
    try {
        if (-not $proc.Start()) { throw 'STATUS_PROCESS_FAILED' }
        $json = $proc.StandardOutput.ReadToEndAsync()
        $diagnostic = $proc.StandardError.ReadToEndAsync()
        if (-not $proc.WaitForExit(60000)) {
            $proc.Kill()
            throw 'STATUS_TIMEOUT'
        }
        if ($proc.ExitCode -ne 0) { throw ('STATUS_COMMAND_FAILED: ' + $proc.ExitCode) }
        try { $result = $json.GetAwaiter().GetResult() | ConvertFrom-Json -ErrorAction Stop }
        catch { throw 'STATUS_INVALID_JSON' }
        if ($result -isnot [pscustomobject] -or $result.ok -isnot [bool] -or -not $result.ok -or
            $result.session_id -cne $SessionId -or $result.status -cne 'active' -or
            [string]::IsNullOrWhiteSpace($result.sandbox_id) -or $result.destroyed_at) {
            throw 'STATUS_NOT_ACTIVE_OR_MISMATCH'
        }
        return $result
    }
    finally { $proc.Dispose() }
}
