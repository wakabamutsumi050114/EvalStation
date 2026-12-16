# _dsh.ps1 - resolve the running DSH installation without personal absolute paths.
# Resolution order: explicit env -> running Desktop process -> dsh on PATH -> error.
function Resolve-DshRuntime {
    $node = $env:DSH_NODE_EXECUTABLE
    $install = $env:DSH_INSTALL_DIR

    if (-not $node) {
        $processes = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
            $_.ProcessName -match 'DeepSeek.*Harness|dsh' -and $_.Path
        } | Select-Object -First 3)
        foreach ($process in $processes) {
            $candidate = $process.Path
            $asar = [regex]::Match($candidate, '^(.*)[\\/]resources[\\/]app\.asar[\\/]')
            if ($asar.Success) {
                $node = $candidate
                if (-not $install) { $install = Join-Path $asar.Groups[1].Value 'resources\app.asar\dsh\node_modules\@deepseek-ai\dsh' }
                break
            }
        }
    }

    if (-not $node) {
        $command = Get-Command dsh -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($command) {
            $install = $command.Source
            $node = $command.Source
        }
    }

    if (-not $node -or -not $install) {
        throw 'DSH runtime not found. Launch from DSH, or set DSH_NODE_EXECUTABLE and DSH_INSTALL_DIR.'
    }
    $bin = Join-Path $install 'lib\bin.js'
    return [pscustomobject]@{
        NodeExecutable = $node
        InstallDir = $install
        BinPath = $bin
    }
}
