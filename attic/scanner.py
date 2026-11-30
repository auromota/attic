"""Read-only inventory of a volume.

The scanner never writes to the drive it reads. It walks the tree, records
every file in the catalog and keeps hashes and metadata of files that did not
change since the previous scan, so re-running it after an interruption is
cheap.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import config
from .db import utc_now
from .paths import os_path, to_rel_path

ProgressCallback = Callable[["ScanStats"], None]

UPSERT_FILE = """
INSERT INTO files (volume_id, rel_path, name, extension, media_kind, size, mtime, ctime, last_seen_scan, missing,
                   metadata_status, visual_status, probe_status)
VALUES (:volume_id, :rel_path, :name, :extension, :media_kind, :size, :mtime, :ctime, :scan_id, 0,
        :metadata_status, :visual_status, :probe_status)
ON CONFLICT (volume_id, rel_path) DO UPDATE SET
    last_seen_scan = excluded.last_seen_scan,
    missing = 0,
    name = excluded.name,
    extension = excluded.extension,
    media_kind = excluded.media_kind,
    ctime = excluded.ctime,
    -- A changed file loses everything derived from its old content.
    partial_hash    = CASE WHEN files.size = excluded.size AND files.mtime = excluded.mtime THEN files.partial_hash ELSE NULL END,
    full_hash       = CASE WHEN files.size = excluded.size AND files.mtime = excluded.mtime THEN files.full_hash ELSE NULL END,
    hash_error      = CASE WHEN files.size = excluded.size AND files.mtime = excluded.mtime THEN files.hash_error ELSE NULL END,
    metadata_status = CASE WHEN files.size = excluded.size AND files.mtime = excluded.mtime THEN files.metadata_status ELSE excluded.metadata_status END,
    phash           = CASE WHEN files.size = excluded.size AND files.mtime = excluded.mtime THEN files.phash ELSE NULL END,
    visual_error    = CASE WHEN files.size = excluded.size AND files.mtime = excluded.mtime THEN files.visual_error ELSE NULL END,
    has_thumb       = CASE WHEN files.size = excluded.size AND files.mtime = excluded.mtime THEN files.has_thumb ELSE 0 END,
    visual_status   = CASE WHEN files.size = excluded.size AND files.mtime = excluded.mtime THEN files.visual_status ELSE excluded.visual_status END,
    probe_status    = CASE WHEN files.size = excluded.size AND files.mtime = excluded.mtime THEN files.probe_status ELSE excluded.probe_status END,
    size = excluded.size,
    mtime = excluded.mtime
"""


@dataclass
class ScanStats:
    scan_id: int
    files_seen: int = 0
    bytes_seen: int = 0
    errors: int = 0
    skipped_links: int = 0
    current_dir: str = ""
    started: float = field(default_factory=time.monotonic)

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started


def _is_ignored_dir(name: str) -> bool:
    return name.lower() in config.IGNORED_DIR_NAMES


def _is_ignored_file(name: str) -> bool:
    lower = name.lower()
    return lower in config.IGNORED_FILE_NAMES or lower.startswith("~$")


def _is_reparse_dir(entry: os.DirEntry) -> bool:
    """True for Windows junctions and other reparse-point folders.

    `DirEntry.is_symlink()` does not catch junctions. Old Windows system drives
    are full of them ("Documents and Settings", "My Music" inside "Documents",
    "Application Data" pointing at itself), and following them either loops
    forever or walks into the *current* PC's C:\\Users through an absolute target.
    """
    attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def scan_volume(
    conn: sqlite3.Connection,
    volume: sqlite3.Row,
    root: Path,
    progress: ProgressCallback | None = None,
    progress_every: float = 2.0,
) -> ScanStats:
    """Walk `root` and record every file of `volume` in the catalog."""
    cur = conn.execute(
        "INSERT INTO scans(volume_id, started_at, status) VALUES (?, ?, 'running')",
        (volume["id"], utc_now()),
    )
    conn.commit()
    stats = ScanStats(scan_id=cur.lastrowid)

    batch: list[dict] = []
    last_report = 0.0
    status = "interrupted"

    def flush() -> None:
        if batch:
            conn.executemany(UPSERT_FILE, batch)
            batch.clear()
        conn.execute(
            "UPDATE scans SET files_seen = ?, bytes_seen = ?, error_count = ? WHERE id = ?",
            (stats.files_seen, stats.bytes_seen, stats.errors, stats.scan_id),
        )
        conn.commit()

    def record_error(path: Path, error: Exception) -> None:
        stats.errors += 1
        conn.execute(
            "INSERT INTO scan_errors(scan_id, path, error) VALUES (?, ?, ?)",
            (stats.scan_id, str(path), f"{type(error).__name__}: {error}"),
        )

    try:
        stack: list[Path] = [root]
        while stack:
            directory = stack.pop()
            stats.current_dir = str(directory)
            try:
                with os.scandir(os_path(directory)) as entries:
                    children = list(entries)
            except OSError as error:
                record_error(directory, error)
                continue

            subdirs: list[Path] = []
            for entry in children:
                path = directory / entry.name
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if _is_reparse_dir(entry):
                            stats.skipped_links += 1
                            continue
                        if not _is_ignored_dir(entry.name):
                            subdirs.append(path)
                        continue
                    if not entry.is_file(follow_symlinks=False) or _is_ignored_file(entry.name):
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError as error:
                    record_error(path, error)
                    continue

                extension = Path(entry.name).suffix.lower()
                kind = config.media_kind_for(extension)
                batch.append(
                    {
                        "volume_id": volume["id"],
                        "rel_path": to_rel_path(root, path),
                        "name": entry.name,
                        "extension": extension,
                        "media_kind": kind,
                        "size": st.st_size,
                        "mtime": st.st_mtime,
                        "ctime": getattr(st, "st_birthtime", None) or st.st_ctime,
                        "scan_id": stats.scan_id,
                        "metadata_status": "pending" if kind in config.METADATA_KINDS else "skipped",
                        "visual_status": "pending" if kind in config.VISUAL_KINDS else "skipped",
                        "probe_status": "pending" if kind == "video" else "skipped",
                    }
                )
                stats.files_seen += 1
                stats.bytes_seen += st.st_size
                if len(batch) >= config.SCAN_COMMIT_EVERY:
                    flush()

            # Reverse so the walk visits folders in alphabetical order.
            stack.extend(sorted(subdirs, key=lambda p: p.name.lower(), reverse=True))

            now = time.monotonic()
            if progress and now - last_report >= progress_every:
                last_report = now
                progress(stats)

        status = "finished"
    finally:
        flush()
        if status == "finished":
            # Files from earlier scans that were not seen this time are gone from the drive.
            conn.execute(
                "UPDATE files SET missing = 1 WHERE volume_id = ? AND last_seen_scan IS NOT ?",
                (volume["id"], stats.scan_id),
            )
            conn.execute("UPDATE volumes SET last_scanned_at = ? WHERE id = ?", (utc_now(), volume["id"]))
        conn.execute(
            "UPDATE scans SET finished_at = ?, status = ? WHERE id = ?",
            (utc_now(), status, stats.scan_id),
        )
        conn.commit()
        if progress:
            progress(stats)

    return stats
