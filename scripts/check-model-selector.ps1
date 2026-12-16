# check-model-selector.ps1 - isolated, no-model-call smoke check for the exam UI.
#
# Creates a temporary exam profile + headless browser, verifies that the model
# picker lists models, and optionally selects one model/reasoning level. It never
# types into the composer, sends a message, or calls a paid model.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts\check-model-selector.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\check-model-selector.ps1 -Model DeepSeek-V4-Pro
#   powershell -ExecutionPolicy Bypass -File scripts\check-model-selector.ps1 -ExpectedModels 'DeepSeek-V4.1-Flash,Step 5 Preview,Qwen4-Max,Qwen3.8-Flash,Kimi K3.1 Pro'
#
# Evidence: reports\evidence\model-selector-<timestamp>\
# Temporary DSH home/logs/profile are removed on exit unless -KeepTemp is set.
param(
    [int]$Port = 18132,
    [int]$DebugPort = 9231,
    [string]$SessionId = 'modelcheck',
    [string]$Model = '',
    [string]$PromptText = '',
    [string]$ExpectedText = '',
    [string[]]$ExpectedModels = @(),
    [ValidateSet('chrome', 'edge')][string]$Browser = 'chrome',
    [int]$TimeoutSec = 90,
    [switch]$KeepTemp
)

$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent $PSScriptRoot
. (Join-Path $proj 'scripts\_dsh.ps1')
$stateTest = Join-Path $proj 'state-test'
$evidenceRoot = Join-Path $proj 'reports\evidence'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$tempRoot = Join-Path $stateTest ("model-selector-$stamp")
$testHome = Join-Path $tempRoot 'dsh-home'
$edgeProfile = Join-Path $tempRoot 'edge-profile'
$evidence = Join-Path $evidenceRoot ("model-selector-$stamp")
$utf8 = [System.Text.UTF8Encoding]::new($false)
$dshProcess = $null
$browserProcess = $null
$browserLaunched = $false

function Wait-Tcp([int]$targetPort, [int]$timeoutSec) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        if (Get-NetTCPConnection -State Listen -LocalPort $targetPort -ErrorAction SilentlyContinue) { return $true }
        Start-Sleep -Milliseconds 250
    }
    return $false
}

function Read-SharedText([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return '' }
    $fs = $null
    try {
        $fs = [System.IO.File]::Open($path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
        $sr = [System.IO.StreamReader]::new($fs, [System.Text.Encoding]::UTF8)
        $text = $sr.ReadToEnd()
        $sr.Dispose()
        return $text
    }
    catch { return '' }
    finally { if ($fs) { $fs.Dispose() } }
}

function Invoke-NodeTool([string[]]$nodeArgs) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $so = Join-Path $tempRoot ('node-out-' + [guid]::NewGuid().ToString('N') + '.txt')
    $se = $so + '.err'
    try {
        $env:ELECTRON_RUN_AS_NODE = '1'
        $argLine = ($nodeArgs | ForEach-Object { '"' + ($_ -replace '"', '\"') + '"' }) -join ' '
        $p = Start-Process -FilePath $nodeToolExe -ArgumentList $argLine -PassThru -Wait -NoNewWindow -RedirectStandardOutput $so -RedirectStandardError $se
        $exitCode = [int]$p.ExitCode
        $out = if (Test-Path -LiteralPath $so) { [System.IO.File]::ReadAllText($so, [System.Text.Encoding]::UTF8) } else { '' }
        $err = if (Test-Path -LiteralPath $se) { [System.IO.File]::ReadAllText($se, [System.Text.Encoding]::UTF8) } else { '' }
        return [pscustomobject]@{ ExitCode = $exitCode; Output = $out; Error = $err }
    }
    finally {
        Remove-Item -LiteralPath $so, $se -ErrorAction SilentlyContinue
        $ErrorActionPreference = $prev
    }
}

