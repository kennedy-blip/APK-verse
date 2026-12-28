"""Locating adb/emulator/scrcpy and driving them via subprocess.

Everything degrades gracefully: if a tool is missing the API returns
``found: false`` with install hints instead of raising, so the hub UI is
still useful (library, analysis, trial notes) before the SDK is installed.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Above-normal priority for the emulator process: on a dual-core host its
# QEMU audio/render threads must not lose every scheduling round to the
# browser and other apps (a starved audio thread shows up in the guest as
# endless pcmWrite I/O errors and silence).
_ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000


def _sdk_candidates() -> list[Path]:
    home = Path.home()
    candidates = []
    env = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if env:
        candidates.append(Path(env))
    if platform.system() == "Windows":
        local = os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local"))
        candidates += [
            Path(local) / "Android" / "Sdk",
            Path(local) / "APKverse" / "android-sdk",
        ]
    elif platform.system() == "Darwin":
        candidates.append(home / "Library" / "Android" / "sdk")
    else:
        candidates += [home / "Android" / "Sdk", home / "android-sdk"]
    return candidates


def find_tool(name: str) -> dict:
    """Locate adb/emulator/scrcpy. Returns {name, found, path, version, hint}."""
    exe = name + (".exe" if platform.system() == "Windows" and not name.endswith(".exe") else "")
    env_path = os.environ.get(f"APKVERSE_{name.upper()}")
    found = None
    if env_path and Path(env_path).exists():
        found = Path(env_path)
    def _from_sdk():
        for sdk in _sdk_candidates():
            for sub in (name, f"platform-tools/{name}", f"emulator/{name}"):
                for cand_name in {sub, sub + ".exe" if platform.system() == "Windows" else sub}:
                    p = sdk / cand_name
                    if p.is_file():
                        return p
        return None

    def _from_path():
        which = shutil.which(name) or (shutil.which(exe) if exe != name else None)
        return Path(which) if which else None

    if not found:
        # adb/emulator: prefer the SDK's own copies so the hub's adb server
        # matches the emulator's bundled adb (a stale PATH adb makes the
        # device flap to "offline"). scrcpy stays PATH-first (not SDK tool).
        if name in ("adb", "emulator"):
            found = _from_sdk() or _from_path()
        else:
            found = _from_path() or _from_sdk()
    info = {"name": name, "found": bool(found), "path": str(found) if found else None,
            "version": None, "hint": _hint_for(name)}
    if found and name in ("adb", "emulator", "scrcpy"):
        try:
            arg = "-V" if name == "adb" else "--version"
            out = _run([str(found), arg], timeout=10)
            first = (out.get("stdout") or out.get("stderr") or "").strip().splitlines()
            info["version"] = first[0] if first else None
        except Exception:
            pass
    return info


def _hint_for(name: str) -> str:
    if name == "adb":
        return "Install Android SDK Platform-Tools (or Android Studio), or set APKVERSE_ADB."
    if name == "emulator":
        return "Install the Android Emulator via Android Studio SDK Manager, or set APKVERSE_EMULATOR."
    if name == "scrcpy":
        return "Optional: install scrcpy for a desktop window (genymobile/scrcpy releases)."
    return ""


def _run(cmd, timeout=60):
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        return {"ok": proc.returncode == 0, "returncode": proc.returncode,
                "stdout": (proc.stdout or "")[-8000:], "stderr": (proc.stderr or "")[-8000:],
                "error": None}
    except FileNotFoundError as exc:
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": "", "error": str(exc)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": -2, "stdout": "", "stderr": "",
                "error": f"timed out after {timeout}s: {' '.join(map(str, cmd[:3]))}…"}


def adb_path() -> str | None:
    return find_tool("adb")["path"]


def emulator_path() -> str | None:
    return find_tool("emulator")["path"]


def list_devices() -> list:
    adb = adb_path()
    if not adb:
        return []
    res = _run([adb, "devices", "-l"], timeout=15)
    devices = []
    for line in (res.get("stdout") or "").splitlines()[1:]:
        parts = line.split()
        # Include booting ("offline") devices too, so the UI shows progress
        # instead of nothing until the boot fully completes.
        if len(parts) >= 2:
            entry = {"serial": parts[0], "state": parts[1], "model": None, "product": None}
            for token in parts[2:]:
                if token.startswith("model:"):
                    entry["model"] = token.split(":", 1)[1].replace("_", " ")
                if token.startswith("product:"):
                    entry["product"] = token.split(":", 1)[1]
            devices.append(entry)
    return devices


def resolve_serial(serial: str | None) -> str | None:
    if serial:
        return serial
    devices = list_devices()
    ready = [d for d in devices if d.get("state") == "device"]
    if ready:
        return ready[0]["serial"]
    return devices[0]["serial"] if devices else None


def _adb(*args, serial=None, timeout=120):
    adb = adb_path()
    if not adb:
        return {"ok": False, "error": "adb not found — see system hints", "stdout": "", "stderr": ""}
    cmd = [adb]
    if serial:
        cmd += ["-s", serial]
    cmd += list(args)
    return _run(cmd, timeout=timeout)


def _restart_audioserver(serial) -> bool:
    """Best-effort reset of the guest audio server (needs emulator root).

    The goldfish audio HAL can wedge after boot: media streams stutter for
    a few seconds, then go silent while video continues and short
    notification sounds still play. Restarting audioserver clears that
    state. Silently skipped when adb/root is unavailable."""
    adb = adb_path()
    if not adb or not serial:
        return False
    try:
        res = _run([adb, "-s", serial, "root"], timeout=15)
        text = ((res.get("stdout") or "") + (res.get("stderr") or "")).lower()
        if "cannot" in text or "error" in text:
            return False
        time.sleep(2)  # adbd restarts as root; device reappears shortly
        r1 = _adb("shell", "stop", "audioserver", serial=serial, timeout=15)
        time.sleep(1)
        r2 = _adb("shell", "start", "audioserver", serial=serial, timeout=15)
        return bool(r1.get("ok") and r2.get("ok"))
    except Exception:
        return False


# Preinstalled apps that burn guest CPU in the background (GMS neighbours,
# Google app, Device Intelligence, unused media apps). Lean guest mode
# disable-user's them reversibly: starved guest threads are what wedge
# the virtio-snd audio stream and trip "not responding" dialogs, so
# freeing CPU protects audio/UI instead of trading one for the other.
LEAN_GUEST_PACKAGES = [
    "com.google.android.youtube",
    "com.google.android.videos",
    "com.google.android.apps.books",
    "com.google.android.apps.tachyon",
    "com.google.android.apps.podcasts",
    "com.google.android.googlequicksearchbox",
    "com.google.android.as",
]


def set_lean_guest(serial=None, enable: bool = True) -> dict:
    """Disable (or re-enable) background-heavy preinstalled apps and
    toggle location services. Reversible; never touches Play Store,
    Play services, Chrome/WebView, or user-installed apps."""
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected",
                "lean_guest": bool(enable)}
    results: dict[str, bool] = {}
    for pkg in LEAN_GUEST_PACKAGES:
        args = ["shell", "pm", "disable-user" if enable else "enable"]
        if enable:
            args += ["--user", "0"]
        args.append(pkg)
        try:
            res = _adb(*args, serial=serial, timeout=20)
            results[pkg] = bool(res.get("ok"))
        except Exception:
            results[pkg] = False
    try:
        loc = _adb("shell", "settings", "put", "secure", "location_mode",
                   "0" if enable else "3", serial=serial, timeout=15)
        loc_ok = bool(loc.get("ok"))
    except Exception:
        loc_ok = False
    return {"ok": all(results.values()) and loc_ok, "serial": serial,
            "lean_guest": bool(enable), "packages": results,
            "location_mode_ok": loc_ok}


def apply_guest_tweaks(serial=None, show_soft_keyboard: bool = True,
                       display_preset: str = "720p",
                       lean_guest: bool = False) -> dict:
    """Apply persistent in-guest fixes after boot (idempotent).

    - show_ime_with_hard_keyboard: Android hides the on-screen keyboard
      whenever it thinks a hardware keyboard is attached — the emulator
      always reports one. With show_soft_keyboard=1 the IME appears anyway
      (stored in /data, survives cold boots); with 0 it stays hidden so the
      user's physical keyboard drives the emulator window directly.
    - animations off: software rendering on a dual-core host feels far more
      responsive without window/transition animation scales.
    - media stream (3) volume: if it reads 0, raise it — video apps play to
      STREAM_MUSIC, and a zeroed media stream is silent no matter what the
      ringtone volume says.
    - background load: always-on Wi-Fi scans off (they storm the wifi
      service on a 2-core guest) and the cached-apps freezer on, so idle
      apps stay parked instead of waking threads (fewer "not responding"
      stalls while a heavy app runs).
    - audioserver restart (best effort, needs root): clears a wedged
      goldfish audio HAL behind "media stutters, then silence".
    - lean guest (optional): disable background-heavy preinstalled apps
      and turn location off, freeing guest CPU so audio/UI threads are
      not starved (starvation is the wedge/ANR trigger).
    """
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected"}
    commands = [
        ("shell", "settings", "put", "secure", "show_ime_with_hard_keyboard",
         "1" if show_soft_keyboard else "0"),
        ("shell", "settings", "put", "global", "window_animation_scale", "0"),
        ("shell", "settings", "put", "global", "transition_animation_scale", "0"),
        ("shell", "settings", "put", "global", "animator_duration_scale", "0"),
        ("shell", "settings", "put", "global", "wifi_scan_always_enabled", "0"),
        ("shell", "settings", "put", "global", "cached_apps_freezer_enabled", "1"),
    ]
    # Logical display override matching the AVD hardware preset (persists in
    # /data across reboots; `wm size reset` would clear it). This enlarges
    # the rendered UI immediately on a running emulator; the matching
    # config.ini patch at start keeps the physical panel in sync.
    _dw, _dh, _dd = _display_preset_values(display_preset)
    commands += [
        ("shell", "wm", "size", f"{_dw}x{_dh}"),
        ("shell", "wm", "density", str(_dd)),
    ]
    results = []
    ok = True
    for cmd in commands:
        res = _adb(*cmd, serial=serial, timeout=15)
        ok = ok and bool(res["ok"])
        results.append({"command": " ".join(cmd[1:]), "ok": res["ok"],
                        "detail": _last_line(res)})

    def _media_level() -> int | None:
        res = _adb("shell", "media", "volume", "--get", "--stream", "3",
                   serial=serial, timeout=15)
        text = (res.get("stdout") or "") + (res.get("stderr") or "")
        m = re.search(r"(?:is|:)\s*(\d+)", text)
        return int(m.group(1)) if m else None

    media_level = _media_level()
    media_ok = media_level is not None and media_level > 0
    if not media_ok:
        set_res = _adb("shell", "media", "volume", "--show", "--stream", "3",
                       "--set", "12", serial=serial, timeout=15)
        media_level = _media_level()
        media_ok = bool(set_res["ok"]) or (media_level or 0) > 0

    audio_restarted = _restart_audioserver(serial)
    lean_result = None
    if lean_guest:
        try:
            lean_result = set_lean_guest(serial, enable=True)
        except Exception:
            lean_result = None
    ime_res = _adb("shell", "settings", "get", "secure",
                   "show_ime_with_hard_keyboard", serial=serial, timeout=15)
    default_res = _adb("shell", "settings", "get", "secure",
                       "default_input_method", serial=serial, timeout=15)
    return {"ok": ok and media_ok, "serial": serial, "results": results,
            "soft_keyboard": bool(show_soft_keyboard), "media_level": media_level,
            "audioserver_restarted": audio_restarted,
            "lean_guest": lean_result,
            "display_preset": (display_preset or "720p").strip().lower(),
            "display_width": _dw, "display_height": _dh,
            "show_ime_with_hard_keyboard": (ime_res.get("stdout") or "").strip(),
            "default_input_method": (default_res.get("stdout") or "").strip()}


def diagnose_audio(serial=None) -> dict:
    """Snapshot of the guest audio routing (for silence troubleshooting):
    stream volumes/output device/focus from `dumpsys audio`, plus the
    AudioFlinger output summary (look for offload/direct streams there)."""
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected", "text": ""}
    parts: list[str] = []
    res = _adb("shell", "dumpsys", "audio", serial=serial, timeout=30)
    text = res.get("stdout") or ""
    keywords = ("volume", "stream", "output", "focus", "device",
                "offload", "muted", "cur:", "state:")
    keep = [ln.rstrip() for ln in text.splitlines()
            if any(k in ln.lower() for k in keywords)]
    parts.append(f"--- dumpsys audio ({len(keep)} relevant lines) ---")
    parts.extend(keep[:160] if keep else ["(no audio dump lines captured)"])
    res = _adb("shell", "dumpsys", "media.audio_flinger", serial=serial, timeout=30)
    text = res.get("stdout") or ""
    fkeys = ("output thread", "fastmixer", "standby", "samplerate",
             "channel count", "channel mask", "format:", "output devices",
             "active tracks", "frames written", "hal version", "error")
    fkeep = [ln.rstrip() for ln in text.splitlines()
             if any(k in ln.lower() for k in fkeys)]
    parts.append(f"--- media.audio_flinger ({len(fkeep)} relevant lines) ---")
    parts.extend(fkeep[:120] if fkeep else ["(no output-thread lines captured)"])
    # Host side: QEMU backend init/stream failures land in emulator.log,
    # not in guest dumpsys — decisive when the HAL reports pcmWrite I/O
    # errors (guest routing can be perfect while the host stream is dead).
    log_text = _log_tail(_emulator_log_path(), 500)
    ekeys = ("audio", "wasapi", "directsound", "dsound", "sdl",
             "virtio-snd", "qemu_audio", "failed to open")
    ekeep = [ln.rstrip() for ln in log_text.splitlines()
             if any(k in ln.lower() for k in ekeys)]
    parts.append(f"--- emulator.log audio lines ({len(ekeep)} of last 500) ---")
    parts.extend(ekeep[-40:] if ekeep else
                 ["(none — host backend reported no audio errors)"])
    try:
        res = _adb("shell", "dumpsys", "cpuinfo", serial=serial, timeout=20)
        parts.append("--- cpuinfo (top, %CPU) ---")
        parts.extend((res.get("stdout") or "").splitlines()[:18] or ["(empty)"])
    except Exception:
        parts.append("--- cpuinfo (unavailable) ---")
    if _last_audio_repair:
        when = time.strftime("%H:%M:%S",
                             time.localtime(_last_audio_repair.get("time", 0)))
        parts.append(f"--- last auto speaker repair: {when} via "
                     f"{_last_audio_repair.get('method')} ---")
    return {"ok": True, "serial": serial, "text": "\n".join(parts)}


def _media_dispatch(serial, action: str) -> bool:
    """Send a media-session command (pause/play/...) without root."""
    try:
        res = _adb("shell", "cmd", "media_session", "dispatch", action,
                   serial=serial, timeout=15)
        return bool(res.get("ok"))
    except Exception:
        return False


def _focus_package(serial) -> str | None:
    """Package currently holding audio focus (top of the focus stack)."""
    try:
        res = _adb("shell", "dumpsys", "audio", serial=serial, timeout=30)
        text = res.get("stdout") or ""
    except Exception:
        return None
    m = re.search(r"-- pack:\s*([A-Za-z0-9_.]+)", text)
    return m.group(1) if m else None


def _count_pcm_write_failures(text: str) -> int:
    return sum(1 for ln in (text or "").splitlines() if "pcm_writei failed" in ln)


def _repair_silent_stream(serial, attempt: int = 0) -> str:
    """Recover a wedged virtio-snd playback stream (root-free).

    Research (MobileBoost kernel analysis; NapReceiver CI measurements):
    the API 35/36 image's Linux 6.6 virtio-snd driver permanently kills
    the playback stream when all 4 buffers complete between guest
    position checks (a ~32 ms 'full lap' during any host/guest stall) —
    the HAL then logs pcm_writei I/O errors ~10x/s until the stream is
    CLOSED. AudioFlinger closes it on standby, so pause -> standby ->
    play reopens a fresh stream (attempt 0, gentle). If the wedge
    persists (starved guest re-misses laps instantly), escalate to
    force-stop + relaunch of the focus app (attempt >= 1, strong;
    adb shell may force-stop without root)."""
    if attempt == 0 and _media_dispatch(serial, "pause"):
        time.sleep(4)  # let the output thread standby and close the stream
        _media_dispatch(serial, "play")
        return "media pause/resume"
    pkg = _focus_package(serial)
    if pkg:
        _adb("shell", "am", "force-stop", pkg, serial=serial, timeout=15)
        _adb("shell", "monkey", "-p", pkg, "-c",
             "android.intent.category.LAUNCHER", "1", serial=serial, timeout=20)
        return f"force-stop+relaunch {pkg}"
    if _media_dispatch(serial, "pause"):
        time.sleep(4)
        _media_dispatch(serial, "play")
        return "media pause/resume"
    return "none available"


def _log_note(msg: str):
    try:
        path = _emulator_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", errors="ignore") as fh:
            fh.write(f"[apkverse] {msg}\n")
    except Exception:
        pass


_watchdog_stop = threading.Event()
_watchdog_thread: threading.Thread | None = None
_last_audio_repair: dict = {}


def _audio_watchdog_loop():
    """Detect the virtio-snd EIO burst in logcat and auto-repair the
    wedged playback stream (see `_repair_silent_stream`). A healthy
    stream close logs 1-3 such lines; a dead stream logs ~10/s, so a
    tail count >= 8 within the last 200 lines means sustained death."""
    last_repair = 0.0
    attempts = 0  # per-episode escalation: 0 gentle, then strong repairs
    while not _watchdog_stop.is_set():
        _watchdog_stop.wait(3)
        if _watchdog_stop.is_set():
            break
        try:
            serial = resolve_serial(None)
            if not serial:
                attempts = 0
                continue
            res = _adb("shell", "logcat", "-d", "-t", "200",
                       serial=serial, timeout=20)
            count = _count_pcm_write_failures(res.get("stdout") or "")
            now = time.time()
            if count < 8:
                attempts = 0  # episode over: stream healthy again
                continue
            if now - last_repair <= 25:
                continue
            method = _repair_silent_stream(serial, attempts)
            last_repair = now
            _last_audio_repair.update({"time": now, "method": method,
                                        "serial": serial})
            _log_note(f"audio watchdog: pcmWrite EIO burst ({count} in "
                      f"log tail) -> repair via {method} (attempt {attempts})")
            attempts = attempts + 1 if attempts < 2 else 0
        except Exception:
            continue


def _start_audio_watchdog():
    global _watchdog_thread
    if _watchdog_thread is not None and _watchdog_thread.is_alive():
        return
    _watchdog_stop.clear()
    _watchdog_thread = threading.Thread(target=_audio_watchdog_loop,
                                        daemon=True, name="apkverse-audio-watchdog")
    _watchdog_thread.start()


def _stop_audio_watchdog():
    _watchdog_stop.set()


def reset_audio(serial=None) -> dict:
    """Reset the guest speaker stream now (mid-session, root-free first).

    Ladder: audioserver restart (rooted images) -> media pause/standby/
    play -> force-stop+relaunch of the focus app. See
    `_repair_silent_stream` for why the stream wedges."""
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected"}
    if _restart_audioserver(serial):
        return {"ok": True, "serial": serial, "method": "audioserver-restart",
                "audioserver_restarted": True,
                "detail": "speaker service restarted — press play again in the app"}
    method = _repair_silent_stream(serial)
    if method != "none available":
        return {"ok": True, "serial": serial, "method": method,
                "audioserver_restarted": False,
                "detail": ("speaker stream reset — press play again if "
                           "playback did not resume")}
    return {"ok": False, "serial": serial, "method": method,
            "audioserver_restarted": False,
            "detail": "could not reset the speaker stream (media dispatch "
                      "unavailable and no focus app found)"}


def wait_for_boot_completed(serial, timeout=120, show_soft_keyboard: bool = True,
                            display_preset: str = "720p",
                            lean_guest: bool = False) -> bool:
    """Poll until Android reports boot completed. adb shows the device long
    before the OS is ready; during boot shell commands fail with
    "device offline" (adbd restarts several times)."""
    deadline = time.time() + timeout
    adb = adb_path()
    while time.time() < deadline:
        res = _adb("shell", "getprop", "sys.boot_completed", serial=serial, timeout=10)
        if (res.get("stdout") or "").strip() == "1":
            try:
                apply_guest_tweaks(serial, show_soft_keyboard=show_soft_keyboard,
                                   display_preset=display_preset,
                                   lean_guest=lean_guest)
            except Exception:
                pass
            return True
        err = ((res.get("stderr") or "") + (res.get("error") or "")).lower()
        if adb and "offline" in err:
            _run([adb, "reconnect"], timeout=10)
        time.sleep(3)
    return False


def list_installed(serial=None) -> dict:
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected", "packages": []}
    res = _adb("shell", "pm", "list", "packages", "-3", serial=serial, timeout=30)
    pkgs = []
    for line in (res.get("stdout") or "").splitlines():
        line = line.strip()
        if line.startswith("package:"):
            pkgs.append(line.split(":", 1)[1])
    return {"ok": res["ok"], "serial": serial, "packages": sorted(pkgs),
            "error": res.get("error") or (None if res["ok"] else (res.get("stderr") or "pm failed"))}


def install_apk(stored_path: Path, serial=None, show_soft_keyboard: bool = True,
                display_preset: str = "720p", lean_guest: bool = False) -> dict:
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected", "detail": ""}
    if not wait_for_boot_completed(serial, show_soft_keyboard=show_soft_keyboard,
                                   display_preset=display_preset,
                                   lean_guest=lean_guest):
        return {"ok": False, "error": "device not ready (still booting/offline) after 120s",
                "serial": serial, "detail": "wait for the Android home screen, then retry"}
    name = stored_path.name.lower()
    suffix = stored_path.suffix.lower()
    if suffix == ".apk":
        res = _adb("install", "-r", str(stored_path), serial=serial, timeout=300)
        return {"ok": res["ok"], "serial": serial, "mode": "single",
                "detail": _last_line(res)}
    if suffix in (".apks", ".xapk", ".apkm") or _is_zip_with_splits(stored_path):
        return _install_bundle(stored_path, serial)
    return {"ok": False, "error": f"unsupported file type: {name}", "detail": ""}


def _is_zip_with_splits(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as zf:
            return sum(1 for n in zf.namelist() if n.lower().endswith(".apk")) > 1
    except Exception:
        return False


_NON_MATCHING_ABIS = ("arm64_v8a", "armeabi_v7a", "x86_64", "x86")


def _install_bundle(path: Path, serial: str) -> dict:
    res = _adb("shell", "getprop", "ro.product.cpu.abi", serial=serial, timeout=30)
    device_abi = (res.get("stdout") or "").strip()
    abi_token = device_abi.replace("-", "_") if device_abi else ""
    notes = []
    with zipfile.ZipFile(path) as zf:
        names = [n for n in zf.namelist() if n.lower().endswith(".apk")]
        if any(n.lower().endswith(".obb") for n in zf.namelist()):
            notes.append("Bundle contains OBB data — base app installed; OBB placed on device storage may still be required by the game.")
        if not names:
            return {"ok": False, "error": "bundle contains no .apk files", "detail": ""}
        extract_dir = path.with_suffix(".extract")
        extract_dir.mkdir(parents=True, exist_ok=True)
        chosen = []
        for n in names:
            base = Path(n).name
            # Skip splits for other ABIs when we know the device ABI.
            if abi_token and any(tok in base and tok != abi_token for tok in _NON_MATCHING_ABIS):
                continue
            target = extract_dir / base
            target.write_bytes(zf.read(n))
            chosen.append(str(target))
    if not chosen:
        return {"ok": False, "error": "no splits matched the device ABI", "detail": device_abi}
    if len(chosen) == 1:
        res = _adb("install", "-r", chosen[0], serial=serial, timeout=300)
        mode = "bundle-single"
    else:
        res = _adb("install-multiple", "-r", *chosen, serial=serial, timeout=300)
        mode = "bundle-multiple"
    detail = _last_line(res)
    if notes:
        detail = ("; ".join(notes) + (" | " if detail else "") + detail)
    return {"ok": res["ok"], "serial": serial, "mode": mode,
            "detail": detail, "device_abi": device_abi or None}


def _last_line(res: dict) -> str:
    text = (res.get("stdout") or "").strip() or (res.get("stderr") or "").strip()
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return lines[-1] if lines else (res.get("error") or "")


def _resolve_launch_component(package: str, serial) -> str | None:
    """Resolve the MAIN/LAUNCHER activity, falling back to LEANBACK_LAUNCHER
    (Android TV apps declare only the leanback category, so a plain
    LAUNCHER monkey launch finds nothing to start)."""
    for cat in ("android.intent.category.LAUNCHER",
                "android.intent.category.LEANBACK_LAUNCHER"):
        res = _adb("shell", "cmd", "package", "resolve-activity", "--brief",
                   "-a", "android.intent.action.MAIN", "-c", cat, package,
                   serial=serial, timeout=30)
        out = (res.get("stdout") or "") + (res.get("stderr") or "")
        matches = re.findall(r"[\w.]+/[\w.$]+", out)
        if matches:  # --brief prints the component as its own final line
            return matches[-1]
    return None


def launch_package(package: str, serial=None, show_soft_keyboard: bool = True,
                   display_preset: str = "720p", lean_guest: bool = False) -> dict:
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected"}
    if not wait_for_boot_completed(serial, show_soft_keyboard=show_soft_keyboard,
                                   display_preset=display_preset,
                                   lean_guest=lean_guest):
        return {"ok": False, "error": "device not ready (still booting/offline) after 120s",
                "serial": serial, "method": None, "component": None,
                "detail": "wait for the Android home screen, then retry"}
    component = _resolve_launch_component(package, serial)
    if component:
        res = _adb("shell", "am", "start", "-W", "-n", component,
                   serial=serial, timeout=60)
        out = (res.get("stdout") or "") + (res.get("stderr") or "")
        return {"ok": res["ok"] and "Status: ok" in out, "serial": serial,
                "method": "am start", "component": component,
                "detail": _last_line(res)}
    # Fallback: monkey resolves the launcher activity without a class name.
    res = _adb("shell", "monkey", "-p", package,
               "-c", "android.intent.category.LAUNCHER", "1",
               serial=serial, timeout=60)
    out = (res.get("stdout") or "") + (res.get("stderr") or "")
    return {"ok": res["ok"] and "Events injected: 1" in out, "serial": serial,
            "method": "monkey", "component": None, "detail": _last_line(res)}


def force_stop(package: str, serial=None) -> dict:
    """Force-stop an app (escape hatch for apps that trap navigation)."""
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected"}
    res = _adb("shell", "am", "force-stop", package, serial=serial, timeout=30)
    return {"ok": res["ok"], "serial": serial, "package": package,
            "detail": _last_line(res)}


KEYEVENTS = {
    "HOME": "3", "BACK": "4", "APP_SWITCH": "187",
    "VOLUME_UP": "24", "VOLUME_DOWN": "25", "POWER": "26",
    "MENU": "82", "ENTER": "66", "DPAD_UP": "19", "DPAD_DOWN": "20",
    "DPAD_LEFT": "21", "DPAD_RIGHT": "22", "DPAD_CENTER": "23",
}


def send_keyevent(key: str, serial=None) -> dict:
    key_name = (key or "").upper()
    code = KEYEVENTS.get(key_name)
    if code is None:
        return {"ok": False, "error": f"unknown key: {key}"}
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected"}
    if key_name in ("VOLUME_UP", "VOLUME_DOWN"):
        # Drive STREAM_MUSIC (video/audio apps) directly and show the volume
        # UI; a plain VOLUME_* keyevent can be swallowed by fullscreen apps
        # or routed to the ring/voice stream instead.
        adj = "raise" if key_name == "VOLUME_UP" else "lower"
        res = _adb("shell", "media", "volume", "--show", "--stream", "3",
                   "--adj", adj, serial=serial, timeout=30)
        if res["ok"]:
            return {"ok": True, "serial": serial, "key": key_name, "code": code,
                    "method": "media-volume", "detail": _last_line(res)}
    res = _adb("shell", "input", "keyevent", code, serial=serial, timeout=30)
    return {"ok": res["ok"], "serial": serial, "key": key_name, "code": code,
            "method": "keyevent", "detail": _last_line(res)}


def set_rotation(landscape: bool, serial=None) -> dict:
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected"}
    _adb("shell", "settings", "put", "system", "accelerometer_rotation", "0",
         serial=serial, timeout=30)
    res = _adb("shell", "settings", "put", "system", "user_rotation",
               "1" if landscape else "0", serial=serial, timeout=30)
    return {"ok": res["ok"], "serial": serial, "orientation": "landscape" if landscape else "portrait"}


def shell(command: str, serial=None, timeout=60) -> dict:
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected"}
    res = _adb("shell", command, serial=serial, timeout=timeout)
    return {**res, "serial": serial}


def logcat(serial=None, lines: int = 200) -> dict:
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected", "text": ""}
    res = _adb("logcat", "-d", "-t", str(max(10, min(lines, 2000))), serial=serial, timeout=60)
    return {"ok": res["ok"], "serial": serial, "text": res.get("stdout") or res.get("stderr") or "",
            "error": res.get("error")}


def snapshot_list(serial=None) -> dict:
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected", "text": ""}
    res = _adb("emu", "avsnapshot", "list", serial=serial, timeout=30)
    return {"ok": res["ok"], "serial": serial, "text": (res.get("stdout") or res.get("stderr") or "").strip(),
            "error": res.get("error")}


def snapshot_save(name: str, serial=None) -> dict:
    serial = resolve_serial(serial)
    if not serial:
        return {"ok": False, "error": "no device connected"}
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "_", name or "apkverse-save").strip("_") or "apkverse-save"
    res = _adb("emu", "avsnapshot", "save", clean, serial=serial, timeout=120)
    return {"ok": res["ok"], "serial": serial, "name": clean, "detail": _last_line(res),
            "error": res.get("error")}


# --------------------------------------------------------------------------
# Emulator / scrcpy process management
# --------------------------------------------------------------------------
_processes: dict = {}


MIN_EMULATOR_MEMORY_MB = 3072
MAX_EMULATOR_MEMORY_MB = 6144

# Guest display presets (width, height, density). 720p is the default:
# a real phone-class panel (not the HVGA 320x480 fallback some hand-made
# AVD configs end up with) without the render cost of 1080p under
# SwiftShader on a dual-core host.
DISPLAY_PRESETS = {
    "720p": (720, 1600, 320),
    "1080p": (1080, 2400, 420),
    "540p": (540, 1200, 240),
}


def _display_preset_values(name: str | None) -> tuple[int, int, int]:
    return DISPLAY_PRESETS.get((name or "").strip().lower(), DISPLAY_PRESETS["720p"])


def _clamp_memory_mb(memory_mb) -> int:
    """Keep the Google Play image in its stable RAM band (default 4096 MB).

    Below 3072 MB, Play services + System UI on this image repeatedly trip
    low-memory kills and ANR dialogs ("System UI isn't responding"). The
    ceiling leaves the 8 GB host room to breathe: too much guest RAM makes
    Windows itself page, which starves the guest vCPUs (and its audio
    threads) just as badly. Balance, not max-at-all-costs. (API 37+
    images enforce a 4 GB minimum inside the emulator itself.)
    """
    try:
        value = int(memory_mb)
    except (TypeError, ValueError):
        value = MIN_EMULATOR_MEMORY_MB
    return max(MIN_EMULATOR_MEMORY_MB, min(MAX_EMULATOR_MEMORY_MB, value))


_audio_help_cache: str | None = None


def _emulator_audio_help_text() -> str:
    global _audio_help_cache
    if _audio_help_cache is not None:
        return _audio_help_cache
    text = ""
    emu = emulator_path()
    if emu:
        try:
            res = _run([emu, "-help-audio"], timeout=10)
            text = ((res.get("stdout") or "") + (res.get("stderr") or "")).lower()
        except Exception:
            text = ""
    _audio_help_cache = text
    return text


def _probed_audio_backend(backend: str = "auto") -> str:
    """Windows audio backend name this emulator build actually offers
    (probed via `-help-audio`, never guessed), or "" if none match.
    "auto" prefers WASAPI, then DirectSound, then SDL."""
    if platform.system() != "Windows":
        return ""
    text = _emulator_audio_help_text()
    want = (backend or "auto").strip().lower()
    candidates = [want] if want != "auto" else ["wasapi", "directsound", "sdl"]
    for cand in candidates:
        if cand and cand in text:
            return cand
    return ""


def _host_audio_args(backend: str = "auto") -> list[str]:
    """Deprecated-but-harmless command-line flags, kept only when probed.
    Playback only: no `-audio-in` — the microphone path stays closed
    (see `_host_audio_env`)."""
    cand = _probed_audio_backend(backend)
    return ["-audio-out", cand] if cand else []


def _host_audio_env(backend: str = "auto") -> dict:
    """Force host-speaker routing through the documented QEMU backend env
    vars. The `-audio-out/-audio-in` flags are deprecated in current
    emulator builds (ignored with a warning, or rejected as unknown
    options), so flag-based selection can silently change nothing — the
    env vars are the supported mechanism. Input is forced to "none"
    (playback-only): opening the host mic alongside playback is a classic
    cause of media stutter-then-silence while notifications still play.
    The output backend is only set when probed as offered."""
    if platform.system() != "Windows":
        return {}
    env = {"QEMU_AUDIO_IN_DRV": "none"}
    cand = _probed_audio_backend(backend)
    if cand:
        env["QEMU_AUDIO_OUT_DRV"] = cand
    return env


def build_emulator_command(avd_name: str, gpu_mode: str = "auto", cores: int = 2,
                           memory_mb: int = MIN_EMULATOR_MEMORY_MB,
                           snapshot: str | None = None,
                           headless: bool = True, cold_boot: bool = False,
                           audio_backend: str = "auto") -> list:
    emu = emulator_path()
    if not emu:
        raise FileNotFoundError("Android Emulator not found — install via Android Studio SDK Manager")
    if gpu_mode not in ("auto", "host", "swiftshader_indirect", "off"):
        gpu_mode = "auto"
    # NOTE: no "-no-boot-animation" flag - emulator 37 removed it and exits
    # immediately with "unknown option" (code 1) when it is present.
    cmd = [emu, "-avd", avd_name, "-gpu", gpu_mode,
           "-cores", str(cores), "-memory", str(_clamp_memory_mb(memory_mb)),
           "-accel", "on"]
    cmd += _host_audio_args(audio_backend)
    if headless:
        cmd.append("-no-window")
    if snapshot:
        cmd += ["-snapshot", snapshot]
    elif cold_boot:
        # A quick-boot snapshot left behind by an abrupt shutdown can restore
        # a half-dead System UI on every boot. Cold-booting (load nothing,
        # save nothing) breaks that loop permanently; boots are slower.
        cmd += ["-no-snapshot-load", "-no-snapshot-save"]
    return cmd


def _emulator_log_path() -> Path:
    base = os.environ.get("APKVERSE_DATA")
    root = Path(base) if base else Path(__file__).resolve().parent.parent / "data"
    return root / "logs" / "emulator.log"


def _log_tail(path: Path, lines: int = 15) -> str:
    try:
        text = path.read_text(errors="replace").splitlines()
        return "\n".join(text[-lines:])
    except Exception:
        return ""


_emulator_log_handle = None


def _maximize_emulator_window(avd_name: str) -> bool:
    """Best-effort: maximize the emulator's main window (Windows only).

    The emulator window opens small on laptop screens; maximizing the MAIN
    window (not the Extended Controls one) makes the default display usable
    without touching guest resolution/performance settings.
    """
    if platform.system() != "Windows":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        candidates: list[tuple[int, int]] = []
        enum_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if not length:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value or ""
            low = title.lower()
            name = (avd_name or "").lower()
            if "android emulator" in low or (name and name in low):
                score = 0
                if name and name in low:
                    score += 2
                if "extended controls" in low:
                    score -= 5
                candidates.append((score, int(hwnd)))
            return True

        user32.EnumWindows(enum_type(_cb), 0)
        if not candidates:
            return False
        candidates.sort(reverse=True)
        user32.ShowWindow(candidates[0][1], 3)  # SW_MAXIMIZE
        return True
    except Exception:
        return False


def start_emulator(avd_name: str, gpu_mode="auto", cores=2,
                   memory_mb=MIN_EMULATOR_MEMORY_MB,
                   snapshot=None, headless=True, cold_boot=False,
                   fullscreen: bool = False, audio_backend: str = "auto",
                   display_preset: str = "720p", soft_keyboard: bool = True,
                   audio_watchdog: bool = True,
                   lean_guest: bool = False) -> dict:
    global _emulator_log_handle
    if "emulator" in _processes and _processes["emulator"].poll() is None:
        return {"ok": True, "already_running": True, "pid": _processes["emulator"].pid,
                "command": _processes["emulator"].args, "log": str(_emulator_log_path())}
    linked = _ensure_avd_hardware_links(avd_name)
    display_set = _ensure_avd_display(avd_name, display_preset)
    try:
        cmd = build_emulator_command(avd_name, gpu_mode, cores, memory_mb, snapshot, headless,
                                     cold_boot=cold_boot, audio_backend=audio_backend)
    except FileNotFoundError as exc:
        return {"ok": False, "error": str(exc), "log": str(_emulator_log_path())}
    # Pin SDK roots from the emulator's own location so the child finds the
    # SDK and AVDs regardless of how/where the hub itself was launched.
    env = dict(os.environ)
    emu = emulator_path()
    if emu:
        sdk_root = str(Path(emu).resolve().parent.parent)
        env["ANDROID_SDK_ROOT"] = sdk_root
        env["ANDROID_HOME"] = sdk_root
    # Force host-speaker routing via the documented QEMU env vars (the
    # -audio-out/-audio-in flags are deprecated in emulator 37, so the UI
    # backend choice previously changed nothing). Playback-only input.
    audio_env = _host_audio_env(audio_backend)
    env.update(audio_env)
    log_path = _emulator_log_path()
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        _emulator_log_handle = open(log_path, "ab")
        out_target = _emulator_log_handle
    except Exception:
        out_target = subprocess.DEVNULL
    try:
        kwargs = {"env": env}
        if platform.system() == "Windows":
            kwargs["creationflags"] = _CREATE_NO_WINDOW | _ABOVE_NORMAL_PRIORITY_CLASS
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, stdout=out_target, stderr=subprocess.STDOUT, **kwargs)
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "command": cmd,
                "log": str(log_path)}
    _processes["emulator"] = proc
    # Give it a moment: report instant exits (bad AVD name, missing hardware
    # acceleration, GPU init failure) with the tail of the emulator's log
    # instead of silently swallowing them (the old DEVNULL behaviour).
    time.sleep(2)
    if proc.poll() is not None:
        tail = _log_tail(log_path)
        hint = ""
        low = tail.lower()
        if "hypervisor driver is not installed" in low or "requires hardware acceleration" in low:
            hint = (" Hardware acceleration (WHPX) is not installed: open PowerShell as "
                    "Administrator and run: Enable-WindowsOptionalFeature -Online "
                    "-FeatureName HypervisorPlatform -All  (then reboot).")
        return {"ok": False,
                "error": f"emulator exited immediately (code {proc.returncode}).{hint}",
                "command": cmd, "log": str(log_path), "log_tail": tail}
    maximized = False
    if fullscreen and not headless:
        for _ in range(10):
            if _maximize_emulator_window(avd_name):
                maximized = True
                break
            time.sleep(0.5)
    # Apply guest tweaks automatically once boot completes, even if the
    # user never clicks Install/Launch (tapping app icons directly after
    # Start used to skip the media-volume/display/IME fixes entirely).
    def _boot_watch():
        try:
            wait_for_boot_completed(None, timeout=240,
                                    show_soft_keyboard=soft_keyboard,
                                    display_preset=display_preset,
                                    lean_guest=lean_guest)
        except Exception:
            pass
    threading.Thread(target=_boot_watch, daemon=True,
                     name="apkverse-boot-watch").start()
    if audio_watchdog:
        _start_audio_watchdog()
    return {"ok": True, "already_running": False, "pid": proc.pid, "command": cmd,
            "log": str(log_path), "maximized": maximized, "hardware_links": linked,
            "display_profile": display_set, "audio_env": audio_env}


def stop_emulator() -> dict:
    _stop_audio_watchdog()
    proc = _processes.get("emulator")
    stopped = False
    adb = adb_path()
    if adb:
        # Graceful quit first (releases the AVD lock cleanly).
        _run([adb, "emu", "kill"], timeout=10)
        time.sleep(1)
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=6)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    if proc is not None and proc.poll() is not None:
        stopped = True
    _processes.pop("emulator", None)
    return {"ok": True, "stopped": stopped, "log": str(_emulator_log_path())}


def _patch_avd_config(avd_name: str, wanted: dict) -> list[str]:
    """Set key=value pairs in an AVD's config.ini (stopped AVD only).
    Returns the keys that were changed/added."""
    clean = (avd_name or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", clean):
        return []
    avd_home = os.environ.get("ANDROID_AVD_HOME")
    base = Path(avd_home) if avd_home else Path.home() / ".android" / "avd"
    config = base / f"{clean}.avd" / "config.ini"
    if not config.is_file():
        return []
    try:
        lines = config.read_text(errors="replace").splitlines()
    except OSError:
        return []
    seen: set[str] = set()
    changed: list[str] = []
    out: list[str] = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line else ""
        if key in wanted:
            seen.add(key)
            newline = f"{key}={wanted[key]}"
            if line.strip() != newline:
                changed.append(key)
            out.append(newline)
        else:
            out.append(line)
    for key, value in wanted.items():
        if key not in seen:
            out.append(f"{key}={value}")
            changed.append(key)
    if changed:
        try:
            config.write_text("\n".join(out) + "\n", encoding="ascii", errors="ignore")
        except OSError:
            return []
    return changed


def _ensure_avd_hardware_links(avd_name: str) -> list[str]:
    """Force the host<->guest hardware links in config.ini (stopped AVD):
    physical keyboard forwarding (hw.keyboard) + speaker playback
    (hw.audioOutput). Mic input is deliberately OFF: microphone passthrough
    opens the host audio device twice and is a classic cause of media
    stutter-then-silence (notifications still play), so apps get clean,
    sustained playback through the speakers. An AVD created with
    hw.keyboard=no can never use the host keyboard no matter what the
    guest settings say."""
    return _patch_avd_config(avd_name, {
        "hw.keyboard": "yes",
        "hw.audioOutput": "yes",
        "hw.audioInput": "no",
    })


def _ensure_avd_display(avd_name: str, preset: str = "720p") -> list[str]:
    """Pin the AVD's physical LCD profile (hw.lcd.*) to the selected preset.
    Some hand-made AVD configs fall back to HVGA 320x480; this replaces that
    with a real phone panel. Only the stopped AVD's config is touched."""
    width, height, density = _display_preset_values(preset)
    return _patch_avd_config(avd_name, {
        "hw.lcd.width": str(width),
        "hw.lcd.height": str(height),
        "hw.lcd.density": str(density),
    })


