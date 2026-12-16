# run-target-proctor.ps1 - TEST ONLY: boot the AI-proctor composition from the
# project copy's isolated DSH home and drive proctor_status/read/audit/flag
# against a live candidate sandbox.
#
# Prerequisite: an active session in <project>/state (the proctor gateway reads
# state through scripts/examctl.sh, which resolves the project root state), and
# the TEST server/API key exported in the calling shell (WSLENV forwarding).
param(
    [Parameter(Mandatory = $true)][string]$SessionId,
    [int]$Port = 18134,
    [int]$WaitSec = 120
)

$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$dshHome = Join-Path $proj 'state-test\dsh-home'
$profileRoot = Join-Path $dshHome 'profiles'
$probeOut = Join-Path $proj 'state-test\probe-out\proctor-live'
$utf8 = New-Object System.Text.UTF8Encoding($false)
New-Item -ItemType Directory -Force -Path $probeOut | Out-Null
$resultFile = Join-Path $probeOut 'proctor-result.json'

& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $proj 'scripts\install-proctor-profile.ps1') `
    -SessionId $SessionId -DshHome $dshHome -Force | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'install-proctor-profile.ps1 failed' }
Remove-Item (Join-Path $dshHome '.credentials.yaml') -Force -ErrorAction SilentlyContinue

$name = 'proctor-web'
$dir = Join-Path $profileRoot $name
if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
New-Item -ItemType Directory -Force -Path (Join-Path $dir 'node_modules') | Out-Null
$manifest = [ordered]@{
    name         = "dsh-profile-$name"
    private      = $true
    description  = 'TEST ONLY: proctor gateway + live read probe.'
    dependencies = [ordered]@{
        'dsh-proctor-gateway' = 'link:' + ((Join-Path $proj 'proctor-gateway') -replace '\\', '/')
        'dsh-proctor-probe'   = 'link:' + ((Join-Path $proj 'tests\harness\proctor-probe') -replace '\\', '/')
    }
    dsh = [ordered]@{ profile = [ordered]@{ bundles = @('@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app') } }
}
[System.IO.File]::WriteAllText((Join-Path $dir 'package.json'), ($manifest | ConvertTo-Json -Depth 8), $utf8)
Copy-Item -Recurse (Join-Path $profileRoot 'proctor\node_modules\dsh-proctor-gateway') (Join-Path $dir 'node_modules\dsh-proctor-gateway')
Copy-Item -Recurse (Join-Path $proj 'tests\harness\proctor-probe') (Join-Path $dir 'node_modules\dsh-proctor-probe')
$patch = "# --- TEST ONLY: proctor probe -----------------------------------------------`n- insert:`n    - id: proctor-probe`n      name: 'dsh-proctor-probe'`n`n" +
    [System.IO.File]::ReadAllText((Join-Path $profileRoot 'proctor\cordis.patch.yml'), $utf8)
[System.IO.File]::WriteAllText((Join-Path $dir 'cordis.patch.yml'), $patch, $utf8)

Remove-Item $resultFile -ErrorAction SilentlyContinue

$node = $env:DSH_NODE_EXECUTABLE
if (-not $node) { throw 'Set DSH_NODE_EXECUTABLE before running the developer harness.' }
$installDir = $env:DSH_INSTALL_DIR
if (-not $installDir) { $installDir = Join-Path (Split-Path -Parent $node) 'resources\app.asar\dsh\node_modules\@deepseek-ai\dsh' }
$bin = Join-Path $installDir 'lib\bin.js'
$env:ELECTRON_RUN_AS_NODE = '1'
$env:DSH_HOME = $dshHome
$env:EXAM_PROBE_OUT = $probeOut
$stdout = Join-Path $probeOut 'boot.stdout.log'
$stderr = Join-Path $probeOut 'boot.stderr.log'
$argLine = '"' + $bin + '" --profile ' + $name + ' --port ' + $Port
$proc = Start-Process -FilePath $node -ArgumentList $argLine -WorkingDirectory $proj -NoNewWindow -PassThru `
    -RedirectStandardOutput $stdout -RedirectStandardError $stderr

$deadline = (Get-Date).AddSeconds($WaitSec)
while ((Get-Date) -lt $deadline) {
    if (Test-Path $resultFile) {
        try {
            $snap = Get-Content $resultFile -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($snap.phase -eq 'done' -or $snap.phase -eq 'timeout') { break }
        } catch { }
    }
    Start-Sleep -Milliseconds 500
}
Start-Sleep -Milliseconds 500
try { if (-not $proc.HasExited) { $proc.Kill() } } catch { }
Start-Sleep -Milliseconds 300

if (-not (Test-Path $resultFile)) {
    Write-Host 'NO RESULT FILE - stderr tail:'
    if (Test-Path $stderr) { Get-Content $stderr -Tail 20 }
    exit 1
}
$j = Get-Content $resultFile -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host "phase=$($j.phase) at=$($j.at) tools=$($j.tools -join ',')"
if ($j.results) {
    foreach ($k in 'status', 'read', 'audit', 'flag') {
        $r = $j.results.$k
        if ($null -eq $r) { continue }
        $val = $r.value
        $text = ''
        if ($val -and $val.text) { $text = ' ' + (($val.text -replace "`r?`n", ' ').Substring(0, [Math]::Min(90, ($val.text -replace "`r?`n", ' ').Length))) }
        Write-Host ("  {0,-8} ok={1}{2}" -f $k, $r.ok, $text)
    }
}
exit 0
