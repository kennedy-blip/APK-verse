"""Unit + API tests. Run: python -m unittest discover -s tests -v
(API tests need httpx + fastapi TestClient: pip install -r requirements-dev.txt)
"""

import io
import os
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

# Isolate API test data before importing the app.
_TMP = tempfile.mkdtemp(prefix="apkverse-test-")
os.environ["APKVERSE_DATA"] = _TMP

from unittest.mock import patch  # noqa: E402

from apkverse import devices  # noqa: E402
from apkverse.apkanalyzer import analyse_bytes, parse_axml  # noqa: E402


# ── Build a minimal binary AndroidManifest.xml ─────────────────────────────
STRINGS = [
    "manifest",                 # 0
    "uses-sdk",                 # 1
    "uses-permission",          # 2
    "application",              # 3
    "activity",                 # 4
    "package",                  # 5
    "minSdkVersion",            # 6
    "targetSdkVersion",         # 7
    "name",                     # 8
    "com.example.trial",        # 9
    "android.permission.INTERNET",  # 10
    "Trial App",                # 11
]


def _pad4(b: bytes) -> bytes:
    return b + b"\x00" * (-len(b) % 4)


def build_axml() -> bytes:
    # String pool (UTF-16LE)
    encoded = []
    for s in STRINGS:
        raw = struct.pack("<H", len(s)) + s.encode("utf-16-le") + b"\x00\x00"
        encoded.append(_pad4(raw))
    offsets = []
    pos = 0
    for e in encoded:
        offsets.append(pos)
        pos += len(e)
    strings_start = 28 + 4 * len(STRINGS)
    pool_size = strings_start + pos
    # ResChunk_header (type, headerSize, chunkSize) + string-pool fields
    # (stringCount, styleCount, flags=0=UTF-16, stringsStart, stylesStart=0) = 28 bytes.
    pool = struct.pack("<HHI", 0x0001, 28, pool_size)
    pool += struct.pack("<IIIII", len(STRINGS), 0, 0, strings_start, 0)
    pool += b"".join(struct.pack("<I", o) for o in offsets)
    pool += b"".join(encoded)

    def attr(name_idx, raw_idx, dtype, dval):
        # ns, name, rawValue, typed(size,res0,type,data)
        return struct.pack("<IIIHBBI", 0xFFFFFFFF, name_idx, raw_idx, 8, 0, dtype, dval)

    def start_elem(name_idx, attrs):
        body = struct.pack("<II", 0, 0xFFFFFFFF)  # lineNumber, comment
        attr_ext = struct.pack("<IIHHHHHH", 0xFFFFFFFF, name_idx, 20, 20, len(attrs), 0, 0, 0)
        chunk_size = 8 + len(body) + len(attr_ext) + 20 * len(attrs)
        header = struct.pack("<HHI", 0x0102, 16 + 20, chunk_size)
        return header + body + attr_ext + b"".join(attrs)

    chunks = [
        start_elem(0, [attr(5, 9, 0x03, 9)]),                                   # manifest
        start_elem(1, [attr(6, 0xFFFFFFFF, 0x10, 26),                           # uses-sdk
                       attr(7, 0xFFFFFFFF, 0x10, 35)]),
        start_elem(2, [attr(8, 10, 0x03, 10)]),                                 # permission
        start_elem(3, [attr(8, 11, 0x03, 11)]),                                 # application label
        start_elem(4, []),                                                      # activity
    ]
    payload = pool + b"".join(chunks)
    return struct.pack("<II", 0x00080003, 8 + len(payload)) + payload


