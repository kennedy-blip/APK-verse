# APKverse — private phone-in-a-site

A **local-first, single-user** hub that runs Android apps in your browser on your own PC:
upload an APK → it's analysed (ABI, SDK levels, permissions, Google-services hints) → installed into a
local Android Emulator → streamed into a phone-shaped page you control with mouse/keyboard.

Built for **one user on one Windows PC** (developed against: Intel i5 dual-core, 8 GB RAM,
integrated graphics, virtualization enabled in BIOS). No accounts, no cloud, no uploads to the
internet. Everything stays in `data/` on your machine.

> Scope note: test APK files you legally hold (your own builds, F-Droid/open-source apps,
> apps you sideload yourself). DRM-protected streaming apps (Netflix-class) will be capped or
> black in any emulator by design — use the official web players (linked as tiles in the UI).
> Don't sign important/banking accounts into emulators.

## Status

v1.0 is finalized on `main`: local hub + APK library/trials + emulator control
(start/stop, install, launch incl. TV-style apps, D-pad transport, logcat),
verified working on Windows 11. The in-browser streamer (ws-scrcpy-plus) is
optional — the emulator window itself is fully usable today.

## Architecture

```
Chrome (this UI, localhost:8799)
  ├─ APK Library ── upload / analyse / trial notes ── FastAPI + SQLite (data/)
  ├─ Phone frame ── iframe ──► ws-scrcpy-plus streamer (localhost:8000) ──► adb ──► Android Emulator
  └─ Control panel ─► FastAPI ─► adb (install / launch / keys / rotate / snapshots / logcat)

Android Emulator: x86_64 Google Play image (Play services + ARM translation), lean AVD
(2 cores / 4096 MB, cold-boot by default) sized for an 8 GB host. Desktop
scrcpy window also supported.
```

Streaming itself is delegated to proven open-source tools (ws-scrcpy family / scrcpy);
APKverse is the library, analysis, trial-tracking and device-control layer around them.

## Quick start (Windows 11)

Prerequisites: Windows 10/11 64-bit, **virtualization enabled in BIOS** (VT-x — check
Task Manager → Performance → CPU), Python 3.11+ (python.org, tick "Add to PATH").

```powershell
# 1) one-time setup (deps + platform-tools; emulator/AVD attempted if SDK tools present)
.\setup.ps1

# 2) if setup couldn't create the emulator image automatically, do this once in Android Studio:
#    SDK Manager → install Emulator + Platform-Tools + "Android 15 (API 35) Google Play x86_64"
#    Device Manager → Create Virtual Device → Pixel 6 → API 35 Google Play x86_64 → name: apkverse

# 3) run the hub (double-click run.bat works too)
.\run.ps1
```

Then open <http://localhost:8799>. In the right panel: **Start emulator** → wait for boot →
**Refresh devices** → start the streamer (below) → **Connect stream**.

### Everyday launch (no terminal, v1.0)

After the one-time setup and a first visible run with `run.bat`:

- **Double-click `APKverse.vbs`** — the hub starts hidden (no console window)
  and opens your browser at <http://localhost:8799>. Desktop shortcut:
  right-click `APKverse.vbs` → *Send to → Desktop (create shortcut)*.
- In the hub, **▶ Start emulator** / **■ Stop emulator** control the virtual phone.
- **Double-click `stop-apkverse.bat`** to quit everything (the emulator is asked
  to shut down gracefully first, then the hub process is stopped).

Visible-terminal alternatives: `run.bat` (double-click, shows logs) or
`powershell -ExecutionPolicy Bypass -File .\run.ps1`.

Safety: the hub binds `127.0.0.1` only — reachable solely from this PC.
Never port-forward 8799 (or any streamer port) to the internet.

If the emulator ever shuts down abruptly, check the tail of
`data\logs\emulator.log` — the last `ERROR` lines name the cause. Usual
suspects: host-GPU mode instability on old Intel drivers (switch GPU mode back
to `auto`), host RAM pressure (keep guest RAM ≤ 4096 MB on an 8 GB PC), or a
corrupt quick-boot snapshot (stop the emulator, delete
`%USERPROFILE%\.android\avd\apkverse.avd\snapshots`, then start again).

Recurring **“System UI isn't responding”** popups in every app are the guest
starving or restoring a corrupt quick-boot snapshot. The hub now prevents both
by default: guest RAM is clamped to 3072–6144 MB (default 4096) and boots are cold
(`-no-snapshot-load -no-snapshot-save`). To repair an already-wedged AVD:
**■ Stop emulator → 🧹 Clear snapshots** in the hub (apps/data are kept), then
start again. You can re-enable snapshot boots by unchecking *Cold boot*.

**Display too small (HVGA 320×480)?** Hand-made AVD configs can fall back to a
tiny panel. The hub's **Display size** setting (default 720p = 720×1600)
rewrites the AVD's `hw.lcd.*` profile at start and applies a matching
`wm size`/`wm density` override in the guest — after a restart the primary
display matches the secondary one. Pick 540p if rendering feels heavy.

**Media audio plays a few seconds, then silence while video continues?**
This is a known emulator bug, not a settings problem — and it travels
with the "not responding" popups: both come from a starved guest. The
API 35/36 image's Linux 6.6 virtio-snd driver permanently wedges its
playback stream when all 4 audio buffers complete between two guest
position checks (any >~32 ms stall — constant on a loaded dual-core
host); the HAL then logs `pcm_writei failed … I/O error` ~10×/s until
the stream is *closed*. Notifications survive (short streams reopen
constantly); guest routing stays perfect throughout.

