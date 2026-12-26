"""APK / split-bundle inspection using only the Python standard library.

An .apk is a zip. A .apks/.xapk/.apkm is also a zip, but holds a set of
split APKs (base + config splits) and sometimes OBB data. This module:

* detects the container type and lists its payloads,
* reads native-library ABIs (``lib/<abi>/...``),
* parses the binary AndroidManifest.xml (AXML string pool + elements) for
  package name, SDK levels, permissions and launcher activities,
* flags likely Google Play Services / media-DRM dependencies by scanning
  dex bytecode for well-known strings (advisory only),
* classifies how the app will fare on an x86_64 emulator with ARM
  translation, a native-ARM host, or a 64-bit-only image.
"""

from __future__ import annotations

import io
import re
import struct
import zipfile
from dataclasses import dataclass, field

UTF8_FLAG = 1 << 8
TYPE_STRING = 0x03
TYPE_INT_DEC = 0x10
TYPE_INT_HEX = 0x11
TYPE_BOOLEAN = 0x12
TYPE_REFERENCE = 0x01

ABI_64 = {"arm64-v8a", "x86_64"}
ABI_32 = {"armeabi-v7a", "armeabi", "x86", "mips", "mips64"}


# --------------------------------------------------------------------------
# Binary XML (AXML) parsing
# --------------------------------------------------------------------------
def _parse_string_pool(data: bytes, offset: int):
    """Return (strings, chunk_total_size) for the string-pool chunk at offset."""
    if len(data) < offset + 28:
        raise ValueError("string pool truncated")
    _chunk_type, _header_size, chunk_size = struct.unpack_from("<HHI", data, offset)
    string_count, _style_count, flags, strings_start, _styles_start = struct.unpack_from(
        "<IIIII", data, offset + 8
    )
    strings: list[str] = []
    offsets_base = offset + 28
    base = offset + strings_start
    utf8 = bool(flags & UTF8_FLAG)
    for i in range(string_count):
        if offsets_base + 4 * i + 4 > len(data):
            break
        (str_off,) = struct.unpack_from("<I", data, offsets_base + 4 * i)
        pos = base + str_off
        if pos >= len(data):
            strings.append("")
            continue
        if utf8:
            # Two varlen prefixes: utf16 length, then utf8 byte length.
            p = pos
            for _ in range(2):
                b = data[p]
                p += 1
                if b & 0x80:
                    p += 1
            end = data.find(b"\x00", p)
            raw = data[p : end if end != -1 else len(data)]
            strings.append(raw.decode("utf-8", "replace"))
        else:
            (length,) = struct.unpack_from("<H", data, pos)
            p = pos + 2
            if length & 0x8000:
                (length2,) = struct.unpack_from("<H", data, pos + 2)
                length = ((length & 0x7FFF) << 16) | length2
                p = pos + 4
            raw = data[p : p + 2 * length]
            strings.append(raw.decode("utf-16-le", "replace"))
    return strings, chunk_size


def _attr_value(strings, raw_value, data_type, data_val):
    if raw_value != 0xFFFFFFFF and 0 <= raw_value < len(strings):
        return strings[raw_value]
    if data_type == TYPE_STRING and 0 <= data_val < len(strings):
        return strings[data_val]
    if data_type == TYPE_INT_DEC:
        return str(struct.unpack("<i", struct.pack("<I", data_val))[0])
    if data_type == TYPE_INT_HEX:
        return hex(data_val)
    if data_type == TYPE_BOOLEAN:
        return "true" if data_val else "false"
    if data_type == TYPE_REFERENCE:
        return f"@0x{data_val:08x}"
    return str(data_val)


