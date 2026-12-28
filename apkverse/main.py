"""APKverse — private, local-first 'phone inside a website' hub.

Run:  uvicorn apkverse.main:app --host 127.0.0.1 --port 8799
Then open http://localhost:8799 in your browser (same PC, no account).

Scope (by design): one user, your machine, APK files you legally hold.
No multi-user accounts, no uploads to the internet, no DRM circumvention.
Streaming itself is delegated to battle-tested open-source tools
(ws-scrcpy-plus in a browser, or desktop scrcpy); this server is the
library / analysis / device-control brain around them.
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import sys
import time
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import devices
from .apkanalyzer import analyse_bytes
from .db import Store

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("APKVERSE_DATA") or (BASE_DIR.parent / "data"))
UPLOAD_DIR = DATA_DIR / "uploads"
STATIC_DIR = BASE_DIR / "static"
DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

store = Store(DATA_DIR / "apkverse.db")

DEFAULT_SETTINGS = {
    "stream_url": "http://localhost:8000",
    "avd_name": "apkverse",
    "gpu_mode": "auto",
    "emulator_cores": "2",
    "emulator_memory": "4096",
    "cold_boot": "true",
    "emulator_fullscreen": "true",
    "soft_keyboard": "true",
    "audio_backend": "auto",
    "audio_watchdog": "true",
    "lean_guest": "false",
    "display_preset": "720p",
    "headless": "false",
}

app = FastAPI(title="APKverse (private)", version="1.0.0")


def settings() -> dict:
    merged = dict(DEFAULT_SETTINGS)
    merged.update(store.all_settings())
    # Older installs saved 2048 MB, which makes the Google Play image's
    # System UI ANR-loop under memory pressure. Coerce into the stable band
    # (the form re-saves the corrected value on the next emulator start).
    try:
        mem = int(merged.get("emulator_memory"))
    except (TypeError, ValueError):
        mem = devices.MIN_EMULATOR_MEMORY_MB
    merged["emulator_memory"] = str(
        max(devices.MIN_EMULATOR_MEMORY_MB, min(devices.MAX_EMULATOR_MEMORY_MB, mem)))
    return merged


def _soft_keyboard(payload=None) -> bool:
    """On-screen keyboard with hardware keyboard attached (guest setting).

    True (default): soft IME pops up in text fields.
    False: physical-keyboard-only mode — hide the IME, type directly in the
    focused emulator window.
    """
    if payload is not None and getattr(payload, "soft_keyboard", None) is not None:
        return bool(payload.soft_keyboard)
    return settings().get("soft_keyboard") != "false"


def _display_preset(payload=None) -> str:
    """Guest display preset (720p default). Payload wins, then the saved
    setting; unknown values fall back to 720p inside devices.py."""
    val = getattr(payload, "display_preset", None) if payload is not None else None
    if val:
        return str(val)
    return str(settings().get("display_preset") or "720p")


def _audio_backend(payload=None) -> str:
    """Host audio backend (auto default). Payload wins, then the setting."""
    val = getattr(payload, "audio_backend", None) if payload is not None else None
    if val:
        return str(val)
    return str(settings().get("audio_backend") or "auto")


def _audio_watchdog(payload=None) -> bool:
    """Auto-repair for wedged virtio-snd playback streams (on by default)."""
    if payload is not None and getattr(payload, "audio_watchdog", None) is not None:
        return bool(payload.audio_watchdog)
    return settings().get("audio_watchdog") != "false"


def _lean_guest(payload=None) -> bool:
    """Lean guest mode (opt-in): disable background-heavy preinstalled
    apps + location off, applied at boot and on device actions."""
    if payload is not None and getattr(payload, "lean_guest", None) is not None:
        return bool(payload.lean_guest)
    return settings().get("lean_guest") == "true"


def _safe_int(value, fallback):
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class SettingsIn(BaseModel):
    stream_url: str | None = None
    avd_name: str | None = None
    gpu_mode: str | None = None
    emulator_cores: int | None = None
    emulator_memory: int | None = None
    cold_boot: bool | None = None
    emulator_fullscreen: bool | None = None
    soft_keyboard: bool | None = None
    audio_backend: str | None = None
    display_preset: str | None = None
    audio_watchdog: bool | None = None
    lean_guest: bool | None = None
    headless: bool | None = None


class AppPatch(BaseModel):
    trial_status: str | None = None
    trial_note: str | None = None
    label: str | None = None


class DeviceAction(BaseModel):
    serial: str | None = None
    package: str | None = None
    key: str | None = None
    command: str | None = None
    landscape: bool | None = None
    snapshot: str | None = None
    name: str | None = None
    max_size: int | None = None
    soft_keyboard: bool | None = None
    display_preset: str | None = None
    audio_watchdog: bool | None = None
    lean_guest: bool | None = None
    enable: bool | None = None


class EmulatorStart(BaseModel):
    avd_name: str | None = None
    gpu_mode: str | None = None
    snapshot: str | None = None
    headless: bool | None = None
    cold_boot: bool | None = None
    emulator_fullscreen: bool | None = None
    audio_backend: str | None = None
    display_preset: str | None = None
    soft_keyboard: bool | None = None
    audio_watchdog: bool | None = None
    lean_guest: bool | None = None


# ---------------------------------------------------------------------------
# Meta / system
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health():
    return {"ok": True, "service": "APKverse", "time": time.time()}


@app.get("/api/system")
def system_info():
    cfg = settings()
    tools = {name: devices.find_tool(name) for name in ("adb", "emulator", "scrcpy")}
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "data_dir": str(DATA_DIR),
        "tools": tools,
        "virtualization": devices.check_virtualization(),
        "devices": devices.list_devices(),
        "settings": cfg,
        "ws_scrcpy_hint": (
            "Browser streaming: run ws-scrcpy-plus (Docker) or the original ws-scrcpy, "
            "then point Stream URL at it. Example: docker run -p 8000:8000 with "
            "adb connected to your emulator (adb tcpip / adb connect host:5555)."
        ),
    }


@app.get("/api/settings")
def get_settings():
    return settings()


@app.post("/api/settings")
def update_settings(payload: SettingsIn):
    for key, value in payload.model_dump(exclude_none=True).items():
        if isinstance(value, bool):
            value = "true" if value else "false"
        store.set_setting(key, value)
    return settings()


# ---------------------------------------------------------------------------
# APK library
# ---------------------------------------------------------------------------
ALLOWED_SUFFIXES = {".apk", ".apks", ".xapk", ".apkm", ".aab"}


def _sanitize(name: str) -> str:
    name = Path(name).name
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "app.apk"
    return name


@app.get("/api/apps")
def list_apps():
    return {"apps": store.list_apps()}


@app.post("/api/apps/upload")
async def upload_app(file: UploadFile = File(...)):
    filename = _sanitize(file.filename or "app.apk")
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(422, f"Unsupported file type '{suffix}'. Use .apk/.apks/.xapk/.apkm")
    data = await file.read()
    if not data:
        raise HTTPException(422, "Empty file")
    sha = hashlib.sha256(data).hexdigest()
    info = analyse_bytes(data, filename)
    stored = UPLOAD_DIR / f"{sha[:12]}_{filename}"
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    if not stored.exists():
        stored.write_bytes(data)
    app_record = store.add_app(
        filename=filename, stored_path=stored, sha256=sha,
        size_bytes=len(data), info=info,
    )
    return {"app": app_record}


@app.get("/api/apps/{app_id}")
def get_app(app_id: int):
    rec = store.get_app(app_id)
    if not rec:
        raise HTTPException(404, "app not found")
    return {"app": rec}


@app.patch("/api/apps/{app_id}")
def patch_app(app_id: int, payload: AppPatch):
    rec = store.update_app(app_id, **payload.model_dump(exclude_none=True))
    if not rec:
        raise HTTPException(404, "app not found")
    return {"app": rec}


@app.delete("/api/apps/{app_id}")
def delete_app(app_id: int, uninstall: bool = Query(False), serial: str | None = None):
    rec = store.get_app(app_id)
    if not rec:
        raise HTTPException(404, "app not found")
    if uninstall and rec.get("package"):
        devices.shell(f"pm uninstall {rec['package']}", serial=serial, timeout=60)
    path = Path(rec["stored_path"])
    try:
        if path.is_file():
            path.unlink()
        extract_dir = path.with_suffix(".extract")
        if extract_dir.is_dir():
            shutil.rmtree(extract_dir, ignore_errors=True)
    except OSError:
        pass
    store.delete_app(app_id)
    return {"ok": True, "deleted": app_id}


@app.post("/api/apps/{app_id}/install")
def install_app(app_id: int, payload: DeviceAction | None = None):
    rec = store.get_app(app_id)
    if not rec:
        raise HTTPException(404, "app not found")
    path = Path(rec["stored_path"])
    if not path.is_file():
        raise HTTPException(404, "stored APK file missing on disk")
    serial = payload.serial if payload else None
    result = devices.install_apk(path, serial=serial, show_soft_keyboard=_soft_keyboard(payload),
                                 display_preset=_display_preset(payload),
                                 lean_guest=_lean_guest(payload))
    status = f"{'OK' if result.get('ok') else 'FAIL'}: {result.get('detail') or result.get('error') or ''}"
    store.update_app(app_id, last_install_status=status[:500])
    return {"result": result, "app": store.get_app(app_id)}


@app.post("/api/apps/{app_id}/launch")
def launch_app(app_id: int, payload: DeviceAction | None = None):
    rec = store.get_app(app_id)
    if not rec:
        raise HTTPException(404, "app not found")
    if not rec.get("package"):
        raise HTTPException(422, "package name unknown for this app — manifest parse may have failed")
    serial = payload.serial if payload else None
    result = devices.launch_package(rec["package"], serial=serial,
                                    show_soft_keyboard=_soft_keyboard(payload),
                                    display_preset=_display_preset(payload),
                                    lean_guest=_lean_guest(payload))
    if result.get("ok"):
        store.update_app(app_id, last_launched_at=time.time(),
                         launch_count=int(rec.get("launch_count") or 0) + 1)
    return {"result": result, "app": store.get_app(app_id)}


# ---------------------------------------------------------------------------
# Devices / emulator
# ---------------------------------------------------------------------------
@app.get("/api/devices")
def get_devices():
    return {"devices": devices.list_devices()}


@app.get("/api/installed")
def get_installed(serial: str | None = None):
    return devices.list_installed(serial=serial)


@app.post("/api/device/keyevent")
def keyevent(payload: DeviceAction):
    if not payload.key:
        raise HTTPException(422, "key required")
    return devices.send_keyevent(payload.key, serial=payload.serial)


@app.post("/api/device/apply-tweaks")
def apply_tweaks(payload: DeviceAction):
    return devices.apply_guest_tweaks(serial=payload.serial,
                                      show_soft_keyboard=_soft_keyboard(payload),
                                      display_preset=_display_preset(payload),
                                      lean_guest=_lean_guest(payload))


@app.post("/api/device/diagnose-audio")
def diagnose_audio(payload: DeviceAction):
    return devices.diagnose_audio(serial=payload.serial)


@app.post("/api/device/lean-guest")
def lean_guest(payload: DeviceAction):
    enable = payload.enable if payload.enable is not None else _lean_guest(payload)
    result = devices.set_lean_guest(serial=payload.serial, enable=enable)
    # Persist the desired state: boot tweaks re-apply it every start.
    store.set_setting("lean_guest", "true" if enable else "false")
    return result


@app.post("/api/device/reset-audio")
def reset_audio(payload: DeviceAction):
    return devices.reset_audio(serial=payload.serial)


@app.post("/api/device/rotate")
def rotate(payload: DeviceAction):
    if payload.landscape is None:
        raise HTTPException(422, "landscape boolean required")
    return devices.set_rotation(payload.landscape, serial=payload.serial)


@app.post("/api/device/shell")
def shell(payload: DeviceAction):
    if not payload.command:
        raise HTTPException(422, "command required")
    return devices.shell(payload.command, serial=payload.serial)


@app.post("/api/device/launch-package")
def launch_package(payload: DeviceAction):
    if not payload.package:
        raise HTTPException(422, "package required")
    return devices.launch_package(payload.package, serial=payload.serial,
                                  show_soft_keyboard=_soft_keyboard(payload),
                                  display_preset=_display_preset(payload),
                                  lean_guest=_lean_guest(payload))


@app.post("/api/device/force-stop")
def force_stop(payload: DeviceAction):
    if not payload.package:
        raise HTTPException(422, "package required")
    return devices.force_stop(payload.package, serial=payload.serial)


@app.get("/api/device/logcat")
def logcat(serial: str | None = None, lines: int = 200):
    return devices.logcat(serial=serial, lines=lines)


@app.post("/api/emulator/start")
def emulator_start(payload: EmulatorStart | None = None):
    cfg = settings()
    payload = payload or EmulatorStart()
    result = devices.start_emulator(
        avd_name=payload.avd_name or cfg.get("avd_name", "apkverse"),
        gpu_mode=payload.gpu_mode or cfg.get("gpu_mode", "auto"),
        cores=_safe_int(cfg.get("emulator_cores"), 2),
        memory_mb=_safe_int(cfg.get("emulator_memory"), devices.MIN_EMULATOR_MEMORY_MB),
        snapshot=payload.snapshot,
        headless=(payload.headless if payload.headless is not None
                  else cfg.get("headless") != "false"),
        cold_boot=(payload.cold_boot if payload.cold_boot is not None
                   else cfg.get("cold_boot") != "false"),
        fullscreen=(payload.emulator_fullscreen if payload.emulator_fullscreen is not None
                    else cfg.get("emulator_fullscreen") != "false"),
        audio_backend=_audio_backend(payload),
        display_preset=_display_preset(payload),
        soft_keyboard=_soft_keyboard(payload),
        audio_watchdog=_audio_watchdog(payload),
        lean_guest=_lean_guest(payload),
    )
    return {"result": result, "devices": devices.list_devices()}


@app.post("/api/emulator/stop")
def emulator_stop():
    return {"result": devices.stop_emulator(), "devices": devices.list_devices()}


@app.post("/api/emulator/reset-snapshots")
def emulator_reset_snapshots(payload: DeviceAction):
    cfg = settings()
    result = devices.reset_avd_snapshots(payload.name or cfg.get("avd_name", "apkverse"))
    return {"result": result, "devices": devices.list_devices()}


@app.get("/api/emulator/snapshots")
def snapshot_list(serial: str | None = None):
    return devices.snapshot_list(serial=serial)


@app.post("/api/emulator/snapshots/save")
def snapshot_save(payload: DeviceAction):
    return devices.snapshot_save(payload.name or "apkverse-save", serial=payload.serial)


@app.post("/api/stream/scrcpy-launch")
def scrcpy_launch(payload: DeviceAction):
    return devices.launch_scrcpy(serial=payload.serial, package=payload.package,
                                 max_size=payload.max_size or 1024)


@app.get("/api/stream/url")
def stream_url(serial: str | None = None, package: str | None = None):
    """Deep link into ws-scrcpy(-plus): /<serial>/<package> opens the app stream."""
    cfg = settings()
    base = (cfg.get("stream_url") or "http://localhost:8000").rstrip("/")
    resolved = devices.resolve_serial(serial)
    path = ""
    if resolved:
        path = "/" + resolved
        if package:
            path += "/" + package
    return {"url": base + path, "base": base, "serial": resolved}


# ---------------------------------------------------------------------------
# Frontend
# ---------------------------------------------------------------------------
@app.get("/")
def index():
    index_file = STATIC_DIR / "index.html"
    if index_file.is_file():
        return FileResponse(index_file)
    return JSONResponse({"service": "APKverse", "detail": "frontend missing"}, status_code=500)


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