Balanced profile (no feature starves another):
- **Permanent fix — API 37.2 image:** its Linux 6.12 kernel lacks the
  bug (zero driver errors in independent CI testing). `setup.ps1` now
  also installs `android-37.2` and creates a second AVD `apkverse17`
  (Pixel 8 profile). Switch by setting the hub AVD name to `apkverse17`
  and reinstalling APKs from the library (fresh phone data). API 37
  requires ≥ 4096 MB guest RAM (enforced by the emulator).
- **On API 35:** playback-only host audio (`hw.audioInput=no` +
  `QEMU_AUDIO_IN_DRV=none`, probed `QEMU_AUDIO_OUT_DRV`), boot
  auto-tweaks, and a **speaker watchdog** (*Auto-repair silent video*)
  that detects the EIO burst and repairs in place: media pause →
  standby → play, escalating to force-stop/relaunch if it persists.
  **🧹 Lean guest** (toggle) reversibly disables YouTube/Google-app/
  Device Intelligence etc. and turns location off — freeing the guest
  CPU is what stops both the wedge and the ANR popups. **🔊 Reset
  speaker** = same repair on demand (root-free). **🔊 Diagnose
  speaker** shows routing, CPU top, host-log errors, last auto-repair.
- RAM 3072–6144 (default 4096) so the 8 GB host isn't starved either;
  display 540p on heavy sessions; try GPU `swiftshader_indirect` if
  deaths cluster at track starts (host H.264 decode contention);
  Cores 3 is worth an experiment on this 2-core/4-thread host.
  Windows: output device 48 000 Hz, enhancements/exclusive-mode off.

### Browser streamer (ws-scrcpy-plus)

The phone screen needs a streamer process. Easiest free path (needs Docker Desktop, which
needs the same virtualization you enabled):

```powershell
git clone https://github.com/EdoardoPauletto/ws-scrcpy-plus.git
cd ws-scrcpy-plus
docker compose up -d --build
docker compose exec ws-scrcpy-plus adb connect host.docker.internal:5555
```

Then in APKverse press **Connect stream** (default streamer URL `http://localhost:8000`).
The original [ws-scrcpy](https://github.com/NetrisTV/ws-scrcpy) works too — set its URL in the
right panel. **Keep both ports on localhost/LAN only** — neither streamer has authentication;
never expose them to the internet.

No streamer handy? **scrcpy window** button opens the desktop scrcpy viewer instead
(install from [genymobile/scrcpy releases](https://github.com/Genymobile/scrcpy)).

## Using the hub

1. **Drop APK files** (`.apk`, `.apks`, `.xapk`, `.apkm`) onto the Library panel.
   Each is fingerprinted (SHA-256), stored under `data/uploads/`, and analysed:
   package, min/target SDK, permissions, native ABIs, split contents, and advisory
   flags (Google Play Services usage, media/DRM strings).
2. **Compatibility badges**: `portable` (no native code) · `x86_64 native` ·
   `ARM only · needs translation` · `32-bit only · at risk`.
3. **Inspect** any app for full details. **Install** sends it to the connected emulator
   (`adb install`, or `install-multiple` with ABI-matched splits for bundles).
4. **Launch app** starts it and (if you connect the stream) opens its stream directly.
5. Transport bar sends real keyevents (Back/Home/Recents/Volume…). **Rotate** flips the guest.
6. **Trial notes**: record per-app results (`Untested / Launches / Usable ≥10 min / Failed`
   + a note) — this is your validation matrix for deciding what actually runs well.
7. **Snapshots**: save a clean-boot snapshot on the emulator; later boots with
   *Snapshot on boot* set start in seconds instead of minutes.

## Configuration

Settings persist in `data/apkverse.db` (right panel + `POST /api/settings`):
stream URL, AVD name (default `apkverse`), GPU mode (`auto`/`host`/`swiftshader_indirect`),
emulator cores/memory (3072–6144 MB band, default 4096), headless on/off, display preset (`720p`/`1080p`/`540p`), speaker watchdog on/off, lean guest on/off,
speaker backend (`auto`/`wasapi`/`directsound`/`sdl`), soft-keyboard on/off.

Environment overrides: `APKVERSE_DATA` (data dir), `APKVERSE_ADB`, `APKVERSE_EMULATOR`,
`APKVERSE_SCRCPY` (explicit tool paths). Tool auto-detection checks PATH, `ANDROID_HOME`,
`%LOCALAPPDATA%\Android\Sdk`, and `%LOCALAPPDATA%\APKverse\android-sdk`.

On weak GPUs/drivers, try GPU mode `auto` first, then `host`, then `swiftshader_indirect`
(software; slower but never black-screens).

## Project layout

```
apkverse/
  main.py            FastAPI app: library API, settings, device/emulator endpoints, static UI
  apkanalyzer.py     ZIP/bundle + binary AndroidManifest.xml (AXML) parser, compat classifier
  devices.py         adb/emulator/scrcpy discovery + subprocess driving, virtualization check
  db.py              SQLite store (apps, trial notes, settings)
  static/            Hub UI (vanilla HTML/CSS/JS, no build step)
setup.ps1 / run.ps1 / run.bat / run.sh
tests/               unittest suite (synthetic APK + AXML builder, API flow)
```

## Development

```bash
python -m venv .venv && pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
./run.sh    # or: uvicorn apkverse.main:app --port 8799
```

## Roadmap (private-first)

- [ ] Bundled ws-scrcpy-plus compose profile wired to the emulator automatically
- [ ] wasmdroid tab as a second, zero-install runtime for light arm64 apps
- [ ] Keyboard→touch keymapping overlay for games (scrcpy-mask concepts)
- [ ] Oracle Cloud Always Free (ARM) remote Redroid instance behind a private VPN
- [ ] Per-app compatibility auto-grading from trial results
