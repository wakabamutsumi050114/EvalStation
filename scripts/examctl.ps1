# examctl.ps1 - unified Windows entry point.
#
# Product commands (doctor/setup/demo/plan/run/status/recover/grade/report/stop/watch)
# run with the local Python interpreter. Legacy sandbox commands are forwarded to
# the existing WSL bridge unchanged.
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Args
)

$ErrorActionPreference = 'Continue'
$project = Split-Path -Parent $PSScriptRoot
$product = @('doctor', 'setup', 'demo', 'plan', 'run', 'status', 'recover', 'grade', 'report', 'stop', 'watch')
$command = ''
$valueFlags = @('--project', '--state-dir', '--answers-dir', '--config')
for ($i = 0; $i -lt $Args.Count; $i++) {
    $item = $Args[$i]
    if ($valueFlags -contains $item) { $i++; continue }
    if ($item -and -not $item.StartsWith('-')) { $command = $item; break }
}

if (-not $Args -or $Args.Count -eq 0 -or $command -eq '' -or $product -contains $command) {
    $python = Get-Command python.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $python) {
        @{ ok = $false; error = @{ code = 'DEPENDENCY_MISSING'; message = 'python.exe not found'; remedy = @('Install Python 3.11+ and rerun examctl doctor.'); exit_code = 15 } } |
            ConvertTo-Json -Depth 5 -Compress
        exit 15
    }
    $previous = $env:PYTHONPATH
    try {
        $env:PYTHONPATH = (Join-Path $project 'src') + $(if ($previous) { ';' + $previous } else { '' })
        & $python.Source -m examctl @Args
        exit $LASTEXITCODE
    }
    finally {
        $env:PYTHONPATH = $previous
    }
}

& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'run-examctl.ps1') @Args
exit $LASTEXITCODE
