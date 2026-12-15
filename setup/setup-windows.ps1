# Sets up WSL (Ubuntu) if needed, then runs setup.sh inside it.
$ErrorActionPreference = "Stop"
$Project = Split-Path -Parent $PSScriptRoot

function Get-UbuntuDistro {
    $list = (wsl.exe -l -q 2>$null) -replace "`0", "" | Where-Object { $_ -match "\S" }
    return ($list | Where-Object { $_ -match "^Ubuntu" } | Select-Object -First 1)
}

if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    Write-Host "WSL isn't available on this Windows version." -ForegroundColor Red
    exit 1
}

$distro = Get-UbuntuDistro
if (-not $distro) {
    Write-Host "Installing Ubuntu for WSL. Windows may ask for admin rights and a restart." -ForegroundColor Cyan
    Start-Process wsl.exe -ArgumentList "--install -d Ubuntu-24.04" -Verb RunAs -Wait
    Write-Host ""
    Write-Host "When Ubuntu finishes (restart if asked, then open 'Ubuntu' from the Start menu once"
    Write-Host "to pick a username/password), run Setup.bat again." -ForegroundColor Yellow
    exit 0
}

$distro = $distro.Trim()
Set-Content -Path (Join-Path $Project "wsl-distro.txt") -Value $distro -Encoding ascii
Write-Host "Using WSL distro: $distro" -ForegroundColor Cyan
$wslProject = (wsl.exe -d $distro -- wslpath -a "$Project").Trim()
wsl.exe -d $distro -- bash "$wslProject/setup/setup.sh"
