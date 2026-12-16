# exam-audit-mode.ps1 - turn command-level audit on/off safely (exam lifecycle helper).
#
# The exam policy ships with log_full_argv=false (do not persist candidate commands
# forever). A proctored exam needs the full command text so the proctor can classify
# network / host-path / privilege attempts. This helper flips it for the exam and
# restores the previous value afterwards.
#
#   powershell -File scripts\exam-audit-mode.ps1 -On      # before the exam
#   powershell -File scripts\exam-audit-mode.ps1 -Status  # show current value
#   powershell -File scripts\exam-audit-mode.ps1 -Off     # after the exam (restore)
param(
    [switch]$On,
    [switch]$Off,
    [switch]$Status
)

$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent $PSScriptRoot
$policy = Join-Path $proj 'config\exam-policy.json'
$stateFile = Join-Path $proj 'state\exam-audit-mode.json'
$utf8 = New-Object System.Text.UTF8Encoding($false)

if (-not (Test-Path -LiteralPath $policy)) { throw "policy not found: $policy" }
$json = Get-Content -LiteralPath $policy -Raw | ConvertFrom-Json
$current = [bool]$json.log_full_argv

function Set-LogFullArgv([bool]$value) {
    # Edit ONLY the boolean token; keep every other byte as-is. The old version
    # rewrote the whole file through ConvertTo-Json, which already mangled the
    # non-ASCII _comment once and reformatted the policy on every -On/-Off.
    $raw = [System.IO.File]::ReadAllText($policy, [System.Text.Encoding]::UTF8)
    $pattern = '("log_full_argv"\s*:\s*)(true|false)'
    $found = [regex]::Matches($raw, $pattern)
    if ($found.Count -ne 1) {
        throw ("expected exactly one log_full_argv key in " + $policy + ", found " + $found.Count)
    }
    $token = if ($value) { 'true' } else { 'false' }
    $newRaw = [regex]::Replace($raw, $pattern, ('${1}' + $token))
    [System.IO.File]::WriteAllText($policy, $newRaw, (New-Object System.Text.UTF8Encoding($false)))
    $check = [bool](([System.IO.File]::ReadAllText($policy, [System.Text.Encoding]::UTF8) | ConvertFrom-Json).log_full_argv)
    if ($check -ne $value) { throw 'policy write verification failed' }
}

if ($Status -or (-not $On -and -not $Off)) {
    Write-Host ("log_full_argv = " + $current)
    if (Test-Path -LiteralPath $stateFile) {
        $s = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
        Write-Host ("saved original = " + $s.original + "  (saved at " + $s.saved_at + ")")
    }
    exit 0
}

if ($On) {
    if (-not (Test-Path -LiteralPath $stateFile)) {
        $saved = [ordered]@{ original = $current; saved_at = (Get-Date).ToString('o') }
        [System.IO.File]::WriteAllText($stateFile, ($saved | ConvertTo-Json), $utf8)
    }
    Set-LogFullArgv $true
    Write-Host 'audit mode: ON  (full command text recorded; remember to run -Off after the exam)'
    exit 0
}

if ($Off) {
    $restore = $false
    if (Test-Path -LiteralPath $stateFile) {
        $s = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
        $restore = [bool]$s.original
    }
    Set-LogFullArgv $restore
    if (Test-Path -LiteralPath $stateFile) { Remove-Item -LiteralPath $stateFile -Force }
    Write-Host ("audit mode: OFF (restored log_full_argv=" + $restore + ")")
    exit 0
}
