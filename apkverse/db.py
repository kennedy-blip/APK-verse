"""Tiny SQLite store for the APK library, trial notes and settings."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

# RLock: add_app() holds the lock across INSERT and then calls get_app(),
# which acquires the same lock again — a plain Lock would deadlock uploads.
_LOCK = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS apps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    container TEXT,
    package TEXT,
    label TEXT,
    min_sdk INTEGER,
    target_sdk INTEGER,
    abis TEXT DEFAULT '[]',
    permissions TEXT DEFAULT '[]',
    likely_gms INTEGER DEFAULT 0,
    compatibility TEXT DEFAULT 'unknown',
    compatibility_notes TEXT DEFAULT '[]',
    analysis TEXT DEFAULT '{}',
    trial_status TEXT DEFAULT 'untested',
    trial_note TEXT DEFAULT '',
    last_install_status TEXT DEFAULT '',
    last_launched_at REAL,
    launch_count INTEGER DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def _row_to_dict(row) -> dict:
    d = dict(row)
    for key in ("abis", "permissions", "compatibility_notes"):
        try:
            d[key] = json.loads(d.get(key) or "[]")
        except json.JSONDecodeError:
            d[key] = []
    try:
        d["analysis"] = json.loads(d.get("analysis") or "{}")
    except json.JSONDecodeError:
        d["analysis"] = {}
    d["likely_gms"] = bool(d.get("likely_gms"))
    return d


class Store:
    def __init__(self, db_path: Path):
        self.conn = connect(db_path)

    # -- apps -------------------------------------------------------------
    def add_app(self, *, filename, stored_path, sha256, size_bytes, info) -> dict:
        manifest = info.manifest or {}
        with _LOCK:
            cur = self.conn.execute(
                """INSERT INTO apps
                   (filename, stored_path, sha256, size_bytes, container, package,
                    label, min_sdk, target_sdk, abis, permissions, likely_gms,
                    compatibility, compatibility_notes, analysis, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    filename,
                    str(stored_path),
                    sha256,
                    size_bytes,
                    info.container,
                    manifest.get("package"),
                    manifest.get("label"),
                    manifest.get("min_sdk"),
                    manifest.get("target_sdk"),
                    json.dumps(info.abis),
                    json.dumps(manifest.get("permissions") or []),
                    1 if info.likely_gms else 0,
                    info.compatibility,
                    json.dumps(info.compatibility_notes),
                    json.dumps(info.public_dict()),
                    time.time(),
                ),
            )
            self.conn.commit()
            return self.get_app(cur.lastrowid)

    def list_apps(self) -> list:
        with _LOCK:
            rows = self.conn.execute("SELECT * FROM apps ORDER BY created_at DESC").fetchall()
        return [_row_to_dict(r) for r in rows]

    def get_app(self, app_id: int):
        with _LOCK:
            row = self.conn.execute("SELECT * FROM apps WHERE id=?", (app_id,)).fetchone()
        return _row_to_dict(row) if row else None

    def update_app(self, app_id: int, **fields) -> dict | None:
        allowed = {
            "trial_status", "trial_note", "label", "last_install_status",
            "last_launched_at", "launch_count",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_app(app_id)
        with _LOCK:
            cols = ", ".join(f"{k}=?" for k in updates)
            self.conn.execute(
                f"UPDATE apps SET {cols} WHERE id=?", (*updates.values(), app_id)
            )
            self.conn.commit()
        return self.get_app(app_id)

    def delete_app(self, app_id: int) -> bool:
        with _LOCK:
            cur = self.conn.execute("DELETE FROM apps WHERE id=?", (app_id,))
            self.conn.commit()
        return cur.rowcount > 0

    # -- settings ---------------------------------------------------------
    def get_setting(self, key: str, default=None):
        with _LOCK:
            row = self.conn.execute(
                "SELECT value FROM settings WHERE key=?", (key,)
            ).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str):
        with _LOCK:
            self.conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
            self.conn.commit()

    def all_settings(self) -> dict:
        with _LOCK:
            rows = self.conn.execute("SELECT key,value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}