def make_apk(abis=("arm64-v8a",), gms=True, manifest=None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("AndroidManifest.xml", manifest if manifest is not None else build_axml())
        dex = b"dex\n035\x00" + (b"Lcom/google/android/gms/places/Place;" if gms else b"hello")
        zf.writestr("classes.dex", dex)
        for abi in abis:
            zf.writestr(f"lib/{abi}/libnative.so", b"\x7fELF fake")
    return buf.getvalue()


class TestAxml(unittest.TestCase):
    def test_parse_manifest(self):
        m = parse_axml(build_axml())
        self.assertIsNone(m["parse_error"], m)
        self.assertEqual(m["package"], "com.example.trial")
        self.assertEqual(m["min_sdk"], 26)
        self.assertEqual(m["target_sdk"], 35)
        self.assertEqual(m["permissions"], ["android.permission.INTERNET"])
        self.assertEqual(m["activities"], 1)

    def test_non_binary_manifest_is_graceful(self):
        m = parse_axml(b"<manifest package='x'/>")
        self.assertIsNotNone(m["parse_error"])
        self.assertIsNone(m["package"])


class TestAnalyzer(unittest.TestCase):
    def test_arm64_gms_apk(self):
        info = analyse_bytes(make_apk(), "trial.apk")
        self.assertEqual(info.container, "apk")
        self.assertEqual(info.manifest["package"], "com.example.trial")
        self.assertIn("arm64-v8a", info.abis)
        self.assertTrue(info.likely_gms)
        self.assertEqual(info.compatibility, "needs_translation")

    def test_x86_native_apk(self):
        info = analyse_bytes(make_apk(abis=("x86_64",), gms=False), "x.apk")
        self.assertEqual(info.compatibility, "native_x86_64")
        self.assertFalse(info.likely_gms)

    def test_pure_java_apk_portable(self):
        info = analyse_bytes(make_apk(abis=(), gms=False), "pure.apk")
        self.assertEqual(info.compatibility, "portable")

    def test_32bit_only(self):
        info = analyse_bytes(make_apk(abis=("armeabi-v7a",), gms=False), "old.apk")
        self.assertEqual(info.compatibility, "legacy_32bit")

    def test_split_bundle(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("base.apk", make_apk())
            zf.writestr("split_config.arm64_v8a.apk", make_apk())
            zf.writestr("split_config.x86_64.apk", make_apk(abis=("x86_64",), gms=False))
        info = analyse_bytes(buf.getvalue(), "game.apks")
        self.assertEqual(info.container, "apks")
        self.assertEqual(len(info.splits), 3)
        self.assertEqual(info.manifest["package"], "com.example.trial")


class TestEmulatorCommand(unittest.TestCase):
    def test_cold_boot_skips_snapshots_and_clamps_memory(self):
        with patch.object(devices, "emulator_path", return_value="emulator"):
            cmd = devices.build_emulator_command(
                "apkverse", memory_mb=1024, cold_boot=True, headless=False)
        self.assertIn("-no-snapshot-load", cmd)
        self.assertIn("-no-snapshot-save", cmd)
        self.assertEqual(cmd[cmd.index("-memory") + 1], "3072")

    def test_named_snapshot_takes_precedence_over_cold_boot(self):
        with patch.object(devices, "emulator_path", return_value="emulator"):
            cmd = devices.build_emulator_command(
                "apkverse", memory_mb=8192, snapshot="clean", cold_boot=True, headless=False)
        self.assertIn("-snapshot", cmd)
        self.assertNotIn("-no-snapshot-load", cmd)
        self.assertEqual(cmd[cmd.index("-memory") + 1], "6144")

    def test_reset_snapshots_keeps_userdata(self):
        with tempfile.TemporaryDirectory() as tmp:
            avd_dir = Path(tmp) / "apkverse.avd"
            (avd_dir / "snapshots" / "default_boot").mkdir(parents=True)
            (avd_dir / "snapshots" / "default_boot" / "snap.img").write_bytes(b"x")
            (avd_dir / "userdata.img").write_bytes(b"keep")
            (avd_dir / "quickbootChoice.ini").write_text("x", encoding="ascii")
            with patch.dict(os.environ, {"ANDROID_AVD_HOME": tmp}), \
                    patch.dict(devices._processes, {}, clear=True):
                res = devices.reset_avd_snapshots("apkverse")
            self.assertTrue(res["ok"], res)
            self.assertFalse((avd_dir / "snapshots").exists())
            self.assertFalse((avd_dir / "quickbootChoice.ini").exists())
            self.assertTrue((avd_dir / "userdata.img").exists())


    def test_volume_buttons_drive_media_stream(self):
        calls = []

        def fake(*args, serial=None, timeout=30):
            calls.append(args)
            return {"ok": True, "stdout": "Volume for stream 3 is 6 (max 25)",
                    "stderr": "", "error": None}

        with patch.object(devices, "_adb", side_effect=fake), \
                patch.object(devices, "resolve_serial", return_value="emulator-5554"):
            res = devices.send_keyevent("VOLUME_UP")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["method"], "media-volume")
        self.assertIn("--adj", calls[0])

    def test_apply_guest_tweaks_sets_ime_and_media_volume(self):
        calls = []

        def fake(*args, serial=None, timeout=15):
            calls.append(args)
            if "--get" in args:
                return {"ok": True, "stdout": "Volume for stream 3 is 0 (max 25)",
                        "stderr": "", "error": None}
            if args[:3] == ("shell", "settings", "get"):
                value = "1" if "show_ime_with_hard_keyboard" in args else \
                    "com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME"
                return {"ok": True, "stdout": value + "\n", "stderr": "", "error": None}
            return {"ok": True, "stdout": "", "stderr": "", "error": None}

        with patch.object(devices, "_adb", side_effect=fake), \
                patch.object(devices, "resolve_serial", return_value="emulator-5554"):
            res = devices.apply_guest_tweaks("emulator-5554")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["show_ime_with_hard_keyboard"], "1")
        self.assertTrue(any("--set" in c for c in calls))


    def test_physical_keyboard_mode_hides_soft_ime(self):
        calls = []

        def fake(*args, serial=None, timeout=15):
            calls.append(" ".join(args))
            if "--get" in args:
                return {"ok": True, "stdout": "Volume for stream 3 is 5 (max 25)",
                        "stderr": "", "error": None}
            if args[:3] == ("shell", "settings", "get"):
                return {"ok": True, "stdout": "0\n", "stderr": "", "error": None}
            return {"ok": True, "stdout": "", "stderr": "", "error": None}

        with patch.object(devices, "_adb", side_effect=fake), \
                patch.object(devices, "resolve_serial", return_value="emulator-5554"):
            res = devices.apply_guest_tweaks("emulator-5554", show_soft_keyboard=False)
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["soft_keyboard"])
        self.assertTrue(any("show_ime_with_hard_keyboard 0" in c for c in calls))

    def test_windows_audio_backend_is_probed_not_guessed(self):
        with patch.object(devices, "emulator_path", return_value="emulator"), \
                patch.object(devices, "_run", return_value={
                    "ok": True, "stdout": "backends: wasapi directsound", "stderr": ""}), \
                patch.object(devices, "_audio_help_cache", None), \
                patch("apkverse.devices.platform.system", return_value="Windows"):
            args = devices._host_audio_args()
        self.assertEqual(args, ["-audio-out", "wasapi"])

    def test_audio_backend_auto_skips_unoffered_backends(self):
        # Help offers only directsound: auto must pick it, and an explicit
        # wasapi request must yield no flags (never guess a backend flag).
        with patch.object(devices, "emulator_path", return_value="emulator"), \
                patch.object(devices, "_run", return_value={
                    "ok": True, "stdout": "backends: directsound", "stderr": ""}), \
                patch.object(devices, "_audio_help_cache", None), \
                patch("apkverse.devices.platform.system", return_value="Windows"):
            self.assertEqual(devices._host_audio_args("auto"),
                             ["-audio-out", "directsound"])
            self.assertEqual(devices._host_audio_args("wasapi"), [])

    def test_audio_env_forces_playback_only_and_probed_output(self):
        # The env vars are the supported routing mechanism (flags are
        # deprecated): input always "none", output only when probed.
        with patch.object(devices, "emulator_path", return_value="emulator"), \
                patch.object(devices, "_run", return_value={
                    "ok": True, "stdout": "backends: directsound sdl", "stderr": ""}), \
                patch.object(devices, "_audio_help_cache", None), \
                patch("apkverse.devices.platform.system", return_value="Windows"):
            env_auto = devices._host_audio_env("auto")
            env_missing = devices._host_audio_env("wasapi")
        self.assertEqual(env_auto, {"QEMU_AUDIO_IN_DRV": "none",
                                    "QEMU_AUDIO_OUT_DRV": "directsound"})
        self.assertEqual(env_missing, {"QEMU_AUDIO_IN_DRV": "none"})

    def test_diagnose_audio_filters_relevant_lines(self):
        def fake(*args, serial=None, timeout=30):
            if "cpuinfo" in args:
                return {"ok": True, "stdout": "10% 123/system_server: 5% user + 5% kernel\n",
                        "stderr": ""}
            if "media.audio_flinger" in args:
                return {"ok": True, "stdout": "Output thread 0xa\n sampleRate 48000\n",
                        "stderr": ""}
            return {"ok": True, "stdout": "STREAM_MUSIC:\n  - Volume: 12\n  noise line\n",
                    "stderr": ""}

        with patch.object(devices, "_adb", side_effect=fake), \
                patch.object(devices, "resolve_serial", return_value="emulator-5554"):
            res = devices.diagnose_audio("emulator-5554")
        self.assertTrue(res["ok"], res)
        self.assertIn("Volume: 12", res["text"])
        self.assertIn("sampleRate 48000", res["text"])
        self.assertNotIn("noise line", res["text"])

    def test_reset_audio_reports_restart(self):
        with patch.object(devices, "_restart_audioserver", return_value=True), \
                patch.object(devices, "resolve_serial", return_value="emulator-5554"):
            res = devices.reset_audio("emulator-5554")
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["audioserver_restarted"])
        with patch.object(devices, "resolve_serial", return_value=None):
            self.assertFalse(devices.reset_audio(None)["ok"])

    def test_reset_audio_falls_back_without_root(self):
        # PlayStore images refuse `adb root`: pause/standby/play must work.
        calls = []

        def fake_dispatch(serial, action):
            calls.append(action)
            return True

        with patch.object(devices, "_restart_audioserver", return_value=False), \
                patch.object(devices, "_media_dispatch", side_effect=fake_dispatch), \
                patch.object(devices.time, "sleep", lambda *a: None), \
                patch.object(devices, "resolve_serial", return_value="emulator-5554"):
            res = devices.reset_audio("emulator-5554")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["method"], "media pause/resume")
        self.assertEqual(calls, ["pause", "play"])

    def test_pcm_write_failure_counter(self):
        text = "\n".join(
            ["12-28 15:56:35.426  7073  7593 W android.hardware.audio@7.1-impl.ranchu: "
             "pcmWrite:259 pcm_writei failed with 'cannot read/write stream data: "
             "I/O error' (-1)"] * 9 + ["some other log line"])
        self.assertEqual(devices._count_pcm_write_failures(text), 9)
        self.assertEqual(devices._count_pcm_write_failures(""), 0)
        self.assertEqual(devices._count_pcm_write_failures("clean log\n"), 0)

    def test_lean_guest_disable_and_restore(self):
        calls = []

        def fake(*args, serial=None, timeout=20):
            calls.append(" ".join(args))
            return {"ok": True, "stdout": "", "stderr": ""}

        with patch.object(devices, "_adb", side_effect=fake), \
                patch.object(devices, "resolve_serial", return_value="emulator-5554"):
            on = devices.set_lean_guest("emulator-5554", enable=True)
            off = devices.set_lean_guest("emulator-5554", enable=False)
        self.assertTrue(on["ok"], on)
        self.assertTrue(on["lean_guest"])
        self.assertTrue(all(on["packages"].values()))
        self.assertTrue(any("pm disable-user --user 0 com.google.android.youtube" in c
                            for c in calls))
        self.assertTrue(any("location_mode 0" in c for c in calls))
        self.assertTrue(off["ok"], off)
        self.assertFalse(off["lean_guest"])
        self.assertTrue(any("pm enable com.google.android.youtube" in c for c in calls))
        self.assertTrue(any("location_mode 3" in c for c in calls))

    def test_repair_escalates_to_force_stop(self):
        calls = []

        def fake(*args, serial=None, timeout=20):
            calls.append(" ".join(args))
            return {"ok": True, "stdout": "", "stderr": ""}

        with patch.object(devices, "_media_dispatch", return_value=False), \
                patch.object(devices, "_focus_package",
                             return_value="org.schabi.newpipe"), \
                patch.object(devices, "_adb", side_effect=fake):
            method = devices._repair_silent_stream("emulator-5554", attempt=1)
        self.assertEqual(method, "force-stop+relaunch org.schabi.newpipe")
        self.assertTrue(any("am force-stop org.schabi.newpipe" in c for c in calls))

    def test_focus_package_parsing(self):
        dump = ("Audio Focus stack entries (last is top of stack):\n"
                "  source:android.os.BinderProxy@6410f4a -- pack: org.schabi.newpipe "
                "-- client: android.media.AudioManager@ec5f33e\n")

        def fake(*args, serial=None, timeout=30):
            return {"ok": True, "stdout": dump, "stderr": ""}

        with patch.object(devices, "_adb", side_effect=fake):
            self.assertEqual(devices._focus_package("emulator-5554"),
                             "org.schabi.newpipe")

    def test_guest_tweaks_apply_display_override(self):
        calls = []

        def fake(*args, serial=None, timeout=15):
            calls.append(" ".join(args))
            if "--get" in args:
                return {"ok": True, "stdout": "Volume for stream 3 is 9 (max 25)",
                        "stderr": "", "error": None}
            if args[:3] == ("shell", "settings", "get"):
                return {"ok": True, "stdout": "1\n", "stderr": "", "error": None}
            return {"ok": True, "stdout": "", "stderr": "", "error": None}

        with patch.object(devices, "_adb", side_effect=fake), \
                patch.object(devices, "resolve_serial", return_value="emulator-5554"):
            res = devices.apply_guest_tweaks("emulator-5554", display_preset="1080p")
        self.assertTrue(res["ok"], res)
        self.assertIn("audioserver_restarted", res)  # False without adb/root; must not break tweaks
        self.assertEqual((res["display_width"], res["display_height"]), (1080, 2400))
        self.assertTrue(any("wm size 1080x2400" in c for c in calls))
        self.assertTrue(any("wm density 420" in c for c in calls))
        with patch.object(devices, "_adb", side_effect=fake), \
                patch.object(devices, "resolve_serial", return_value="emulator-5554"):
            lean_res = devices.apply_guest_tweaks("emulator-5554", lean_guest=True)
        self.assertIsNotNone(lean_res["lean_guest"])
        self.assertTrue(any("disable-user" in c for c in calls))

    def test_hardware_links_enforced_in_avd_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            avd_dir = Path(tmp) / "apkverse.avd"
            avd_dir.mkdir(parents=True)
            config = avd_dir / "config.ini"
            config.write_text("hw.keyboard=no\nhw.screen.width=720\n", encoding="ascii")
            with patch.dict(os.environ, {"ANDROID_AVD_HOME": tmp}):
                changed = devices._ensure_avd_hardware_links("apkverse")
            text = config.read_text(encoding="ascii")
        self.assertEqual(set(changed), {"hw.keyboard", "hw.audioInput", "hw.audioOutput"})
        self.assertIn("hw.keyboard=yes", text)
        self.assertIn("hw.audioOutput=yes", text)
        # Mic input is forced OFF: passthrough renegotiation is a classic
        # cause of media stutter-then-silence while notifications still play.
        self.assertIn("hw.audioInput=no", text)
        self.assertIn("hw.screen.width=720", text)

    def test_avd_display_profile_replaces_hvga_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            avd_dir = Path(tmp) / "apkverse.avd"
            avd_dir.mkdir(parents=True)
            config = avd_dir / "config.ini"
            config.write_text(
                "hw.lcd.width=320\nhw.lcd.height=480\nhw.lcd.density=160\n",
                encoding="ascii")
            with patch.dict(os.environ, {"ANDROID_AVD_HOME": tmp}):
                changed = devices._ensure_avd_display("apkverse", "720p")
            text = config.read_text(encoding="ascii")
        self.assertEqual(set(changed), {"hw.lcd.width", "hw.lcd.height", "hw.lcd.density"})
        self.assertIn("hw.lcd.width=720", text)
        self.assertIn("hw.lcd.height=1600", text)
        self.assertIn("hw.lcd.density=320", text)


class TestApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from apkverse.main import app
        cls.client = TestClient(app)

    def test_health_and_system(self):
        c = self.client
        self.assertTrue(c.get("/api/health").json()["ok"])
        sysinfo = c.get("/api/system").json()
        self.assertIn("tools", sysinfo)
        self.assertIn("virtualization", sysinfo)
        self.assertEqual(sysinfo["settings"].get("audio_watchdog"), "true")
        self.assertEqual(sysinfo["settings"].get("lean_guest"), "false")
        self.assertEqual(c.get("/").status_code, 200)

    def test_upload_install_launch_flow_without_device(self):
        c = self.client
        apk = make_apk()
        r = c.post("/api/apps/upload", files={"file": ("trial.apk", io.BytesIO(apk), "application/vnd.android.package-archive")})
        self.assertEqual(r.status_code, 200, r.text)
        app_rec = r.json()["app"]
        self.assertEqual(app_rec["package"], "com.example.trial")
        self.assertEqual(app_rec["compatibility"], "needs_translation")
        self.assertEqual(app_rec["min_sdk"], 26)
        app_id = app_rec["id"]

        # Trial note round-trip.
        r = c.patch(f"/api/apps/{app_id}", json={"trial_status": "launches", "trial_note": "ok on arm image"})
        self.assertEqual(r.json()["app"]["trial_status"], "launches")

        # Install/launch with no device must fail gracefully, not 500.
        r = c.post(f"/api/apps/{app_id}/install", json={})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["result"]["ok"])
        r = c.post(f"/api/apps/{app_id}/launch", json={})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["result"]["ok"])

        # Settings round-trip + stream url building.
        r = c.post("/api/settings", json={"stream_url": "http://localhost:8000/"})
        self.assertEqual(r.json()["stream_url"], "http://localhost:8000/")
        r = c.get("/api/stream/url?serial=emulator-5554&package=com.example.trial")
        self.assertEqual(r.json()["url"], "http://localhost:8000/emulator-5554/com.example.trial")

        # Delete.
        r = c.request("DELETE", f"/api/apps/{app_id}")
        self.assertTrue(r.json()["ok"])
        self.assertNotIn(app_id, [a["id"] for a in c.get("/api/apps").json()["apps"]])

    def test_upload_rejects_bad_type(self):
        r = self.client.post("/api/apps/upload", files={"file": ("notes.txt", io.BytesIO(b"hi"), "text/plain")})
        self.assertEqual(r.status_code, 422)


if __name__ == "__main__":
    unittest.main()
