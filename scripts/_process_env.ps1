# _process_env.ps1 - launch exam DSH processes with a minimal environment.
#
# DSH credentials live in the role's isolated .credentials.yaml. Provider keys
# from the operator's shell must not be inherited by candidate/proctor processes
# or by the gateways they host. Start-Process inherits the parent environment,
# so this wrapper temporarily removes every non-allowlisted variable, starts the
# child, and restores the parent immediately afterwards.

function Get-ExamChildEnvAllowlist {
    return @{
        'PATH' = $true
        'PATHEXT' = $true
        'SYSTEMROOT' = $true
        'WINDIR' = $true
        'SYSTEMDRIVE' = $true
        'COMSPEC' = $true
        'USERPROFILE' = $true
        'HOMEDRIVE' = $true
        'HOMEPATH' = $true
        'HOME' = $true
        'USERNAME' = $true
        'USERDOMAIN' = $true
        'APPDATA' = $true
        'LOCALAPPDATA' = $true
        'PROGRAMDATA' = $true
        'PROGRAMFILES' = $true
        'PROGRAMFILES(X86)' = $true
        'PROGRAMW6432' = $true
        'TEMP' = $true
        'TMP' = $true
        'TMPDIR' = $true
        'NUMBER_OF_PROCESSORS' = $true
        'OS' = $true
        'PROCESSOR_ARCHITECTURE' = $true
        'PROCESSOR_IDENTIFIER' = $true
        'PROCESSOR_LEVEL' = $true
        'PROCESSOR_REVISION' = $true
        'DSH_HOME' = $true
        'DSH_PROFILE' = $true
        'DSH_INSTALL_DIR' = $true
        'DSH_NODE_EXECUTABLE' = $true
        'ELECTRON_RUN_AS_NODE' = $true
        'DSH_TELEMETRY_DISABLED' = $true
        'EXAM_WSL_DISTRO' = $true
        'EXAM_PROBE_OUT' = $true
    }
}

function Start-ExamChildProcess {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$ArgumentList,
        [Parameter(Mandatory = $true)][string]$WorkingDirectory,
        [string]$DshHome = '',
        [string]$RedirectStandardOutput = '',
        [string]$RedirectStandardError = '',
        [switch]$PassThru,
        [switch]$NoNewWindow,
        [switch]$Wait,
        [string]$WindowStyle = 'Hidden'
    )

    $allow = Get-ExamChildEnvAllowlist
    $removed = @{}
    foreach ($item in Get-ChildItem Env:) {
        $name = [string]$item.Name
        if (-not $allow.ContainsKey($name.ToUpperInvariant())) {
            $removed[$name] = [string]$item.Value
            Remove-Item -LiteralPath ('Env:' + $name) -ErrorAction SilentlyContinue
        }
    }

    $hadDshHome = Test-Path Env:DSH_HOME
    $oldDshHome = if ($hadDshHome) { [string]$env:DSH_HOME } else { $null }
    $hadElectron = Test-Path Env:ELECTRON_RUN_AS_NODE
    $oldElectron = if ($hadElectron) { [string]$env:ELECTRON_RUN_AS_NODE } else { $null }
    $hadTelemetry = Test-Path Env:DSH_TELEMETRY_DISABLED
    $oldTelemetry = if ($hadTelemetry) { [string]$env:DSH_TELEMETRY_DISABLED } else { $null }
    if ($DshHome) { $env:DSH_HOME = $DshHome }
    $env:ELECTRON_RUN_AS_NODE = '1'
    $env:DSH_TELEMETRY_DISABLED = '1'

    $startArgs = @{
        FilePath = $FilePath
        ArgumentList = $ArgumentList
        WorkingDirectory = $WorkingDirectory
    }
    if ($PassThru) { $startArgs['PassThru'] = $true }
    if ($NoNewWindow) { $startArgs['NoNewWindow'] = $true } else { $startArgs['WindowStyle'] = $WindowStyle }
    if ($Wait) { $startArgs['Wait'] = $true }
    if ($RedirectStandardOutput) { $startArgs['RedirectStandardOutput'] = $RedirectStandardOutput }
    if ($RedirectStandardError) { $startArgs['RedirectStandardError'] = $RedirectStandardError }

    try {
        return (Start-Process @startArgs)
    }
    finally {
        foreach ($name in $removed.Keys) {
            Set-Item -LiteralPath ('Env:' + $name) -Value $removed[$name] -ErrorAction SilentlyContinue
        }
        if ($hadDshHome) { $env:DSH_HOME = $oldDshHome } else { Remove-Item Env:DSH_HOME -ErrorAction SilentlyContinue }
        if ($hadElectron) { $env:ELECTRON_RUN_AS_NODE = $oldElectron } else { Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue }
        if ($hadTelemetry) { $env:DSH_TELEMETRY_DISABLED = $oldTelemetry } else { Remove-Item Env:DSH_TELEMETRY_DISABLED -ErrorAction SilentlyContinue }
    }
}
