# Builds "DJ Track Tool.exe" with the C# compiler that is part of Windows. Setup runs this.
# The WebView2 files come from Microsoft's official NuGet package and are packed into the .exe.
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Project = Split-Path -Parent $PSScriptRoot
$Version = "1.0.4370.26"
$Csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$Out = Join-Path $Project "DJ Track Tool.exe"
$Work = Join-Path ([IO.Path]::GetTempPath()) "djtool-webview2-$Version"

if (-not (Test-Path "$Work\done")) {
    if (Test-Path $Work) { Remove-Item -Recurse -Force $Work }
    New-Item -ItemType Directory $Work | Out-Null
    [Net.ServicePointManager]::SecurityProtocol = "Tls12"
    Invoke-WebRequest -UseBasicParsing "https://www.nuget.org/api/v2/package/Microsoft.Web.WebView2/$Version" -OutFile "$Work\sdk.zip"
    Expand-Archive "$Work\sdk.zip" "$Work\sdk"
    New-Item -ItemType File "$Work\done" | Out-Null
}
$lib = (Get-ChildItem "$Work\sdk\lib\net4*" | Select-Object -First 1).FullName
$core = "$lib\Microsoft.Web.WebView2.Core.dll"
$forms = "$lib\Microsoft.Web.WebView2.WinForms.dll"
$loader = "$Work\sdk\runtimes\win-x64\native\WebView2Loader.dll"
foreach ($f in $core, $forms, $loader) {
    if ((Get-AuthenticodeSignature $f).Status -ne "Valid") { throw "$f isn't signed by Microsoft" }
}

# an open app can't be overwritten, but it can be renamed; the new one removes it at its next start
$Old = "$Out.old"
if (Test-Path $Old) { try { Remove-Item -Force $Old -ErrorAction Stop } catch { } }
if ((Test-Path $Out) -and -not (Test-Path $Old)) { Move-Item $Out $Old }
& $Csc /nologo /target:winexe /platform:x64 /optimize+ "/out:$Out" "/win32icon:$PSScriptRoot\app.ico" `
    "/reference:$core" "/reference:$forms" /reference:System.dll /reference:System.Core.dll `
    /reference:System.Drawing.dll /reference:System.Windows.Forms.dll `
    "/resource:$core,Microsoft.Web.WebView2.Core.dll" "/resource:$forms,Microsoft.Web.WebView2.WinForms.dll" `
    "/resource:$loader,WebView2Loader.dll" "$PSScriptRoot\App.cs"
if ($LASTEXITCODE -ne 0) {
    if ((Test-Path $Old) -and -not (Test-Path $Out)) { Move-Item $Old $Out }
    throw "The .exe didn't build (close it first if it's open)."
}
try { Remove-Item -Force $Old -ErrorAction Stop } catch { }
Write-Host "Built $Out" -ForegroundColor Green