def parse_axml(data: bytes) -> dict:
    """Parse binary AndroidManifest.xml -> package/sdk/permissions/activities."""
    result = {
        "package": None,
        "min_sdk": None,
        "target_sdk": None,
        "permissions": [],
        "activities": 0,
        "label": None,
        "parse_error": None,
    }
    if len(data) < 8 or struct.unpack_from("<I", data, 0)[0] != 0x00080003:
        result["parse_error"] = "not binary XML (magic mismatch)"
        return result
    strings: list[str] = []
    offset = 8
    try:
        while offset + 8 <= len(data):
            chunk_type, _header_size, chunk_size = struct.unpack_from("<HHI", data, offset)
            if chunk_size <= 0:
                break
            if chunk_type == 0x0001:  # string pool
                strings, _ = _parse_string_pool(data, offset)
            elif chunk_type == 0x0102:  # start element
                if offset + 36 <= len(data) and strings:
                    _ns, name_idx = struct.unpack_from("<II", data, offset + 16)
                    (_attr_start, attr_size, attr_count) = struct.unpack_from(
                        "<HHH", data, offset + 24
                    )
                    elem = strings[name_idx] if 0 <= name_idx < len(strings) else ""
                    attrs = {}
                    attr_base = offset + 16 + _attr_start
                    stride = attr_size or 20
                    for a in range(attr_count):
                        aoff = attr_base + a * stride
                        if aoff + 20 > len(data):
                            break
                        _ans, aname_idx, raw_value = struct.unpack_from("<III", data, aoff)
                        _vsize, _res0, dtype, dval = struct.unpack_from("<HBBI", data, aoff + 12)
                        aname = strings[aname_idx] if 0 <= aname_idx < len(strings) else ""
                        attrs[aname] = _attr_value(strings, raw_value, dtype, dval)
                    if elem == "manifest":
                        result["package"] = attrs.get("package")
                    elif elem == "uses-sdk":
                        for key, field_name in (
                            ("minSdkVersion", "min_sdk"),
                            ("targetSdkVersion", "target_sdk"),
                        ):
                            v = attrs.get(key)
                            if v is not None:
                                try:
                                    result[field_name] = int(v)
                                except ValueError:
                                    pass
                    elif elem == "uses-permission":
                        name = attrs.get("name")
                        if name:
                            result["permissions"].append(name)
                    elif elem == "activity":
                        result["activities"] += 1
                    elif elem == "application":
                        result["label"] = attrs.get("label")
            offset += chunk_size
    except Exception as exc:  # never let a weird manifest kill the upload
        result["parse_error"] = f"{type(exc).__name__}: {exc}"
    return result


# --------------------------------------------------------------------------
# Container inspection
# --------------------------------------------------------------------------
@dataclass
class ApkInfo:
    container: str = "apk"  # apk | apks | xapk | apkm | folder-zip
    entries: list = field(default_factory=list)
    splits: list = field(default_factory=list)
    has_obb: bool = False
    abis: list = field(default_factory=list)
    native_libs: list = field(default_factory=list)
    dex_files: list = field(default_factory=list)
    likely_gms: bool = False
    media_strings: list = field(default_factory=list)
    manifest: dict = field(default_factory=dict)
    compatibility: str = "unknown"
    compatibility_notes: list = field(default_factory=list)

    def public_dict(self):
        return {
            "container": self.container,
            "entries": self.entries,
            "splits": self.splits,
            "has_obb": self.has_obb,
            "abis": self.abis,
            "native_libs": self.native_libs,
            "dex_files": self.dex_files,
            "likely_gms": self.likely_gms,
            "media_strings": self.media_strings,
            "manifest": self.manifest,
            "compatibility": self.compatibility,
            "compatibility_notes": self.compatibility_notes,
        }


