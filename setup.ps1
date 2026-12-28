# APKverse setup for Windows 11 (private, local use).
# Safe to re-run. Creates .venv, installs Python deps, downloads platform-tools,
# then automates the emulator stack: Android command-line tools + a portable
# JDK 21 (only if Java is missing) + Emulator + API 35 Google Play x86_64 image
# + an AVD named "apkverse". First run downloads roughly 2 GB - keep the
# window open until it finishes.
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
$sdkHome = "$env:LOCALAPPDATA\APKverse\android-sdk"
$sdkDirs = @($env:ANDROID_HOME, $env:ANDROID_SDK_ROOT,
    "$env:LOCALAPPDATA\Android\Sdk",
    $sdkHome) | Where-Object { $_ }
$sdk = $sdkDirs | Where-Object { Test-Path (Join-Path $_ "platform-tools\adb.exe") } | Select-Object -First 1
if (-not $sdk) { $sdk = $sdkHome }

if (-not (Test-Path (Join-Path $sdk "platform-tools\adb.exe"))) {
    $zip = "$env:TEMP\platform-tools-latest-windows.zip"
    try {
        New-Item -ItemType Directory -Force -Path $sdk | Out-Null
        Write-Host "Downloading platform-tools from Google..."
        Invoke-WebRequest -UseBasicParsing -Uri "https://dl.google.com/android/repository/platform-tools-latest-windows.zip" -OutFile $zip
        Expand-Archive -Path $zip -DestinationPath "$env:TEMP\apkverse-sdk-tmp" -Force
        New-Item -ItemType Directory -Force -Path "$sdk\platform-tools" | Out-Null
        Copy-Item -Recurse -Force "$env:TEMP\apkverse-sdk-tmp\platform-tools\*" "$sdk\platform-tools"
        Write-Host "platform-tools installed to $sdk\platform-tools"
    } catch { Warn "platform-tools download failed: $_" }
} else {
    Write-Host "SDK found: $sdk"
}

Say "4/4 Emulator stack (command-line tools + JDK if needed + emulator + image + AVD)"
$image = "system-images;android-35;google_apis_playstore;x86_64"
$binDir = "$sdk\cmdline-tools\latest\bin"
$sdkmanager = "$binDir\sdkmanager.bat"
$avdmanager = "$binDir\avdmanager.bat"

# 4a. Android command-line tools (sdkmanager) if missing.
# Self-heal a previously mis-extracted copy nested one level too deep
# (...latest\cmdline-tools\bin\sdkmanager.bat) without re-downloading.
if (-not (Test-Path $sdkmanager) -and (Test-Path "$sdk\cmdline-tools")) {
    try {
        $nested = Get-ChildItem -Path "$sdk\cmdline-tools" -Recurse -Filter "sdkmanager.bat" -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($nested -and $nested.FullName -ne $sdkmanager) {
            $nestedCmdline = Split-Path (Split-Path $nested.FullName)
            $intendedLatest = Split-Path $nestedCmdline
            $tmpMove = "$env:TEMP\apkverse-cmdtools-move"
            if (Test-Path $tmpMove) { Remove-Item -Recurse -Force $tmpMove }
            Move-Item -Force $nestedCmdline $tmpMove
            if (Test-Path $intendedLatest) { Remove-Item -Recurse -Force $intendedLatest }
            Move-Item -Force $tmpMove $intendedLatest
            Write-Host "Repaired command-line tools layout."
        }
    } catch { Warn "Command-line tools repair failed: $_" }
}
if (-not (Test-Path $sdkmanager)) {
    try {
        $toolsZip = "$env:TEMP\commandlinetools-win.zip"
        $toolsExtract = "$env:TEMP\apkverse-cmdtools"
        Write-Host "Downloading Android command-line tools (about 130 MB)..."
        Invoke-WebRequest -UseBasicParsing -Uri "https://dl.google.com/android/repository/commandlinetools-win-11076708_latest.zip" -OutFile $toolsZip
        Expand-Archive -Path $toolsZip -DestinationPath $toolsExtract -Force
        $foundCmdline = Get-ChildItem -Path $toolsExtract -Recurse -Filter "sdkmanager.bat" | Select-Object -First 1
        if (-not $foundCmdline) { throw "sdkmanager.bat not found after extract" }
        # Zip layout: cmdline-tools\bin\sdkmanager.bat -> the "cmdline-tools"
        # folder itself is two levels above the file; move THAT to ...\latest.
        $srcCmdline = Split-Path (Split-Path $foundCmdline.FullName)
        New-Item -ItemType Directory -Force -Path "$sdk\cmdline-tools" | Out-Null
        if (Test-Path "$sdk\cmdline-tools\latest") { Remove-Item -Recurse -Force "$sdk\cmdline-tools\latest" }
        Move-Item -Force $srcCmdline "$sdk\cmdline-tools\latest"
        Write-Host "Command-line tools installed."
    } catch {
        Warn "Command-line tools download failed: $_"
        $sdkmanager = $null
    }
}

