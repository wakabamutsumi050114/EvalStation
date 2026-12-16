# run-console.ps1 - one-click launcher for the exam sandbox operator console.
#
#   powershell -File run-console.ps1              # start (if needed) + open browser
#   powershell -File run-console.ps1 -Foreground  # run attached, logs in this window
#   powershell -File run-console.ps1 -Stop        # stop the background console
#   powershell -File run-console.ps1 -Port 18124  # override the console port
#
# The console itself runs inside WSL2 and binds 127.0.0.1:18124 only; WSL2's
# localhostForwarding makes it reachable from this Windows session.
param(
    [int]$Port = 0,
    [switch]$Foreground,
    [switch]$Stop
)

$ErrorActionPreference = 'Stop'
# Distro name differs per install (see scripts/_wsl.ps1).
. (Join-Path $PSScriptRoot '_wsl.ps1')
$distro = Resolve-ExamDistro

$project = Split-Path -Parent $PSScriptRoot
$wslProject = ConvertTo-WslPath $project

if ($Port -le 0) {
    $Port = if ($env:EXAM_CONSOLE_PORT) { [int]$env:EXAM_CONSOLE_PORT } else { 18124 }
}

function Test-LocalPort([int]$PortNumber) {
    $client = New-Object Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect('127.0.0.1', $PortNumber, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne(400)) {
            $client.EndConnect($iar)
            return $true
        }
        return $false
    }
    catch { return $false }
    finally { $client.Close() }
}

if ($Stop) {
    & wsl.exe -d $distro -- bash "$wslProject/scripts/start-console.sh" --stop
    exit $LASTEXITCODE
}

if (-not $Foreground) {
    if (-not (Test-LocalPort $Port)) {
        Write-Host "starting exam-console on 127.0.0.1:$Port (WSL: $distro)..."
        & wsl.exe -d $distro -- bash "$wslProject/scripts/start-console.sh" --daemon --port $Port
        if ($LASTEXITCODE -ne 0) {
            Write-Host "exam-console failed to start. Run with -Foreground to see the log." -ForegroundColor Red
            exit $LASTEXITCODE
        }
    }
    else {
        Write-Host "exam-console already running on 127.0.0.1:$Port"
    }

    if (-not (Test-LocalPort $Port)) {
        Write-Host "port $Port is still closed; aborting" -ForegroundColor Red
        exit 1
    }
    $url = "http://127.0.0.1:$Port/"
    Write-Host "opening $url"
    Start-Process $url
    Write-Host "stop it with: powershell -File `"$PSCommandPath`" -Stop"
    exit 0
}

# Foreground mode: the console logs stay in this window.
Write-Host "exam-console foreground on http://127.0.0.1:$Port (Ctrl-C to stop)"
& wsl.exe -d $distro -- bash "$wslProject/scripts/start-console.sh" --port $Port
exit $LASTEXITCODE
