$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_wsl.ps1')
$distro = Resolve-ExamDistro
$project = ConvertTo-WslPath (Split-Path -Parent $PSScriptRoot)
& wsl.exe -d $distro -- bash "$project/scripts/start-server.sh"
exit $LASTEXITCODE
