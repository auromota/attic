"""SQLite catalog: schema and connection helpers.

The catalog is the single source of truth. It describes every file on every
registered volume, so decisions can be made while a drive is disconnected.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_info (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS volumes (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL UNIQUE,      -- friendly name chosen by the user
    serial           TEXT,                      -- filesystem serial, used to recognize the drive again
    label            TEXT,                      -- label reported by the OS
    root_path        TEXT NOT NULL,             -- last known mount point / scanned root
    total_bytes      INTEGER,
    registered_at    TEXT NOT NULL,
    last_scanned_at  TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_volumes_serial ON volumes(serial) WHERE serial IS NOT NULL;

CREATE TABLE IF NOT EXISTS scans (
    id           INTEGER PRIMARY KEY,
    volume_id    INTEGER NOT NULL REFERENCES volumes(id),
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    status       TEXT NOT NULL,                 -- running | finished | interrupted
    files_seen   INTEGER NOT NULL DEFAULT 0,
    bytes_seen   INTEGER NOT NULL DEFAULT 0,
    error_count  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS scan_errors (
    id        INTEGER PRIMARY KEY,
    scan_id   INTEGER NOT NULL REFERENCES scans(id),
    path      TEXT NOT NULL,
    error     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS files (
    id               INTEGER PRIMARY KEY,
    volume_id        INTEGER NOT NULL REFERENCES volumes(id),
    rel_path         TEXT NOT NULL,             -- path relative to the volume root, '/' separated
    name             TEXT NOT NULL,
    extension        TEXT NOT NULL,             -- lowercase, with dot ('' when none)
    media_kind       TEXT NOT NULL,
    size             INTEGER NOT NULL,
    mtime            REAL NOT NULL,
    ctime            REAL,
    last_seen_scan   INTEGER REFERENCES scans(id),
    missing          INTEGER NOT NULL DEFAULT 0, -- 1 when a later scan no longer found it
    partial_hash     TEXT,
    full_hash        TEXT,
    hash_error       TEXT,
    metadata_status  TEXT NOT NULL DEFAULT 'pending', -- pending | done | skipped | error
    metadata_json    TEXT,
    capture_date     TEXT,                      -- ISO 8601 from EXIF/QuickTime when available
    camera_make      TEXT,
    camera_model     TEXT,
    width            INTEGER,
    height           INTEGER,
    duration_seconds REAL,
    UNIQUE (volume_id, rel_path)
);
CREATE INDEX IF NOT EXISTS ix_files_size ON files(size);
CREATE INDEX IF NOT EXISTS ix_files_partial ON files(size, partial_hash);
CREATE INDEX IF NOT EXISTS ix_files_full ON files(full_hash);
CREATE INDEX IF NOT EXISTS ix_files_kind ON files(media_kind);

-- Which copy to keep for each set of identical files. Keyed by content hash so
-- the decision survives rescans and catalog rebuilds.
CREATE TABLE IF NOT EXISTS duplicate_resolutions (
    full_hash       TEXT PRIMARY KEY,
    keeper_file_id  INTEGER NOT NULL REFERENCES files(id),
    decided_by      TEXT NOT NULL,              -- auto | user
    decided_at      TEXT NOT NULL
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Open (and create if needed) the catalog database."""
    db_path = Path(db_path)
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    init_schema(conn)
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    row = conn.execute("SELECT version FROM schema_info").fetchone()
    if row is None:
        conn.execute("INSERT INTO schema_info(version) VALUES (?)", (SCHEMA_VERSION,))
    elif row["version"] != SCHEMA_VERSION:
        raise RuntimeError(
            f"Catalog schema version {row['version']} is not supported (expected {SCHEMA_VERSION})."
        )
    conn.commit()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