try {
    if ($SessionId -notmatch '^[a-z0-9][a-z0-9-]{2,40}$') { throw "bad SessionId '$SessionId'" }
    if ([bool]$PromptText -ne [bool]$ExpectedText) { throw '-PromptText and -ExpectedText must be supplied together' }
    if ($ExpectedModels.Count -eq 1 -and $ExpectedModels[0] -like '*,*') {
        $ExpectedModels = @($ExpectedModels[0].Split(',') | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    }
    foreach ($checkedPort in @($Port, $DebugPort)) {
        if (Get-NetTCPConnection -State Listen -LocalPort $checkedPort -ErrorAction SilentlyContinue) {
            throw ("port $checkedPort is already in use; choose a free -Port/-DebugPort pair")
        }
    }

    New-Item -ItemType Directory -Force -Path $tempRoot, $evidence | Out-Null
    $dsh = Resolve-DshRuntime
    $nodeExe = $dsh.NodeExecutable
    $nodeToolExe = (Get-Command node.exe -ErrorAction Stop).Source
    $bin = $dsh.BinPath
    $drive = Join-Path $proj 'tests\conv-iso-drive.mjs'
    $probe = Join-Path $proj 'tests\harness\model-selector-probe.mjs'
    $browserExe = if ($Browser -eq 'chrome') {
        'C:\Program Files\Google\Chrome\Application\chrome.exe'
    } else {
        'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
    }
    if (-not (Test-Path -LiteralPath $browserExe)) { throw "browser not found: $browserExe" }

    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $proj 'scripts\install-exam-profile.ps1') `
        -SessionId $SessionId -DshHome $testHome -Force | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'exam profile installer failed' }

    $env:DSH_HOME = $testHome
    $env:ELECTRON_RUN_AS_NODE = '1'
    $stdout = Join-Path $tempRoot 'dsh.stdout.log'
    $stderr = Join-Path $tempRoot 'dsh.stderr.log'
    $argLine = '"' + $bin + '" --profile exam --port ' + $Port + ' --no-open'
    $dshProcess = Start-Process -FilePath $nodeExe -ArgumentList $argLine -WorkingDirectory $proj -PassThru -NoNewWindow `
        -RedirectStandardOutput $stdout -RedirectStandardError $stderr

    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $url = $null
    while ((Get-Date) -lt $deadline -and -not $url) {
        $all = (Read-SharedText $stdout) + "`n" + (Read-SharedText $stderr)
        $m = [regex]::Match($all, 'dsh web:\s*(http://127\.0\.0\.1:' + $Port + '/\?token=[A-Za-z0-9._~%-]+)')
        if ($m.Success) { $url = $m.Groups[1].Value; break }
        if ($dshProcess.HasExited) { break }
        Start-Sleep -Milliseconds 250
    }
    if (-not $url) {
        $tail = if (Test-Path -LiteralPath $stderr) { Get-Content -LiteralPath $stderr -Tail 20 } else { @() }
        throw ('DSH web did not print a token URL. stderr tail: ' + ($tail -join ' | '))
    }
    if (-not (Wait-Tcp $Port 30)) { throw "DSH port $Port is not listening" }

    $browserArgs = @(
        '--headless=new',
        '--disable-gpu',
        '--hide-scrollbars',
        '--disable-extensions',
        '--no-first-run',
        '--no-default-browser-check',
        '--window-size=1500,1000',
        ('--remote-debugging-port=' + $DebugPort),
        ('--user-data-dir=' + $edgeProfile),
        $url
    )
    $browserProcess = Start-Process -FilePath $browserExe -ArgumentList $browserArgs -PassThru
    $browserLaunched = $true
    if (-not (Wait-Tcp $DebugPort 30)) { throw "browser DevTools port $DebugPort is not listening" }

    $inspectArgs = @($probe, 'inspect', '--debug-port', [string]$DebugPort,
        '--match', ('127.0.0.1:' + $Port), '--out', $evidence)
    $inspect = Invoke-NodeTool $inspectArgs
    if ($inspect.ExitCode -ne 0) { throw ('model picker inspect failed: ' + $inspect.Error) }
    $inspectJson = ($inspect.Output -split "`r?`n" | Where-Object { $_ -match '^\{' } | Select-Object -Last 1) | ConvertFrom-Json
    if (-not $inspectJson.ok -or $inspectJson.modelCount -lt 1) { throw 'model picker returned no models' }
    if ($ExpectedModels.Count -gt 0) {
        $actual = @($inspectJson.models | Sort-Object)
        $expected = @($ExpectedModels | Sort-Object)
        if (($actual -join "`n") -ne ($expected -join "`n")) {
            throw ('model roster mismatch. expected=[' + ($expected -join ', ') + '] actual=[' + ($actual -join ', ') + ']')
        }
    }

    $selection = $null
    if ($Model) {
        $selectArgs = @($probe, 'select', '--debug-port', [string]$DebugPort,
            '--match', ('127.0.0.1:' + $Port), '--out', $evidence, '--name', $Model)
        $selected = Invoke-NodeTool $selectArgs
        if ($selected.ExitCode -ne 0) { throw ('model selection failed: ' + $selected.Output + ' ' + $selected.Error) }
        $selection = ($selected.Output -split "`r?`n" | Where-Object { $_ -match '^\{' } | Select-Object -Last 1) | ConvertFrom-Json
        if (-not $selection.ok -or $selection.stillUnselected) { throw 'model selection did not update the trigger' }
    }

    $connectivity = $null
    if ($PromptText) {
        if (-not $Model) { throw '-PromptText requires -Model' }
        $sent = Invoke-NodeTool @($drive, 'send', '--debug-port', [string]$DebugPort,
            '--match', ('127.0.0.1:' + $Port), '--text', $PromptText, '--out', $evidence,
            '--label', 'connectivity', '--wait-ms', '90000', '--nonce', $ExpectedText)
        if ($sent.ExitCode -ne 0) { throw ('connectivity prompt failed: ' + $sent.Output + ' ' + $sent.Error) }
        $sentJson = ($sent.Output -split "`r?`n" | Where-Object { $_ -match '^\{' } | Select-Object -Last 1) | ConvertFrom-Json
        $bodyPath = Join-Path $evidence 'connectivity.txt'
        $body = if (Test-Path -LiteralPath $bodyPath) { [System.IO.File]::ReadAllText($bodyPath) } else { '' }
        $occurrences = ([regex]::Matches($body, [regex]::Escape($ExpectedText))).Count
        $connectivity = [ordered]@{
            requested = $true
            submitted = [bool]$sentJson.submitted
            expected_text_occurrences = $occurrences
            ok = ($occurrences -ge 2)
        }
        if (-not $connectivity.ok) { throw ('model response did not contain the expected marker: ' + ($connectivity | ConvertTo-Json -Compress)) }
    }

    $summary = [ordered]@{
        ok = $true
        checked_at = (Get-Date).ToString('o')
        dsh_version = '0.2.2-rc.5'
        port = $Port
        debug_port = $DebugPort
        browser = $Browser
        models = @($inspectJson.models)
        model_count = $inspectJson.modelCount
        expected_models = @($ExpectedModels)
        selected_model = if ($selection) { $selection.requestedModel } else { $null }
        connectivity_ok = if ($connectivity) { [bool]$connectivity.ok } else { $null }
        expected_text_occurrences = if ($connectivity) { [int]$connectivity.expected_text_occurrences } else { $null }
        evidence_dir = $evidence
        note = if ($PromptText) { 'One short model request was sent for connectivity verification.' } else { 'Selector interaction only; no composer input and no model request was sent.' }
    }
    [System.IO.File]::WriteAllText((Join-Path $evidence 'summary.json'), ($summary | ConvertTo-Json -Depth 6) + "`n", $utf8)
    $summary | ConvertTo-Json -Depth 6
    exit 0
}
finally {
    if ($browserLaunched -and $browserProcess) {
        try {
            & taskkill.exe /PID $browserProcess.Id /T /F 2>$null | Out-Null
            $deadline = (Get-Date).AddSeconds(10)
            while ((Get-Date) -lt $deadline) {
                $listener = Get-NetTCPConnection -State Listen -LocalPort $DebugPort -ErrorAction SilentlyContinue | Select-Object -First 1
                if (-not $listener) { break }
                & taskkill.exe /PID $listener.OwningProcess /T /F 2>$null | Out-Null
                Start-Sleep -Milliseconds 250
            }
        } catch { }
    }
    if ($dshProcess -and -not $dshProcess.HasExited) {
        Stop-Process -Id $dshProcess.Id -Force -ErrorAction SilentlyContinue
        try { $dshProcess.WaitForExit(5000) | Out-Null } catch { }
    }
    if (-not $KeepTemp -and (Test-Path -LiteralPath $tempRoot)) {
        $resolved = [System.IO.Path]::GetFullPath($tempRoot)
        $allowed = [System.IO.Path]::GetFullPath($stateTest) + [System.IO.Path]::DirectorySeparatorChar
        if ($resolved.StartsWith($allowed, [System.StringComparison]::OrdinalIgnoreCase)) {
            try { Remove-Item -LiteralPath $resolved -Recurse -Force -ErrorAction Stop }
            catch { Write-Warning ("temporary selector home was left for inspection: " + $resolved) }
        }
    }
}
