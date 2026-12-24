# APKverse setup for Windows 11 (private, local use).
# Safe to re-run. It installs Python deps into .venv and helps locate/install
# the Android SDK pieces (platform-tools at minimum). The Emulator + a Play
# system image + AVD creation are attempted automatically IF the Android
# command-line tools and a JDK are already present; otherwise it prints the
# exact Android Studio steps (free, one-time).
$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot

function Say($m) { Write-Host "`n=== $m ===" -ForegroundColor Cyan }
function Warn($m) { Write-Host "WARN: $m" -ForegroundColor Yellow }

Say "1/4 Python"
$py = $null
foreach ($cand in @("py -3.12", "py -3.11", "python")) {
    try {
        $v = & $cand.Split(" ")[0] $cand.Split(" ")[1] --version 2>$null
        if ($LASTEXITCODE -eq 0 -and $v) { $py = $cand; break }
    } catch {}
}
if (-not $py) {
    Write-Host "Python 3.11+ not found. Install it from https://www.python.org (tick 'Add python.exe to PATH'), then re-run setup.ps1."
    exit 1
}
Write-Host "Using: $py"

Say "2/4 Virtual environment + app dependencies"
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    & $py.Split(" ")[0] $py.Split(" ")[1] -m venv .venv
}
& .\.venv\Scripts\python.exe -m pip install --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt

Say "3/4 Android SDK tools (adb / emulator)"
$sdkDirs = @($env:ANDROID_HOME, $env:ANDROID_SDK_ROOT,
    "$env:LOCALAPPDATA\Android\Sdk",
    "$env:LOCALAPPDATA\APKverse\android-sdk") | Where-Object { $_ }
$sdk = $sdkDirs | Where-Object { Test-Path (Join-Path $_ "platform-tools\adb.exe") } | Select-Object -First 1

if (-not $sdk) {
    # Download official platform-tools into %LOCALAPPDATA%\APKverse\android-sdk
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
if ($sdk) { Write-Host "SDK found: $sdk" } else { Warn "No SDK found yet — install Android Studio (below) or re-run setup." }

# Try to install emulator + a Play image + create the AVD if sdkmanager exists.
$sdkmanager = $null
foreach ($d in $sdkDirs) {
    if ($d -and (Test-Path "$d\cmdline-tools\latest\bin\sdkmanager.bat")) { $sdkmanager = "$d\cmdline-tools\latest\bin\sdkmanager.bat"; break }
}
$image = "system-images;android-35;google_apis_playstore;x86_64"
if ($sdkmanager) {
    Say "4/4 Emulator package + system image + AVD 'apkverse' (may take a few minutes)"
    try {
        & $sdkmanager "emulator" "platform-tools" $image
        $avdmanager = "$([System.IO.Path]::GetDirectoryName($sdkmanager))\avdmanager.bat"
        if (Test-Path $avdmanager) {
            $existing = & $avdmanager list avd 2>$null | Select-String "apkverse"
            if (-not $existing) {
                "no" | & $avdmanager create avd -n apkverse -k $image -d "pixel_6" --force
            }
            Write-Host "AVD 'apkverse' ready (or already existed)."
        }
    } catch { Warn "Automatic emulator/AVD setup hit a snag: $_" }
} else {
    Say "4/4 Emulator via Android Studio (one-time, free)"
    Write-Host @"
No sdkmanager found. Do this once:
  1. Install Android Studio from https://developer.android.com/studio
  2. Open it > SDK Manager > install: Android Emulator, Android SDK Platform-Tools,
     and a system image: Android 15 (API 35) Google Play x86_64.
  3. Device Manager > Create Virtual Device > Pixel 6 > API 35 Google Play x86_64 > name it: apkverse
Then run .\run.ps1
"@
}

Say "Done"
Write-Host "Start APKverse with:  .\run.ps1"
Write-Host "Browser streamer (separate terminal, for the phone-in-page view):"
Write-Host "  git clone https://github.com/EdoardoPauletto/ws-scrcpy-plus.git"
Write-Host "  cd ws-scrcpy-plus; docker compose up -d --build"
Write-Host "  then inside its container: adb connect host.docker.internal:5555"
Write-Host "(Alternative: original ws-scrcpy — see README.)"