def reset_avd_snapshots(avd_name: str) -> dict:
    """Delete quick-boot snapshot state (repair for wedged System UI loops).

    Only snapshot files are removed; installed apps and /data are untouched.
    The emulator must be stopped first (the hub tracks its own child).
    """
    proc = _processes.get("emulator")
    if proc is not None and proc.poll() is None:
        return {"ok": False, "error": "stop the emulator first, then clear snapshots"}
    clean = (avd_name or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", clean):
        return {"ok": False, "error": f"invalid AVD name: {avd_name!r}"}
    avd_home = os.environ.get("ANDROID_AVD_HOME")
    base = Path(avd_home) if avd_home else Path.home() / ".android" / "avd"
    avd_dir = base / f"{clean}.avd"
    removed: list[str] = []
    try:
        snapshots = avd_dir / "snapshots"
        if snapshots.is_dir():
            shutil.rmtree(snapshots)
            removed.append(str(snapshots))
        choice = avd_dir / "quickbootChoice.ini"
        if choice.is_file():
            choice.unlink()
            removed.append(str(choice))
    except OSError as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "avd_name": clean}
    return {"ok": True, "avd_name": clean, "dir": str(avd_dir), "removed": removed}


def launch_scrcpy(serial=None, package: str | None = None, max_size: int = 1024) -> dict:
    info = find_tool("scrcpy")
    if not info["found"]:
        return {"ok": False, "error": "scrcpy not found", "hint": info["hint"]}
    serial = resolve_serial(serial)
    cmd = [info["path"]]
    if serial:
        cmd += ["-s", serial]
    cmd += ["-m", str(max_size)]
    if package:
        cmd += ["--start-app", package]
    try:
        kwargs = {}
        if platform.system() != "Windows":
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, **kwargs)
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "command": cmd}
    _processes[f"scrcpy:{serial}"] = proc
    return {"ok": True, "pid": proc.pid, "command": cmd, "serial": serial}


