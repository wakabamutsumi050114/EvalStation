# run-target-submit.ps1 - TEST ONLY: boot a real DSH process on the project copy's
# isolated home and let it finish a candidate flow through the exam gateway:
# exam_write -> exam_read -> exam_status -> exam_submit (export answers).
#
# Prerequisite: a sandbox created with scripts/target/examctl-test.sh
#   bash scripts/target/examctl-test.sh create --session <id>
#   bash scripts/target/examctl-test.sh import --session <id> --package packages/demo-task-2026
#
# No model call, so no credentials are needed. This measures the tool execution
# path (not a conversational agent); see MIGRATION.md for that distinction.
param(
    [Parameter(Mandatory = $true)][string]$SessionId,
    [int]$Port = 18133,
    [int]$WaitSec = 120
)

$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$dshHome = Join-Path $proj 'state-test\dsh-home'
$profileRoot = Join-Path $dshHome 'profiles'
$probeOut = Join-Path $proj 'state-test\probe-out\submit'
$utf8 = New-Object System.Text.UTF8Encoding($false)
New-Item -ItemType Directory -Force -Path $probeOut | Out-Null
$resultFile = Join-Path $probeOut 'submit-result.json'

# profile with the real gateway bound to this session
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $proj 'scripts\install-exam-profile.ps1') `
    -SessionId $SessionId -DshHome $dshHome -Force | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'install-exam-profile.ps1 failed' }
Remove-Item (Join-Path $dshHome '.credentials.yaml') -Force -ErrorAction SilentlyContinue

$name = 'exam-submit'
$dir = Join-Path $profileRoot $name
if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
New-Item -ItemType Directory -Force -Path (Join-Path $dir 'node_modules') | Out-Null
$manifest = [ordered]@{
    name         = "dsh-profile-$name"
    private      = $true
    description  = 'TEST ONLY: real gateway execution + submit probe.'
    dependencies = [ordered]@{
        'dsh-exam-gateway' = 'link:' + ((Join-Path $proj 'exam-gateway') -replace '\\', '/')
        'dsh-submit-probe' = 'link:' + ((Join-Path $proj 'tests\harness\submit-probe') -replace '\\', '/')
    }
    dsh = [ordered]@{ profile = [ordered]@{ bundles = @('@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app') } }
}
[System.IO.File]::WriteAllText((Join-Path $dir 'package.json'), ($manifest | ConvertTo-Json -Depth 8), $utf8)
Copy-Item -Recurse (Join-Path $profileRoot 'exam\node_modules\dsh-exam-gateway') (Join-Path $dir 'node_modules\dsh-exam-gateway')
Copy-Item -Recurse (Join-Path $proj 'tests\harness\submit-probe') (Join-Path $dir 'node_modules\dsh-submit-probe')
$patch = "# --- TEST ONLY: submit probe ------------------------------------------------`n- insert:`n    - id: submit-probe`n      name: 'dsh-submit-probe'`n`n" +
    [System.IO.File]::ReadAllText((Join-Path $profileRoot 'exam\cordis.patch.yml'), $utf8)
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
    foreach ($k in 'write', 'read', 'status_before', 'submit', 'status_after') {
        $r = $j.results.$k
        if ($null -eq $r) { continue }
        $ok = $r.ok
        $extra = ''
        if ($r.value -and $r.value.answer_dir) { $extra = " answer_dir=$($r.value.answer_dir)" }
        if ($r.value -and $r.value.exported -ne $null) { $extra = " exported=$($r.value.exported) files=$($r.value.file_count)" }
        Write-Host ("  {0,-14} ok={1}{2}" -f $k, $ok, $extra)
    }
}
exit 0
