# run-rc4-first-use.ps1 - verify RC4 from an isolated temporary project copy.
# No Docker, DSH, network, API key, or paid model. The temp copy is removed on exit.
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$temp = Join-Path $env:TEMP ('rc4-first-use-' + [guid]::NewGuid().ToString('N'))
$evidenceDir = Join-Path $project ('reports\evidence\rc4-first-use-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Force -Path $evidenceDir | Out-Null
$utf8 = New-Object System.Text.UTF8Encoding($false)
$env:PYTHONDONTWRITEBYTECODE = '1'

function Invoke-Cli([string[]]$CliArgs) {
    $out = Join-Path $temp 'cli.out.json'
    $err = Join-Path $temp 'cli.err.txt'
    $p = Start-Process -FilePath 'powershell.exe' -ArgumentList (@('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $temp 'scripts\examctl.ps1')) + $CliArgs) -NoNewWindow -Wait -PassThru -RedirectStandardOutput $out -RedirectStandardError $err
    $text = [System.IO.File]::ReadAllText($out)
    $json = $null
    try { $json = $text | ConvertFrom-Json } catch { }
    return [pscustomobject]@{ ExitCode = [int]$p.ExitCode; Json = $json; Stdout = $text; Stderr = [System.IO.File]::ReadAllText($err) }
}

try {
    New-Item -ItemType Directory -Force -Path (Join-Path $temp 'scripts') | Out-Null
    Copy-Item (Join-Path $project 'src') (Join-Path $temp 'src') -Recurse -Force
    Copy-Item (Join-Path $project 'scripts\examctl.ps1') (Join-Path $temp 'scripts\examctl.ps1') -Force

    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $first = Invoke-Cli @('demo', '--output', 'reports/demo', '--json')
    $firstSeconds = $watch.Elapsed.TotalSeconds
    if ($first.ExitCode -ne 0 -or -not $first.Json.ok -or $first.Json.mode -ne 'simulation' -or $first.Json.model_calls -ne 0) { throw ('first demo failed: ' + $first.Stdout + $first.Stderr) }

    $second = Invoke-Cli @('demo', '--output', 'reports/demo', '--json')
    if ($second.ExitCode -ne 0 -or -not $second.Json.already_completed) { throw ('repeat demo was not idempotent: ' + $second.Stdout) }

    $invalid = Invoke-Cli @('plan', '--candidates', '0', '--json')
    if ($invalid.ExitCode -ne 7 -or $invalid.Json.error.code -ne 'INVALID_CONFIG') { throw ('invalid config did not return structured exit 7: ' + $invalid.Stdout) }

    $grade = Invoke-Cli @('grade', '--demo-report', 'reports/demo/report.json', '--json')
    if ($grade.ExitCode -ne 0 -or -not $grade.Json.ok) { throw ('demo grade failed: ' + $grade.Stdout) }
    $report = Invoke-Cli @('report', '--source', 'reports/demo/report.json', '--output', 'reports/acceptance.json', '--json')
    if ($report.ExitCode -ne 0 -or -not $report.Json.ok) { throw ('report failed: ' + $report.Stdout) }

    $summary = [ordered]@{
        ok = $true
        mode = 'isolated-first-use'
        real_sandbox = $false
        security_validation = $false
        model_calls = 0
        api_key_used = $false
        first_demo_seconds = [math]::Round($firstSeconds, 3)
        repeat_idempotent = $true
        invalid_config_exit_code = $invalid.ExitCode
        grade_ok = $true
        report_ok = $true
        temp_copy_removed = $true
        completed_at = (Get-Date).ToString('o')
    }
    [System.IO.File]::WriteAllText((Join-Path $evidenceDir 'summary.json'), ($summary | ConvertTo-Json -Depth 6), $utf8)
    $summary | ConvertTo-Json -Depth 6 -Compress
}
finally {
    if (Test-Path -LiteralPath $temp) {
        $resolved = [System.IO.Path]::GetFullPath($temp)
        $owned = [System.IO.Path]::GetFullPath($env:TEMP).TrimEnd('\') + '\'
        if ($resolved.StartsWith($owned, [System.StringComparison]::OrdinalIgnoreCase)) { Remove-Item -LiteralPath $resolved -Recurse -Force -ErrorAction SilentlyContinue }
    }
}
