"""Volume (drive) identity: register drives and find them again later.

On Windows a drive is recognized by its filesystem serial number, so it is
found even when it comes back with a different drive letter. On other systems
the last known root path is used.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import string
import sys
from dataclasses import dataclass
from pathlib import Path

from .db import utc_now

IS_WINDOWS = sys.platform == "win32"


@dataclass
class VolumeInfo:
    serial: str | None
    label: str | None
    total_bytes: int | None


def _windows_volume_info(drive_root: str) -> tuple[str | None, str | None]:
    """Return (serial, label) for a root such as 'E:\\' using the Win32 API."""
    import ctypes
    from ctypes import wintypes

    label_buffer = ctypes.create_unicode_buffer(261)
    fs_buffer = ctypes.create_unicode_buffer(261)
    serial = wintypes.DWORD()
    max_component = wintypes.DWORD()
    flags = wintypes.DWORD()
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(drive_root),
        label_buffer,
        len(label_buffer),  # sizes are in characters, not bytes
        ctypes.byref(serial),
        ctypes.byref(max_component),
        ctypes.byref(flags),
        fs_buffer,
        len(fs_buffer),
    )
    if not ok:
        return None, None
    return f"{serial.value:08X}", (label_buffer.value or None)


def _quiet_windows_errors() -> None:
    """Stop Windows from popping "There is no disk in the drive" dialogs.

    Probing an empty card-reader slot would otherwise block the program until
    someone clicks the dialog. Set once per process.
    """
    import ctypes

    SEM_FAILCRITICALERRORS = 0x0001
    SEM_NOOPENFILEERRORBOX = 0x8000
    ctypes.windll.kernel32.SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX)


def _windows_drive_letters() -> list[str]:
    """Letters that currently hold a drive, from the GetLogicalDrives bitmask."""
    import ctypes

    mask = ctypes.windll.kernel32.GetLogicalDrives()
    return [letter for i, letter in enumerate(string.ascii_uppercase) if mask & (1 << i)]


if IS_WINDOWS:
    _quiet_windows_errors()


def drive_root_of(path: Path) -> str:
    """'E:\\Photos\\2019' -> 'E:\\'. On non-Windows returns the anchor ('/')."""
    drive, _ = os.path.splitdrive(str(path))
    return f"{drive}\\" if drive else path.anchor


def inspect(path: Path) -> VolumeInfo:
    """Read the identity of the drive that holds `path`."""
    serial = label = None
    if IS_WINDOWS:
        serial, label = _windows_volume_info(drive_root_of(path))
    try:
        total = shutil.disk_usage(path).total
    except OSError:
        total = None
    return VolumeInfo(serial=serial, label=label, total_bytes=total)


def register(conn: sqlite3.Connection, name: str, root: Path) -> sqlite3.Row:
    """Register a volume (or update its root if this drive is already known)."""
    root = root.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Folder not found: {root}")
    info = inspect(root)

    existing = None
    if info.serial:
        existing = conn.execute("SELECT * FROM volumes WHERE serial = ?", (info.serial,)).fetchone()
    if existing is None:
        existing = conn.execute("SELECT * FROM volumes WHERE name = ?", (name,)).fetchone()

    if existing is not None:
        if existing["serial"] and info.serial and existing["serial"] != info.serial:
            raise ValueError(
                f"The name '{name}' already belongs to another drive (serial {existing['serial']})."
            )
        conn.execute(
            "UPDATE volumes SET root_path = ?, label = COALESCE(?, label), total_bytes = COALESCE(?, total_bytes),"
            " serial = COALESCE(serial, ?) WHERE id = ?",
            (str(root), info.label, info.total_bytes, info.serial, existing["id"]),
        )
        conn.commit()
        return get(conn, existing["id"])

    cur = conn.execute(
        "INSERT INTO volumes(name, serial, label, root_path, total_bytes, registered_at) VALUES (?, ?, ?, ?, ?, ?)",
        (name, info.serial, info.label, str(root), info.total_bytes, utc_now()),
    )
    conn.commit()
    return get(conn, cur.lastrowid)


def get(conn: sqlite3.Connection, volume_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM volumes WHERE id = ?", (volume_id,)).fetchone()
    if row is None:
        raise KeyError(f"Unknown volume id {volume_id}")
    return row


def get_by_name(conn: sqlite3.Connection, name: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM volumes WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise KeyError(f"Unknown volume '{name}'")
    return row


def list_all(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM volumes ORDER BY name").fetchall()


def locate(volume: sqlite3.Row) -> Path | None:
    """Return the current root of a volume if it is connected, else None.

    On Windows, if the stored drive letter now holds a different drive (or
    nothing), every letter is checked for the stored serial and the stored
    sub-folder is re-attached to the new letter.
    """
    stored = Path(volume["root_path"])
    serial = volume["serial"]

    if not IS_WINDOWS or not serial:
        return stored if stored.is_dir() else None

    current_serial, _ = _windows_volume_info(drive_root_of(stored))
    if current_serial == serial and stored.is_dir():
        return stored

    _, tail = os.path.splitdrive(str(stored))
    for letter in _windows_drive_letters():
        root = f"{letter}:\\"
        found_serial, _ = _windows_volume_info(root)
        if found_serial == serial:
            candidate = Path(f"{letter}:{tail}")
            return candidate if candidate.is_dir() else None
    return None
