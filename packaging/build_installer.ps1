<#
.SYNOPSIS
    Builds standalone HushFlow.exe (PyInstaller) and HushFlow-Setup-2.2.0.exe + HushFlow-Setup.exe (Inno Setup 6).
    Signs binaries only when -PfxPath, -CertThumbprint, or -UseLocalCert is explicitly specified.
#>
param(
    [string]$PfxPath = "",
    [string]$PfxPassword = "",
    [string]$CertThumbprint = "",
    [switch]$UseLocalCert
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $ScriptDir
Set-Location $RootDir

if ($UseLocalCert -and -not $PfxPath -and -not $CertThumbprint) {
    $autoCert = Get-ChildItem Cert:\CurrentUser\My -ErrorAction SilentlyContinue |
        Where-Object {
            $_.Subject -like "*HushFlow Local Code Signing*" -and
            $_.HasPrivateKey -and
            ($_.EnhancedKeyUsageList | Where-Object { $_.ObjectId -eq "1.3.6.1.5.5.7.3.3" })
        } |
        Sort-Object NotAfter -Descending |
        Select-Object -First 1
    if ($autoCert) {
        $CertThumbprint = $autoCert.Thumbprint
        Write-Host "[INFO] Selected local Code Signing cert: $CertThumbprint" -ForegroundColor DarkGray
    }
}

Write-Host "[1/6] Reading version and generating 4x supersampled HushFlow brand assets..." -ForegroundColor Cyan
$AppVersion = (python -c "import app_paths; print(app_paths.APP_VERSION)").Trim()
if ($LASTEXITCODE -ne 0 -or -not $AppVersion) { throw "Failed to resolve APP_VERSION from app_paths.py" }
python brand_assets.py
if ($LASTEXITCODE -ne 0) { throw "Brand asset generation failed." }

Write-Host "[2/6] Stopping any running HushFlow / whisper-server instances..." -ForegroundColor Cyan
Get-Process -Name "HushFlow", "whisper-server" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue

Write-Host "[3/6] Building standalone HushFlow.exe via PyInstaller..." -ForegroundColor Cyan
if (Test-Path "$RootDir\build") { Remove-Item "$RootDir\build" -Recurse -Force }
if (Test-Path "$RootDir\dist\HushFlow") { Remove-Item "$RootDir\dist\HushFlow" -Recurse -Force }
pyinstaller --noconfirm --clean "$ScriptDir\HushFlow.spec"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

Write-Host "[4/6] Verifying bundled whisper.cpp runtime executables & DLLs..." -ForegroundColor Cyan
$BinDir = "$RootDir\dist\HushFlow\_internal\bin"
$RequiredBinFiles = @("whisper-server.exe", "whisper-cli.exe", "whisper.dll", "ggml.dll", "ggml-cpu.dll", "ggml-base.dll")
foreach ($file in $RequiredBinFiles) {
    $target = Join-Path $BinDir $file
    if (-not (Test-Path $target)) {
        throw "Missing bundled runtime file in package: $target"
    }
}

function Invoke-CodeSign {
    param([string]$TargetFile)
    if (-not (Test-Path $TargetFile)) { return }
    $signtool = Get-Command signtool.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
    if (-not $signtool) {
        $sdkTool = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin" -Filter "signtool.exe" -Recurse -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -like "*x64*" } | Select-Object -Last 1
        if ($sdkTool) { $signtool = $sdkTool.FullName }
    }
    if (-not $signtool) {
        Write-Warning "signtool.exe not found; skipping Authenticode signature for $TargetFile"
        return
    }
    if ($PfxPath -and (Test-Path $PfxPath)) {
        & $signtool sign /fd SHA256 /f $PfxPath /p $PfxPassword /tr "http://timestamp.digicert.com" /td SHA256 $TargetFile
        if ($LASTEXITCODE -ne 0) {
            & $signtool sign /fd SHA256 /f $PfxPath /p $PfxPassword $TargetFile
            if ($LASTEXITCODE -ne 0) { throw "signtool failed for $TargetFile" }
        }
    } elseif ($CertThumbprint) {
        & $signtool sign /fd SHA256 /sha1 $CertThumbprint /tr "http://timestamp.digicert.com" /td SHA256 $TargetFile
        if ($LASTEXITCODE -ne 0) {
            & $signtool sign /fd SHA256 /sha1 $CertThumbprint $TargetFile
            if ($LASTEXITCODE -ne 0) { throw "signtool failed for $TargetFile" }
        }
    }
}

if ($PfxPath -or $CertThumbprint) {
    Write-Host "[4b] Signing HushFlow.exe binary..." -ForegroundColor Cyan
    Invoke-CodeSign "$RootDir\dist\HushFlow\HushFlow.exe"
}

Write-Host "[5/6] Compiling 1-Click Windows Installer via Inno Setup 6..." -ForegroundColor Cyan
$isccCandidates = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
)
$Iscc = $isccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc) { throw "Inno Setup 6 (ISCC.exe) not found. Install via: winget install JRSoftware.InnoSetup" }

& $Iscc "/DMyAppVersion=$AppVersion" "$ScriptDir\HushFlow.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed." }

$SetupExe = "$RootDir\dist\HushFlow-Setup-$AppVersion.exe"
if ($PfxPath -or $CertThumbprint) {
    Invoke-CodeSign $SetupExe
}
$LatestSetupExe = "$RootDir\dist\HushFlow-Setup.exe"
Copy-Item $SetupExe $LatestSetupExe -Force

Write-Host "[6/6] Writing SHA-256 verification checksums..." -ForegroundColor Cyan
$Lines = New-Object System.Collections.Generic.List[string]
$Lines.Add("SHA256 HushFlow.exe: $((Get-FileHash "$RootDir\dist\HushFlow\HushFlow.exe" -Algorithm SHA256).Hash)")
foreach ($file in $RequiredBinFiles) {
    $Lines.Add("SHA256 ${file}: $((Get-FileHash (Join-Path $BinDir $file) -Algorithm SHA256).Hash)")
}
$Lines.Add("SHA256 HushFlow-Setup-$AppVersion.exe: $((Get-FileHash $SetupExe -Algorithm SHA256).Hash)")
$Lines.Add("SHA256 HushFlow-Setup.exe: $((Get-FileHash $LatestSetupExe -Algorithm SHA256).Hash)")
$Lines | Set-Content "$RootDir\dist\CHECKSUMS.txt"

Write-Host "`n[SUCCESS] Build Complete:" -ForegroundColor Green
Write-Host "  Standalone App : $RootDir\dist\HushFlow\HushFlow.exe"
Write-Host "  Windows Setup  : $SetupExe"
Write-Host "  Latest Alias   : $LatestSetupExe"
Write-Host "  SHA-256 Hashes : $RootDir\dist\CHECKSUMS.txt"