def check_virtualization() -> dict:
    """Best-effort host virtualization detection (Windows/Linux/macOS)."""
    system = platform.system()
    if system == "Linux":
        try:
            cpuinfo = Path("/proc/cpuinfo").read_text(errors="ignore")
        except OSError:
            cpuinfo = ""
        flags = set(re.findall(r"\b(vmx|svm)\b", cpuinfo))
        kvm = Path("/dev/kvm").exists()
        return {"platform": system, "cpu_flags": sorted(flags), "kvm_device": kvm,
                "likely_enabled": bool(flags and kvm),
                "detail": "Needs vmx/svm CPU flag and /dev/kvm access."}
    if system == "Windows":
        res = _run(["systeminfo"], timeout=30)
        text = (res.get("stdout") or "") + (res.get("stderr") or "")
        m = re.search(r"Virtualization Enabled In Firmware:\s*(\w+)", text, re.I)
        m2 = re.search(r"VM Monitor Mode Extensions:\s*(\w+)", text, re.I)
        enabled = (m.group(1).lower() == "yes") if m else None
        return {"platform": system, "firmware_enabled": enabled,
                "vm_monitor_extensions": m2.group(1) if m2 else None,
                "likely_enabled": enabled,
                "detail": "Enable Intel VT-x in BIOS, then re-check in Task Manager → Performance → CPU."}
    if system == "Darwin":
        return {"platform": system, "likely_enabled": True,
                "detail": "macOS uses Hypervisor.framework; Apple Silicon is always virtualization-capable."}
    return {"platform": system, "likely_enabled": None, "detail": "unknown platform"}
