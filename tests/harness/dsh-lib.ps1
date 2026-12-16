# dsh-lib.ps1 - call the installed DSH CLI (inside app.asar) and capture output.
#
# Dot-source it, then pass a real string array - no command-line quoting games:
#
#   . .\dsh-lib.ps1
#   Invoke-Dsh @('--profile','exam','--dump-config')
#   Invoke-Dsh @('--profile','exam','headless','list your tools')
#
# Two Windows constraints make the naive call fail:
#   1. The Electron executable is a GUI-subsystem binary: `&` does not wait and
#      gives no output. Use Start-Process -Wait with redirected streams.
#   2. Windows PowerShell 5.1 runs on .NET Framework, whose ProcessStartInfo has
#      no ArgumentList property, so the command line must be quoted by hand.

function Invoke-Dsh {
    param([Parameter(Mandatory = $true)][string[]]$DshArgs)

    $node = $env:DSH_NODE_EXECUTABLE
    if (-not $node) { throw 'Set DSH_NODE_EXECUTABLE before running the developer harness.' }
    $installDir = $env:DSH_INSTALL_DIR
    if (-not $installDir) { $installDir = Join-Path (Split-Path -Parent $node) 'resources\app.asar\dsh\node_modules\@deepseek-ai\dsh' }
    $bin = Join-Path $installDir 'lib\bin.js'
    $workspace = Split-Path -Parent $PSScriptRoot

    $quoted = foreach ($arg in $DshArgs) {
        if ($arg -match '[\s"]') { '"' + ($arg -replace '"', '\"') + '"' } else { $arg }
    }
    $argLine = '"' + $bin + '" ' + ($quoted -join ' ')

    $env:ELECTRON_RUN_AS_NODE = '1'
    $outFile = [System.IO.Path]::GetTempFileName()
    $errFile = [System.IO.Path]::GetTempFileName()
    try {
        $startInfo = New-Object System.Diagnostics.ProcessStartInfo
        $startInfo.FileName = $node
        $startInfo.Arguments = $argLine
        $startInfo.WorkingDirectory = $workspace
        $startInfo.UseShellExecute = $false
        $startInfo.RedirectStandardOutput = $true
        $startInfo.RedirectStandardError = $true
        # Environment variables of the parent (including ELECTRON_RUN_AS_NODE) are
        # inherited by default; we just set the code page friendly encoding below.
        $process = New-Object System.Diagnostics.Process
        $process.StartInfo = $startInfo
        # ProcessStartInfo has no direct stdout encoding knob in .NET Framework;
        # redirect to files instead, which avoids console code-page mangling.
        $startInfo.RedirectStandardOutput = $false
        $startInfo.RedirectStandardError = $false
        $startInfo.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden
        $launcher = Start-Process -FilePath $node -ArgumentList $argLine -WorkingDirectory $workspace `
            -Wait -NoNewWindow -PassThru -RedirectStandardOutput $outFile -RedirectStandardError $errFile
        [Console]::Out.Write([System.IO.File]::ReadAllText($outFile, [System.Text.Encoding]::UTF8))
        [Console]::Error.Write([System.IO.File]::ReadAllText($errFile, [System.Text.Encoding]::UTF8))
        return [pscustomobject]@{
            ExitCode = $launcher.ExitCode
            Stdout   = [System.IO.File]::ReadAllText($outFile, [System.Text.Encoding]::UTF8)
            Stderr   = [System.IO.File]::ReadAllText($errFile, [System.Text.Encoding]::UTF8)
        }
    }
    finally {
        Remove-Item $outFile, $errFile -ErrorAction SilentlyContinue
    }
}
