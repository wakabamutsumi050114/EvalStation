# run-examctl.ps1 - Windows-side bridge to the trusted control plane.
# Forwards argv into WSL and preserves the JSON result. No host fallback.
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Args
)

$ErrorActionPreference = 'Continue'
. (Join-Path $PSScriptRoot '_wsl.ps1')
$distro = Resolve-ExamDistro
$project = Split-Path -Parent $PSScriptRoot
$wslPath = ConvertTo-WslPath $project

if (-not $Args -or $Args.Count -eq 0) {
    @{ ok = $false; error = @{ code = 'INVALID_REQUEST'; class = 'InvalidRequest'; message = 'no examctl command given'; detail = @{}; remedy = @('Run scripts/examctl.ps1 --help.'); exit_code = 7 } } |
        ConvertTo-Json -Depth 5 -Compress
    exit 7
}

$forward = @(foreach ($a in $Args) {
    if ($a -match '^[A-Za-z]:[\\/]' -or $a -match '^\\\\') { ConvertTo-WslPath $a }
    elseif ($a -match '^(packages|exchange|answers)[\\/]') { ConvertTo-WslPath (Join-Path $project $a) }
    else { $a }
})

$scriptPath = "$wslPath/scripts/examctl.sh"
$stdoutFile = [System.IO.Path]::GetTempFileName()
$stderrFile = [System.IO.Path]::GetTempFileName()
try {
    & wsl.exe -d $distro -- bash $scriptPath @forward 1> $stdoutFile 2> $stderrFile
    $code = [int]$LASTEXITCODE
    $stdout = [System.IO.File]::ReadAllText($stdoutFile)
    $stderr = [System.IO.File]::ReadAllText($stderrFile)
    [Console]::Out.Write($stdout)
    if ($stderr) { [Console]::Error.Write($stderr) }
    exit $code
}
finally {
    Remove-Item -LiteralPath $stdoutFile, $stderrFile -ErrorAction SilentlyContinue
}
