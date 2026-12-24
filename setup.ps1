# APKverse setup for Windows 11 (private, local use).
# Safe to re-run. Creates .venv, installs Python deps, downloads platform-tools,
# and attempts emulator + Play image + AVD creation when SDK tools are present.
# NOTE: keep this file pure ASCII - Windows PowerShell 5.1 misreads UTF-8.
$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot

function Say($m) {
    Write-Host ""
    Write-Host "=== $m ==="
}
function Warn($m) { Write-Host "WARN: $m" -ForegroundColor Yellow }

Say "1/4 Python"
$pyCmd = $null
$pyArgs = @()
foreach ($ver in @("3.13", "3.12", "3.11")) {
    try {
        & py "-$ver" --version > $null 2>&1
        if ($LASTEXITCODE -eq 0) { $pyCmd = "py"; $pyArgs = @("-$ver"); break }
    } catch {}
}
if (-not $pyCmd) {
    try {
        & python --version > $null 2>&1
        if ($LASTEXITCODE -eq 0) { $pyCmd = "python"; $pyArgs = @() }
    } catch {}
}
if (-not $pyCmd) {
    Write-Host "Python 3.11+ not found. Install from https://www.python.org (tick Add python.exe to PATH), then re-run setup.ps1."
    exit 1
}
Write-Host "Using: $pyCmd $($pyArgs -join ' ')"

Say "2/4 Virtual environment + app dependencies"
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    & $pyCmd @pyArgs -m venv .venv
}
& .\.venv\Scripts\python.exe -m pip install --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt

Say "3/4 Android SDK tools (adb / emulator)"
$sdkDirs = @($env:ANDROID_HOME, $env:ANDROID_SDK_ROOT,
    "$env:LOCALAPPDATA\Android\Sdk",
    "$env:LOCALAPPDATA\APKverse\android-sdk") | Where-Object { $_ }
$sdk = $sdkDirs | Where-Object { Test-Path (Join-Path $_ "platform-tools\adb.exe") } | Select-Object -First 1

if (-not $sdk) {
    $dest = "$env:LOCALAPPDATA\APKverse\android-sdk"
    $zip  = "$env:TEMP\platform-tools-latest-windows.zip"
    try {
        New-Item -ItemType Directory -Force -Path $dest | Out-Null
        Write-Host "Downloading platform-tools from Google..."
        Invoke-WebRequest -Uri "https://dl.google.com/android/repository/platform-tools-latest-windows.zip" -OutFile $zip
        Expand-Archive -Path $zip -DestinationPath "$env:TEMP\apkverse-sdk-tmp" -Force
        Copy-Item -Recurse -Force "$env:TEMP\apkverse-sdk-tmp\platform-tools\*" $dest
        $sdk = $dest
        Write-Host "platform-tools installed to $dest"
    } catch { Warn "platform-tools download failed: $_" }
}
if ($sdk) { Write-Host "SDK found: $sdk" } else { Warn "No SDK found yet - install Android Studio (below) or re-run setup." }

$sdkmanager = $null
foreach ($d in $sdkDirs) {
    if ($d -and (Test-Path "$d\cmdline-tools\latest\bin\sdkmanager.bat")) { $sdkmanager = "$d\cmdline-tools\latest\bin\sdkmanager.bat"; break }
}
$image = "system-images;android-35;google_apis_playstore;x86_64"
if ($sdkmanager) {
    Say "4/4 Emulator package + system image + AVD apkverse (may take a few minutes)"
    try {
        & $sdkmanager "emulator" "platform-tools" $image
        $avdmanager = Join-Path ([System.IO.Path]::GetDirectoryName($sdkmanager)) "avdmanager.bat"
        if (Test-Path $avdmanager) {
            $existing = & $avdmanager list avd 2>$null | Select-String "apkverse"
            if (-not $existing) {
                "no" | & $avdmanager create avd -n apkverse -k $image -d "pixel_6" --force
            }
            Write-Host "AVD apkverse ready (or already existed)."
        }
    } catch { Warn "Automatic emulator/AVD setup hit a snag: $_" }
} else {
    Say "4/4 Emulator via Android Studio (one-time, free)"
    Write-Host "No sdkmanager found. Do this once:"
    Write-Host "  1. Install Android Studio from https://developer.android.com/studio"
    Write-Host "  2. SDK Manager: install Android Emulator, Android SDK Platform-Tools,"
    Write-Host "     and system image Android 15 (API 35) Google Play x86_64."
    Write-Host "  3. Device Manager: Create Virtual Device, Pixel 6, API 35 Google Play x86_64, name it apkverse"
    Write-Host "Then run .\run.ps1"
}

Say "Done"
Write-Host "Start APKverse with:  .\run.ps1"
Write-Host "Browser streamer (separate terminal, for the phone-in-page view):"
Write-Host "  git clone https://github.com/EdoardoPauletto/ws-scrcpy-plus.git"
Write-Host "  cd ws-scrcpy-plus; docker compose up -d --build"
Write-Host "  then inside its container: adb connect host.docker.internal:5555"
Write-Host "(Alternative: original ws-scrcpy - see README.)"
