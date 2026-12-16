# Sets up WSL (Ubuntu) if needed, then runs setup.sh inside it.
# Safe to run again: after a restart it carries on where it stopped.
$ErrorActionPreference = "Stop"
$Project = Split-Path -Parent $PSScriptRoot
$Log = Join-Path $env:TEMP "djtool-wsl-install.log"
$env:WSL_UTF8 = "1"          # newer wsl.exe: plain text instead of UTF-16

function Get-UbuntuDistro {
    # wsl.exe prints its help text (and fails) while the Windows feature is off
    $ErrorActionPreference = "Continue"
    $list = (wsl.exe -l -q 2>$null) -replace "`0", "" | Where-Object { $_ -match "\S" }
    if ($LASTEXITCODE -ne 0) { return $null }
    return ($list | Where-Object { $_ -match "^Ubuntu" } | Select-Object -First 1)
}

function Test-WslFeatures {
    $names = "Microsoft-Windows-Subsystem-Linux", "VirtualMachinePlatform"
    foreach ($n in $names) {
        $f = Get-CimInstance Win32_OptionalFeature -Filter "Name='$n'"
        if (-not $f -or $f.InstallState -ne 1) { return $false }
    }
    return $true
}

if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    Write-Host "WSL isn't available on this Windows version." -ForegroundColor Red
    exit 1
}

$distro = Get-UbuntuDistro
if (-not $distro -and (Test-WslFeatures)) {
    # WSL itself is already on (for example after the restart): no admin rights needed
    Write-Host "Installing Ubuntu" -ForegroundColor Cyan
    wsl.exe --install -d Ubuntu --no-launch
    $distro = Get-UbuntuDistro
}
if (-not $distro) {
    Write-Host "Installing Ubuntu for WSL. Click Yes when Windows asks for admin rights." -ForegroundColor Cyan
    # "Ubuntu" is the one name every WSL version knows. --no-launch: no username/password needed.
    $install = "`$env:WSL_UTF8='1'; wsl.exe --install -d Ubuntu --no-launch *>&1 | Out-File -Encoding utf8 '$Log'; exit `$LASTEXITCODE"
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($install))
    try {
        $p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -WindowStyle Hidden `
            -ArgumentList "-NoProfile -ExecutionPolicy Bypass -EncodedCommand $encoded"
    } catch {
        Write-Host "Admin rights were not given, so WSL wasn't installed. Run Setup.bat again and click Yes." -ForegroundColor Red
        exit 1
    }
    if (Test-Path $Log) { (Get-Content $Log -Raw) -replace "`0", "" | Write-Host }

    $distro = Get-UbuntuDistro
    if (-not $distro) {
        if ($p.ExitCode -ne 0 -and -not (Test-WslFeatures)) {
            Write-Host "WSL install stopped with code $($p.ExitCode). Log: $Log" -ForegroundColor Yellow
        }
        Write-Host "Restart Windows, then run Setup.bat again to finish." -ForegroundColor Yellow
        exit 3010            # Windows' standard code for "restart needed"
    }
}

$distro = $distro.Trim()
Set-Content -Path (Join-Path $Project "wsl-distro.txt") -Value $distro -Encoding ascii
Write-Host "Using WSL distro: $distro" -ForegroundColor Cyan

# System packages go in as root, so nobody has to type a Linux password
$wslProject = (wsl.exe -d $distro -u root -- wslpath -a ($Project -replace "\\", "/")).Trim()
if ($LASTEXITCODE -ne 0 -or -not $wslProject) {
    Write-Host "Ubuntu is installed but didn't start. Restart Windows, then run Setup.bat again." -ForegroundColor Yellow
    exit 3010
}
wsl.exe -d $distro -u root -- bash "$wslProject/setup/setup.sh" --system
if ("$(wsl.exe -d $distro -- id -u)".Trim() -eq "0") {
    wsl.exe --terminate $distro | Out-Null  # picks up the default user --system just made
}
wsl.exe -d $distro -- bash "$wslProject/setup/setup.sh" --user
$code = $LASTEXITCODE

$exe = Join-Path $Project "DJ Track Tool.exe"
if (-not (Test-Path $exe)) {
    Write-Host "Building DJ Track Tool.exe" -ForegroundColor Cyan
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Project "launcher\build.ps1")
    if ($LASTEXITCODE -ne 0) { Write-Host "The .exe didn't build. djtool.bat opens the app too." -ForegroundColor Yellow }
}
exit $code
