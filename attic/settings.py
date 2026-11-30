"""Settings stored in the catalog (so the web dashboard sees the same values)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

KEYS = {
    "sync_dir": "the local folder of the Sync app (copies go here)",
    "work_dir": "work folder for AV1 encodes and undo (default: next to the catalog)",
    "encode_preset": "AV1 preset used for the queue (see 'attic encode presets')",
}


def get(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_value(conn: sqlite3.Connection, key: str, value: str) -> None:
    if key not in KEYS:
        raise ValueError(f"Unknown setting '{key}'. Known: {', '.join(KEYS)}.")
    if key == "encode_preset":
        from .encode import PRESETS

        if value not in PRESETS:
            raise ValueError(f"Unknown preset '{value}'. Known: {', '.join(PRESETS)}.")
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def work_dir(conn: sqlite3.Connection, db_path: Path) -> Path:
    value = get(conn, "work_dir")
    return Path(value) if value else Path(db_path).parent / "work"


def sync_dir(conn: sqlite3.Connection) -> Path:
    value = get(conn, "sync_dir")
    if not value:
        raise ValueError('Set the Sync folder first: attic config sync_dir "C:\\Users\\you\\Sync"')
    return Path(value)