# 4b. Java 17+ for sdkmanager/avdmanager (portable JDK 21 download if missing).
function Find-JavaHome {
    if ($env:JAVA_HOME -and (Test-Path "$env:JAVA_HOME\bin\java.exe")) { return $env:JAVA_HOME }
    try {
        $verOut = & java -version 2>&1 | Select-Object -First 1
        if ($verOut -match '"(\d+)') {
            $major = [int]$Matches[1]
            if ($major -eq 1) { $major = 8 }
            if ($major -ge 17) {
                $javaExe = (Get-Command java).Source
                return (Split-Path (Split-Path $javaExe))
            }
        }
    } catch {}
    return $null
}

$javaHome = Find-JavaHome
if (-not $javaHome -and $sdkmanager -and (Test-Path $sdkmanager)) {
    $jdkDest = "$env:LOCALAPPDATA\APKverse\jdk-21"
    if (Test-Path "$jdkDest\bin\java.exe") {
        $javaHome = $jdkDest
    } else {
        try {
            $jdkZip = "$env:TEMP\jdk21.zip"
            $jdkExtract = "$env:TEMP\apkverse-jdk"
            Write-Host "No Java 17+ found. Downloading portable Temurin JDK 21 (about 200 MB)..."
            Invoke-WebRequest -UseBasicParsing -Uri "https://api.adoptium.net/v3/binary/latest/21/ga/windows/x64/jdk/hotspot/normal/eclipse" -OutFile $jdkZip
            Expand-Archive -Path $jdkZip -DestinationPath $jdkExtract -Force
            $javaExeFound = Get-ChildItem -Path $jdkExtract -Recurse -Filter "java.exe" | Where-Object { $_.FullName -match "\\bin\\java\.exe$" } | Select-Object -First 1
            if (-not $javaExeFound) { throw "java.exe not found after JDK extract" }
            $extractedHome = Split-Path (Split-Path $javaExeFound.FullName)
            if (Test-Path $jdkDest) { Remove-Item -Recurse -Force $jdkDest }
            Move-Item -Force $extractedHome $jdkDest
            $javaHome = $jdkDest
            Write-Host "JDK 21 installed to $jdkDest"
        } catch { Warn "JDK download failed: $_" }
    }
}
if ($javaHome) { $env:JAVA_HOME = $javaHome; Write-Host "JAVA_HOME = $javaHome" }