def _classify(info: ApkInfo) -> None:
    abis = set(info.abis)
    notes = info.compatibility_notes
    if not abis:
        info.compatibility = "portable"
        notes.append("No native libraries — runs on any CPU architecture.")
    elif "x86_64" in abis:
        info.compatibility = "native_x86_64"
        notes.append("Ships x86_64 native code — best case on an x86_64 emulator.")
    elif abis & {"arm64-v8a"} and abis & ABI_32:
        info.compatibility = "needs_translation"
        notes.append(
            "ARM-only native code (64-bit + 32-bit). Needs ARM translation on "
            "x86_64 hosts; runs natively on ARM hosts."
        )
    elif abis & {"arm64-v8a"}:
        info.compatibility = "needs_translation"
        notes.append(
            "ARM64-only native code. Needs ARM translation on x86_64 hosts; "
            "runs natively on ARM hosts."
        )
    elif abis & ABI_32:
        info.compatibility = "legacy_32bit"
        notes.append(
            "32-bit-only native code. 64-bit-only Android images will refuse "
            "it — use an older/full image or it will not install."
        )
    else:
        info.compatibility = "portable"
        notes.append("No recognised native ABIs.")
    if info.likely_gms:
        notes.append(
            "References Google Play Services APIs — needs a Google-API/Play "
            "image (or microG); plain AOSP images will likely fail at sign-in."
        )
    if info.media_strings:
        notes.append(
            "Media/DRM stack strings found ("
            + ", ".join(info.media_strings)
            + ") — protected streams may be capped or black in an emulator."
        )
    if info.has_obb:
        notes.append("Bundle contains OBB expansion data — handle separately when installing.")


def analyse_bytes(data: bytes, filename: str = "") -> ApkInfo:
    info = ApkInfo()
    lower = filename.lower()
    if lower.endswith(".apks"):
        info.container = "apks"
    elif lower.endswith(".xapk"):
        info.container = "xapk"
    elif lower.endswith(".apkm"):
        info.container = "apkm"

    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        info.manifest = {"parse_error": "not a zip archive"}
        _classify(info)
        return info

    names = zf.namelist()
    info.entries = names[:200]
    info.splits = [n for n in names if n.lower().endswith(".apk")]
    info.has_obb = any(n.lower().endswith(".obb") for n in names)
    if info.container == "apk" and len(info.splits) > 1:
        info.container = "apks"

    # The "main" apk whose manifest/ABIs describe the app.
    main_apk = None
    for candidate in ("base.apk", "split_config.en.apk"):
        if candidate in names:
            main_apk = candidate
            break
    if main_apk is None and info.splits:
        # Prefer a name that looks like the base (not a config split).
        non_split = [s for s in info.splits if "split_config" not in s]
        main_apk = (non_split or info.splits)[0]

    def scan_apk_bytes(apk_bytes: bytes, is_main: bool):
        try:
            inner = zipfile.ZipFile(io.BytesIO(apk_bytes))
        except zipfile.BadZipFile:
            return
        for n in inner.namelist():
            m = re.match(r"lib/([^/]+)/", n)
            if m and m.group(1) not in info.native_libs:
                info.native_libs.append(m.group(1))
            if n.endswith(".so"):
                abi = n.split("/")[1] if "/" in n else ""
                if abi and abi not in info.abis:
                    info.abis.append(abi)
            if n.endswith(".dex"):
                if n not in info.dex_files:
                    info.dex_files.append(n)
                try:
                    blob = inner.read(n)
                except Exception:
                    continue
                if b"com/google/android/gms" in blob or b"com/google/firebase" in blob:
                    info.likely_gms = True
                for marker, label in (
                    (b"widevine", "Widevine"),
                    (b"ExoPlayer", "ExoPlayer/media3"),
                    (b"IRIneSession", "Widevine session"),
                    (b"androidx/media3", "media3"),
                ):
                    if marker in blob and label not in info.media_strings:
                        info.media_strings.append(label)
        if is_main and "AndroidManifest.xml" in inner.namelist():
            try:
                info.manifest = parse_axml(inner.read("AndroidManifest.xml"))
            except Exception as exc:
                info.manifest = {"parse_error": f"{type(exc).__name__}: {exc}"}

    if main_apk:
        scan_apk_bytes(zf.read(main_apk), is_main=True)
        # ABIs may also live only in ABI splits, not in base.apk.
        if not info.abis:
            for split in info.splits:
                if split == main_apk:
                    continue
                try:
                    scan_apk_bytes(zf.read(split), is_main=False)
                except Exception:
                    continue
                if info.abis:
                    break
    else:
        scan_apk_bytes(data, is_main=True)

    if not info.manifest:
        # Single-apk file whose manifest sits at the zip root (handled above
        # normally); keep a graceful empty manifest otherwise.
        info.manifest = {"parse_error": "no AndroidManifest.xml found"}
    _classify(info)
    return info
