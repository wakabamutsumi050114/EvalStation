# Offline: stub replaces only the status bridge inside this test's own directory.
$ErrorActionPreference = 'Stop'
$box = Join-Path (Split-Path -Parent $PSScriptRoot) ('status test ' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $box | Out-Null
$helper = Join-Path $box '_candidate_status.ps1'
$bridge = Join-Path $box 'run-examctl.ps1'
try {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot '..\scripts\_candidate_status.ps1') -Destination $helper
    . $helper
    foreach ($case in @('warning','nonzero','malformed','wrong','destroyed','empty','notok')) {
        $payload = '{"ok":true,"status":"active","session_id":"es6-1111111111111111","sandbox_id":"stub"}'
        $exitCode = 0
        if ($case -eq 'nonzero') { $exitCode = 1 }
        if ($case -eq 'malformed') { $payload = '{' }
        if ($case -eq 'wrong') { $payload = $payload.Replace('es6-', 'abc-') }
        if ($case -eq 'destroyed') { $payload = $payload.Replace('active', 'destroyed') }
        if ($case -eq 'empty') { $payload = '' }
        if ($case -eq 'notok') { $payload = $payload.Replace('true','false') }
        $stub = "[Console]::Error.WriteLine('wsl.exe : wsl: localhost proxy NAT warning {diagnostic}')"+[Environment]::NewLine+"[Console]::Out.WriteLine('$payload')"+[Environment]::NewLine+"exit $exitCode"
        [System.IO.File]::WriteAllText($bridge, $stub)
        $caught = $null
        try { $st = Get-ExamCandidateStatus -SessionId 'es6-1111111111111111' }
        catch { $caught = $_.Exception.Message }
        if ($case -eq 'warning') {
            if ($caught -or $st.status -ne 'active') {throw "lost valid status: $caught"}
        } elseif (-not $caught -or $caught -notmatch '^STATUS_') { throw "did not reject $case" }
        Write-Output ('PASS ' + $case)
    }
}
finally {
    foreach ($path in @($helper, $bridge)) {
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path }
    }
    [System.IO.Directory]::Delete($box)
}