# 4c. Licenses + packages + AVD.
$emuExe = "$sdk\emulator\emulator.exe"
if ($sdkmanager -and (Test-Path $sdkmanager) -and $javaHome) {
    Say "4c/4 Installing emulator packages (this is the big download - keep window open)"
    # Pin the SDK root for every tool in this session (avdmanager reads env vars).
    $env:ANDROID_SDK_ROOT = $sdk
    $env:ANDROID_HOME = $sdk

    # Clean out a partial emulator install (interrupted download): a valid
    # install has package.xml; without it sdkmanager side-installs into
    # emulator-2 on every run and the canonical copy stays broken.
    if ((Test-Path $emuExe) -and -not (Test-Path "$sdk\emulator\package.xml")) {
        Warn "Partial emulator install detected - removing it and emulator-2 so sdkmanager can reinstall cleanly."
        Remove-Item -Recurse -Force "$sdk\emulator" -ErrorAction SilentlyContinue
        Remove-Item -Recurse -Force "$sdk\emulator-2" -ErrorAction SilentlyContinue
    }

    # Self-update the command-line tools: the zip we download (a fixed older
    # build) cannot read current package metadata - it reports nothing
    # installed and side-installs duplicates (latest-2, emulator-2, ...).
    # Updating via sdkmanager itself lands in cmdline-tools\latest-2; we then
    # normalize it back to ...\latest so the paths above stay valid.
    try {
        Write-Host "Updating Android command-line tools to current version (one-time, about 130 MB)..."
        & $sdkmanager --sdk_root=$sdk "cmdline-tools;latest"
        Write-Host "sdkmanager cmdline-tools update exit code: $LASTEXITCODE"
    } catch { Warn "Command-line tools self-update hit a snag: $_" }
    $latest2Dir = "$sdk\cmdline-tools\latest-2"
    if ((Test-Path "$latest2Dir\bin\sdkmanager.bat") -and (Test-Path "$latest2Dir\bin\avdmanager.bat")) {
        Remove-Item -Recurse -Force "$sdk\cmdline-tools\latest" -ErrorAction SilentlyContinue
        Move-Item -Force $latest2Dir "$sdk\cmdline-tools\latest"
        $sdkmanager = "$sdk\cmdline-tools\latest\bin\sdkmanager.bat"
        $avdmanager = "$sdk\cmdline-tools\latest\bin\avdmanager.bat"
        Write-Host "Command-line tools updated and normalized to cmdline-tools\latest."
    }
    # Clear the stale package index; the tools rebuild it on demand. A corrupt
    # index left by interrupted installs can make packages look uninstalled.
    Remove-Item "$sdk\.knownPackages" -Force -ErrorAction SilentlyContinue

    try {
        $answers = [string]::Join([Environment]::NewLine, (1..100 | ForEach-Object { "y" }))
        $answers | & $sdkmanager --sdk_root=$sdk --licenses
        # NOTE: platform-tools is intentionally NOT reinstalled here - step 3
        # already downloaded it, and sdkmanager would side-install a duplicate
        # into platform-tools-2 because our manual copy has no package metadata.
        & $sdkmanager --sdk_root=$sdk "emulator"
        Write-Host "sdkmanager emulator exit code: $LASTEXITCODE"
    } catch { Warn "sdkmanager install hit a snag: $_" }

    # Verify the system image actually landed (real files, not just a folder);
    # fall back to other images if the preferred one is unavailable. A folder
    # left by an interrupted download is removed first, otherwise sdkmanager
    # treats it as already present and avdmanager reports no valid images.
    $candidateImages = @(
        "system-images;android-35;google_apis_playstore;x86_64",
        "system-images;android-34;google_apis_playstore;x86_64",
        "system-images;android-35;google_apis;x86_64",
        "system-images;android-34;google_apis;x86_64"
    )
    $chosenImage = $null
    foreach ($cand in $candidateImages) {
        $p = $cand -split ";"
        $imgDir = Join-Path $sdk ("system-images\" + $p[1] + "\" + $p[2] + "\" + $p[3])
        $imgValid = (Test-Path "$imgDir\build.prop") -and (Test-Path "$imgDir\system.img")
        if ((Test-Path $imgDir) -and -not $imgValid) {
            Warn "Partial image folder detected for $cand - removing it."
            Remove-Item -Recurse -Force $imgDir -ErrorAction SilentlyContinue
            Remove-Item -Recurse -Force "$imgDir-2" -ErrorAction SilentlyContinue
        }
        if (-not $imgValid) {
            Write-Host "Installing system image: $cand (about 1-2 GB)..."
            # Newer sdkmanager shims delegate to the Android CLI, which wants
            # slash-separated paths (system-images/android-35/...) and splits
            # on ';'. Classic sdkmanager wants semicolons. Try slash, then ';'.
            $candSlash = $cand -replace ';', '/'
            try {
                & $sdkmanager --sdk_root=$sdk $candSlash
                Write-Host "sdkmanager image (slash path) exit code: $LASTEXITCODE"
            } catch { Warn "Image install (slash path) hit a snag: $_" }
            $imgValid = (Test-Path "$imgDir\build.prop") -and (Test-Path "$imgDir\system.img")
            if (-not $imgValid) {
                try {
                    & $sdkmanager --sdk_root=$sdk $cand
                    Write-Host "sdkmanager image (semicolon path) exit code: $LASTEXITCODE"
                } catch { Warn "Image install (semicolon path) hit a snag: $_" }
                $imgValid = (Test-Path "$imgDir\build.prop") -and (Test-Path "$imgDir\system.img")
            }
        }
        if ($imgValid) { $chosenImage = $cand; break }
        Warn "Image not available/installed: $cand"
    }
    if ($chosenImage) { $image = $chosenImage; Write-Host "System image ready: $image" }
    else { Warn "No system image could be installed - see sdkmanager output above." }

    # avdmanager derives its target list from the platform package. Without
    # platforms;android-XX installed it reports no targets and rejects the
    # (perfectly valid) system image with "Valid system image paths are: null".
    if ($chosenImage) {
        $imgApi = ($chosenImage -split ";")[1]
        if (-not (Test-Path "$sdk\platforms\$imgApi")) {
            Write-Host "Installing platform package: platforms;$imgApi ..."
            try {
                & $sdkmanager --sdk_root=$sdk "platforms/$imgApi"
                Write-Host "sdkmanager platform (slash path) exit code: $LASTEXITCODE"
            } catch { Warn "Platform install (slash path) hit a snag: $_" }
            if (-not (Test-Path "$sdk\platforms\$imgApi")) {
                try {
                    & $sdkmanager --sdk_root=$sdk "platforms;$imgApi"
                    Write-Host "sdkmanager platform (semicolon path) exit code: $LASTEXITCODE"
                } catch { Warn "Platform install (semicolon path) hit a snag: $_" }
            }
        }
    }

    # Optional but recommended: API 37.2 (Android 17) image. Its Linux 6.12
    # kernel does not have the virtio-snd bug that permanently wedges
    # playback audio on API 35/36 (pcm_writei I/O errors a few seconds
    # into every continuous stream). Creates a second AVD "apkverse17"
    # (fresh /data - reinstall APKs from the hub library after switching
    # the AVD name in the hub). The API 35 AVD above is left untouched.
    try {
        $img17 = "system-images;android-37.2;google_apis_playstore;x86_64"
        $img17Dir = Join-Path $sdk "system-images\android-37.2\google_apis_playstore\x86_64"
        $img17Valid = (Test-Path "$img17Dir\build.prop") -and (Test-Path "$img17Dir\system.img")
        if (-not $img17Valid) {
            Write-Host "Installing API 37.2 system image (about 1-2 GB, fixes the audio wedge)..."
            $img17Slash = $img17 -replace ';', '/'
            try {
                & $sdkmanager --sdk_root=$sdk $img17Slash
                Write-Host "sdkmanager API 37.2 image (slash path) exit code: $LASTEXITCODE"
            } catch { Warn "API 37.2 image install (slash path) hit a snag: $_" }
            $img17Valid = (Test-Path "$img17Dir\build.prop") -and (Test-Path "$img17Dir\system.img")
            if (-not $img17Valid) {
                try {
                    & $sdkmanager --sdk_root=$sdk $img17
                    Write-Host "sdkmanager API 37.2 image (semicolon path) exit code: $LASTEXITCODE"
                } catch { Warn "API 37.2 image install (semicolon path) hit a snag: $_" }
                $img17Valid = (Test-Path "$img17Dir\build.prop") -and (Test-Path "$img17Dir\system.img")
            }
        }
        if ($img17Valid -and -not (Test-Path "$sdk\platforms\android-37.2")) {
            Write-Host "Installing platform package: platforms;android-37.2 ..."
            try {
                & $sdkmanager --sdk_root=$sdk "platforms/android-37.2"
                Write-Host "sdkmanager platform 37.2 (slash path) exit code: $LASTEXITCODE"
            } catch { Warn "Platform 37.2 install (slash path) hit a snag: $_" }
            if (-not (Test-Path "$sdk\platforms\android-37.2")) {
                try {
                    & $sdkmanager --sdk_root=$sdk "platforms;android-37.2"
                    Write-Host "sdkmanager platform 37.2 (semicolon path) exit code: $LASTEXITCODE"
                } catch { Warn "Platform 37.2 install (semicolon path) hit a snag: $_" }
            }
        }
        $avd17Dir = Join-Path $env:USERPROFILE ".android\avd\apkverse17.avd"
        $avd17Cfg = Join-Path $avd17Dir "config.ini"
        if ($img17Valid -and -not (Test-Path $avd17Cfg)) {
            # Same lean template as the API 35 AVD (Pixel 8 profile, 720p
            # screen kept light for a dual-core host, 4096 MB - the API 37
            # minimum), written directly like the manual fallback above.
            $img17Fwd = (($sdk -replace '\\','/') + "/system-images/android-37.2/google_apis_playstore/x86_64/")
            $cfg17 = @(
                "avd.ini.encoding=UTF-8",
                "AvdId=apkverse17",
                "PlayStore.enabled=true",
                "abi.type=x86_64",
                "avd.ini.displayname=APKverse 17",
                "disk.dataPartition.size=12884901888",
                "fastboot.chosenSnapshotFile=",
                "fastboot.forceColdBoot=no",
                "fastboot.forceFastBoot=yes",
                "hw.accelerometer=yes",
                "hw.audioInput=yes",
                "hw.audioOutput=yes",
                "hw.battery=yes",
                "hw.camera.back=virtualscene",
                "hw.camera.front=emulated",
                "hw.cpu.arch=x86_64",
                "hw.cpu.ncore=2",
                "hw.dPad=no",
                "hw.device.manufacturer=Google",
                "hw.device.name=pixel_8",
                "hw.gps=yes",
                "hw.gpu.enabled=yes",
                "hw.gpu.mode=auto",
                "hw.keyboard=yes",
                "hw.lcd.density=320",
                "hw.mainKeys=no",
                "hw.ramSize=4096",
                "hw.screen.height=1600",
                "hw.screen.width=720",
                "hw.sensors.orientation=yes",
                "hw.sensors.proximity=yes",
                "hw.trackBall=no",
                "image.sysdir.1=$img17Fwd",
                "net.network.speed=full",
                "net.latency=none",
                "tag.display=Google Play",
                "tag.id=google_apis_playstore",
                "target=android-37.2"
            )
            New-Item -ItemType Directory -Force -Path $avd17Dir | Out-Null
            $cfg17 | Set-Content $avd17Cfg -Encoding ascii
            $ini17 = @(
                "avd.ini.encoding=UTF-8",
                "path=$avd17Dir",
                "path.rel=avd\apkverse17.avd",
                "target=android-37.2"
            )
            $ini17 | Set-Content (Join-Path $env:USERPROFILE ".android\avd\apkverse17.ini") -Encoding ascii
            Write-Host "AVD 'apkverse17' (API 37.2) ready. To use it: in the hub set AVD name to apkverse17, then Start. Reinstall your APKs from the hub library (fresh phone data)."
        } elseif ($img17Valid) {
            Write-Host "AVD 'apkverse17' already exists."
        } else {
            Warn "API 37.2 image not installed - staying on the API 35 image (watchdog + lean guest still apply)."
        }
    } catch { Warn "API 37.2 setup hit a snag: $_" }

    if ((Test-Path $avdmanager) -and (Test-Path $emuExe) -and $chosenImage) {
        try {
            $avdConfig = Join-Path $env:USERPROFILE ".android\avd\apkverse.avd\config.ini"
            $avdPartial = Join-Path $env:USERPROFILE ".android\avd\apkverse.avd"
            if ((Test-Path $avdPartial) -and -not (Test-Path $avdConfig)) {
                Warn "Partial AVD folder detected - removing it."
                Remove-Item -Recurse -Force $avdPartial -ErrorAction SilentlyContinue
            }
            if (-not (Test-Path $avdConfig)) {
                Write-Host "Creating AVD 'apkverse' (Pixel 6, $image)..."
                "no" | & $avdmanager create avd -n apkverse -k $image -d "pixel_6" --force
                Write-Host "avdmanager exit code: $LASTEXITCODE"
                if (-not (Test-Path $avdConfig)) {
                    # Fallback: avdmanager refused a valid image (seen in the
                    # wild with newer tool versions). An AVD is just config.ini
                    # + apkverse.ini - write them directly (Pixel 6 profile,
                    # 2 cores / 4096 MB RAM, leaner 720p screen to stay light
                    # on a dual-core PC with software rendering).
                    Warn "avdmanager did not create the AVD - writing config.ini manually."
                    $mp = $image -split ";"
                    $imgFwd = (($sdk -replace '\\','/') + "/system-images/" + $mp[1] + "/" + $mp[2] + "/" + $mp[3] + "/")
                    $tagDisplay = "Google APIs"
                    $playEnabled = "false"
                    if ($mp[2] -match 'playstore') { $tagDisplay = "Google Play"; $playEnabled = "true" }
                    $cfgLines = @(
                        "avd.ini.encoding=UTF-8",
                        "AvdId=apkverse",
                        "PlayStore.enabled=$playEnabled",
                        "abi.type=x86_64",
                        "avd.ini.displayname=APKverse",
                        "disk.dataPartition.size=12884901888",
                        "fastboot.chosenSnapshotFile=",
                        "fastboot.forceColdBoot=no",
                        "fastboot.forceFastBoot=yes",
                        "hw.accelerometer=yes",
                        "hw.audioInput=yes",
                        "hw.audioOutput=yes",
                        "hw.battery=yes",
                        "hw.camera.back=virtualscene",
                        "hw.camera.front=emulated",
                        "hw.cpu.arch=x86_64",
                        "hw.cpu.ncore=2",
                        "hw.dPad=no",
                        "hw.device.manufacturer=Google",
                        "hw.device.name=pixel_6",
                        "hw.gps=yes",
                        "hw.gpu.enabled=yes",
                        "hw.gpu.mode=auto",
                        "hw.keyboard=yes",
                        "hw.lcd.density=320",
                        "hw.mainKeys=no",
                        "hw.ramSize=4096",
                        "hw.screen.height=1600",
                        "hw.screen.width=720",
                        "hw.sensors.orientation=yes",
                        "hw.sensors.proximity=yes",
                        "hw.trackBall=no",
                        "image.sysdir.1=$imgFwd",
                        "net.network.speed=full",
                        "net.latency=none",
                        "tag.display=$tagDisplay",
                        "tag.id=$($mp[2])",
                        "target=$($mp[1])"
                    )
                    New-Item -ItemType Directory -Force -Path $avdPartial | Out-Null
                    $cfgLines | Set-Content $avdConfig -Encoding ascii
                    $iniLines = @(
                        "avd.ini.encoding=UTF-8",
                        "path=$avdPartial",
                        "path.rel=avd\apkverse.avd",
                        "target=$($mp[1])"
                    )
                    $iniLines | Set-Content (Join-Path $env:USERPROFILE ".android\avd\apkverse.ini") -Encoding ascii
                    Write-Host "AVD 'apkverse' written manually."
                }
            } else {
                Write-Host "AVD 'apkverse' already exists."
            }
        } catch { Warn "AVD creation hit a snag: $_" }
    }
} else {
    Write-Host "Automatic emulator install unavailable."
    Write-Host "  sdkmanager path: $sdkmanager"
    Write-Host "  sdkmanager exists: $(Test-Path $sdkmanager)"
    Write-Host "  JAVA_HOME: $javaHome"
    Write-Host "Fallback - do this once in Android Studio (free):"
    Write-Host "  1. Install from https://developer.android.com/studio"
    Write-Host "  2. SDK Manager: Android Emulator, Platform-Tools, system image Android 15 (API 35) Google Play x86_64"
    Write-Host "  3. Device Manager: Create Virtual Device, Pixel 6, API 35 Google Play x86_64, name it apkverse"
}

Say "Done"
$avdDir = Join-Path $env:USERPROFILE ".android\avd\apkverse.avd"
if ((Test-Path $emuExe) -and (Test-Path "$avdDir\config.ini")) {
    Write-Host "Emulator + AVD apkverse ready. Start APKverse with:  .\run.ps1"
} elseif (Test-Path $emuExe) {
    Write-Host "Emulator binary installed but AVD apkverse is missing (see warnings above)."
    Write-Host "Start APKverse with:  .\run.ps1  (you can create the AVD in Android Studio Device Manager, named apkverse)"
} else {
    Write-Host "Emulator not installed yet (see above). After installing, start with:  .\run.ps1"
}
Write-Host "Browser streamer (separate terminal, for the phone-in-page view):"
Write-Host "  git clone https://github.com/EdoardoPauletto/ws-scrcpy-plus.git"
Write-Host "  cd ws-scrcpy-plus; docker compose up -d --build"
Write-Host "  then inside its container: adb connect host.docker.internal:5555"
Write-Host "(Alternative: original ws-scrcpy - see README.)"
