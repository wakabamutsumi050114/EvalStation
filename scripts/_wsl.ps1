# _wsl.ps1 - shared WSL helpers. Dot-source it:  . (Join-Path $PSScriptRoot '_wsl.ps1')
#
# Why: the distro name is not stable across installs. `wsl --install -d Ubuntu-24.04`
# creates a distro literally named "Ubuntu-24.04", while the Microsoft Store
# "Ubuntu" package creates "Ubuntu" - and this machine has the latter. Every
# script that hard-codes one of the two names is broken on the other machine
# (that is exactly what happened with run-examctl.ps1 before this helper).
#
# Resolution order: explicit parameter -> $env:EXAM_WSL_DISTRO -> known names -> first distro.

function Resolve-ExamDistro {
    param([string]$Preferred)
    if ($Preferred) { return $Preferred }
    if ($env:EXAM_WSL_DISTRO) { return $env:EXAM_WSL_DISTRO }

    $names = @()
    try {
        # `wsl -l -q` emits UTF-16LE; PowerShell surfaces it with NUL bytes between chars.
        $names = @(
            & wsl.exe -l -q 2>$null |
                ForEach-Object { ($_ -replace "`0", '').Trim() } |
                Where-Object { $_ -and $_ -notmatch '^docker-desktop' }
        )
    }
    catch { }

    foreach ($candidate in @('Ubuntu-24.04', 'Ubuntu-22.04', 'Ubuntu')) {
        if ($names -contains $candidate) { return $candidate }
    }
    if ($names.Count -gt 0) { return $names[0] }
    return 'Ubuntu'
}

function ConvertTo-WslPath {
    param([Parameter(Mandatory = $true)][string]$WindowsPath)
    $full = [System.IO.Path]::GetFullPath($WindowsPath)
    $drive = $full.Substring(0, 1).ToLowerInvariant()
    $rest = $full.Substring(2) -replace '\\', '/'
    return "/mnt/$drive$rest"
}
