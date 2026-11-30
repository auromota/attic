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

SCHEMA_VERSION = 4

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


# Each entry upgrades the catalog from version N-1 to N. Never edit a released
# migration: add a new one, so existing catalogs keep upgrading in order.
MIGRATIONS: dict[int, str] = {
    2: """
-- Phase 2b: perceptual hashes, thumbnails, RAW+JPEG pairs, similar photos and duplicate folders.
ALTER TABLE files ADD COLUMN phash INTEGER;            -- 64-bit perceptual hash, stored signed
ALTER TABLE files ADD COLUMN visual_status TEXT NOT NULL DEFAULT 'skipped'; -- pending | done | flat | error | skipped
ALTER TABLE files ADD COLUMN visual_error TEXT;
ALTER TABLE files ADD COLUMN has_thumb INTEGER NOT NULL DEFAULT 0;
UPDATE files SET visual_status = 'pending' WHERE media_kind IN ('image', 'video');
CREATE INDEX IF NOT EXISTS ix_files_visual ON files(visual_status);

-- RAW and JPEG files of the same shot. Recomputed by `attic pairs`.
CREATE TABLE IF NOT EXISTS raw_jpeg_pairs (
    raw_file_id   INTEGER NOT NULL REFERENCES files(id),
    jpeg_file_id  INTEGER NOT NULL REFERENCES files(id),
    matched_by    TEXT NOT NULL,                -- capture_date | same_folder
    PRIMARY KEY (raw_file_id, jpeg_file_id)
);

-- Groups of visually similar photos. Recomputed by `attic similar`.
CREATE TABLE IF NOT EXISTS similar_groups (
    file_id   INTEGER PRIMARY KEY REFERENCES files(id),
    group_id  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_similar_group ON similar_groups(group_id);

-- What the user decided for each file of a similar group. Per file, so it
-- survives regrouping.
CREATE TABLE IF NOT EXISTS similar_decisions (
    file_id     INTEGER PRIMARY KEY REFERENCES files(id),
    decision    TEXT NOT NULL CHECK (decision IN ('keep', 'discard')),
    decided_at  TEXT NOT NULL
);

-- Folders whose whole content also exists in another folder. Recomputed by `attic dupes`.
CREATE TABLE IF NOT EXISTS folder_duplicates (
    id               INTEGER PRIMARY KEY,
    volume_id        INTEGER NOT NULL REFERENCES volumes(id),
    rel_dir          TEXT NOT NULL,             -- '' is the volume root
    file_count       INTEGER NOT NULL,
    bytes            INTEGER NOT NULL,
    other_volume_id  INTEGER NOT NULL REFERENCES volumes(id),
    other_rel_dir    TEXT NOT NULL,
    identical        INTEGER NOT NULL           -- 1 when the other folder holds exactly the same content
);

-- One decision per folder pair: "keep the copies in A, not in B".
CREATE TABLE IF NOT EXISTS folder_decisions (
    id                INTEGER PRIMARY KEY,
    keep_volume_id    INTEGER NOT NULL REFERENCES volumes(id),
    keep_rel_dir      TEXT NOT NULL,
    drop_volume_id    INTEGER NOT NULL REFERENCES volumes(id),
    drop_rel_dir      TEXT NOT NULL,
    files_changed     INTEGER NOT NULL,
    decided_at        TEXT NOT NULL
);
""",
    3: """
-- Phase 3: GPS position and where the capture time came from.
ALTER TABLE files ADD COLUMN gps_lat REAL;
ALTER TABLE files ADD COLUMN gps_lon REAL;
ALTER TABLE files ADD COLUMN capture_source TEXT;    -- exif | quicktime_local | quicktime_utc | camera_local
UPDATE files SET
    gps_lat = json_extract(metadata_json, '$.GPSLatitude'),
    gps_lon = json_extract(metadata_json, '$.GPSLongitude')
WHERE metadata_json IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_files_capture ON files(capture_date);

-- Dates guessed for photos/videos without one. The user confirms them.
CREATE TABLE IF NOT EXISTS date_inferences (
    file_id     INTEGER PRIMARY KEY REFERENCES files(id),
    value       TEXT NOT NULL,                  -- YYYY-MM-DD[THH:MM:SS], YYYY-MM or YYYY
    precision   TEXT NOT NULL,                  -- day | month | year
    source      TEXT NOT NULL,                  -- filename | sequence | neighbors | folder | mtime
    confidence  TEXT NOT NULL,                  -- high | medium | low
    detail      TEXT,
    status      TEXT NOT NULL DEFAULT 'suggested', -- suggested | confirmed | rejected
    decided_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_date_inferences_status ON date_inferences(status);

-- Suggested and confirmed events of the Galeria Pessoal.
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL,                  -- trip | busy
    start_at    TEXT NOT NULL,                  -- first photo (ISO local time)
    end_at      TEXT NOT NULL,                  -- last photo
    start_day   TEXT NOT NULL,
    end_day     TEXT NOT NULL,
    item_count  INTEGER NOT NULL,
    lat         REAL,                           -- where most photos were taken, when known
    lon         REAL,
    name        TEXT,
    status      TEXT NOT NULL DEFAULT 'suggested', -- suggested | confirmed | rejected
    created_at  TEXT NOT NULL,
    decided_at  TEXT
);
CREATE TABLE IF NOT EXISTS event_files (
    file_id   INTEGER PRIMARY KEY REFERENCES files(id),
    event_id  INTEGER NOT NULL REFERENCES events(id)
);
CREATE INDEX IF NOT EXISTS ix_event_files_event ON event_files(event_id);

-- Rules written by the user: everything under a source folder goes to a target.
CREATE TABLE IF NOT EXISTS user_rules (
    id               INTEGER PRIMARY KEY,
    volume_id        INTEGER REFERENCES volumes(id),  -- NULL: any drive
    source_prefix    TEXT NOT NULL,                   -- folder relative to the drive root, '/' separated
    target           TEXT NOT NULL,                   -- e.g. 'Trabalho/Cliente X'
    keep_subfolders  INTEGER NOT NULL DEFAULT 1,
    created_at       TEXT NOT NULL
);

-- Content labels from the local AI (CLIP on the GPU). Filled by `attic classify`.
CREATE TABLE IF NOT EXISTS ai_labels (
    file_id  INTEGER PRIMARY KEY REFERENCES files(id),
    label    TEXT NOT NULL,
    score    REAL NOT NULL,
    model    TEXT NOT NULL
);

-- Where each kept file will go. Recomputed by `attic plan`; confirmations are
-- kept while the target stays the same.
CREATE TABLE IF NOT EXISTS proposals (
    file_id      INTEGER PRIMARY KEY REFERENCES files(id),
    area         TEXT NOT NULL,                 -- top folder, e.g. 'Galeria Pessoal'
    target_dir   TEXT NOT NULL,                 -- relative to the destination root, '/' separated
    target_name  TEXT NOT NULL,
    batch_dir    TEXT NOT NULL,                 -- review group: the month for the gallery, else target_dir
    reason       TEXT NOT NULL,                 -- camera | event | received | user_rule | junk | folder_keyword | triage | similar_discard | ai
    detail       TEXT,
    confidence   TEXT NOT NULL,                 -- high | medium | low
    status       TEXT NOT NULL,                 -- proposed | confirmed | waiting
    decided_at   TEXT
);
CREATE INDEX IF NOT EXISTS ix_proposals_area ON proposals(area, status);
""",
    4: """
-- Phase 4 and 5: video details, settings, compression marks, encode queue, copies.
ALTER TABLE files ADD COLUMN probe_status TEXT NOT NULL DEFAULT 'skipped'; -- pending | done | error | skipped
ALTER TABLE files ADD COLUMN video_codec TEXT;
ALTER TABLE files ADD COLUMN video_bitrate INTEGER;  -- bits per second (whole file)
ALTER TABLE files ADD COLUMN frame_rate REAL;
ALTER TABLE files ADD COLUMN bit_depth INTEGER;
ALTER TABLE files ADD COLUMN hdr TEXT;               -- pq | hlg | NULL
ALTER TABLE files ADD COLUMN probe_json TEXT;
UPDATE files SET probe_status = 'pending' WHERE media_kind = 'video';

CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- Keep original / compress / decide later, set on folders (or single files) of the
-- planned structure. A file takes the mark of its nearest marked folder.
CREATE TABLE IF NOT EXISTS compression_marks (
    path        TEXT PRIMARY KEY,              -- planned folder ('' = everything) or folder/file name
    mark        TEXT NOT NULL CHECK (mark IN ('keep', 'compress', 'later')),
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS encode_jobs (
    id                 INTEGER PRIMARY KEY,
    file_id            INTEGER NOT NULL REFERENCES files(id),
    preset             TEXT NOT NULL,
    is_test            INTEGER NOT NULL DEFAULT 0,
    status             TEXT NOT NULL,          -- queued | running | done | failed | approved | rejected
    output_path        TEXT,                   -- absolute path in the work folder
    output_size        INTEGER,
    source_duration    REAL,
    output_duration    REAL,
    metadata_restored  INTEGER NOT NULL DEFAULT 0,
    error              TEXT,
    created_at         TEXT NOT NULL,
    started_at         TEXT,
    finished_at        TEXT,
    decided_at         TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_encode_jobs_real ON encode_jobs(file_id) WHERE is_test = 0;

-- Phase 5: batches copied into the Sync folder and every file operation done there.
CREATE TABLE IF NOT EXISTS sync_batches (
    id           INTEGER PRIMARY KEY,
    units        TEXT NOT NULL,                -- planned folders in this batch, one per line
    files        INTEGER NOT NULL,
    bytes        INTEGER NOT NULL,
    status       TEXT NOT NULL,                -- planned | copying | copied | uploaded | undone
    created_at   TEXT NOT NULL,
    copied_at    TEXT,
    uploaded_at  TEXT
);

CREATE TABLE IF NOT EXISTS sync_items (
    id             INTEGER PRIMARY KEY,
    batch_id       INTEGER NOT NULL REFERENCES sync_batches(id),
    file_id        INTEGER NOT NULL REFERENCES files(id),
    encode_job_id  INTEGER REFERENCES encode_jobs(id),  -- set when the AV1 version is copied
    dest_rel_path  TEXT NOT NULL,              -- relative to the Sync folder
    size           INTEGER NOT NULL,
    status         TEXT NOT NULL,              -- pending | copied | failed | undone
    sha256         TEXT,
    error          TEXT,
    copied_at      TEXT
);
CREATE INDEX IF NOT EXISTS ix_sync_items_file ON sync_items(file_id, status);
CREATE INDEX IF NOT EXISTS ix_sync_items_batch ON sync_items(batch_id);

-- Append-only log of every file operation in the Sync and work folders.
CREATE TABLE IF NOT EXISTS move_log (
    id          INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,
    action      TEXT NOT NULL,                 -- copy | move | undo
    file_id     INTEGER REFERENCES files(id),
    volume_id   INTEGER REFERENCES volumes(id),
    source      TEXT NOT NULL,                 -- drive-relative path or absolute path
    destination TEXT NOT NULL,
    sha256      TEXT,
    batch_id    INTEGER REFERENCES sync_batches(id)
);
""",
}


def init_schema(conn: sqlite3.Connection) -> None:
    """Create a new catalog or upgrade an older one to SCHEMA_VERSION."""
    conn.executescript(SCHEMA)
    row = conn.execute("SELECT version FROM schema_info").fetchone()
    if row is None:
        conn.execute("INSERT INTO schema_info(version) VALUES (1)")
        version = 1
    else:
        version = row["version"]
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"Catalog schema version {version} is newer than this program ({SCHEMA_VERSION}). Update Attic."
        )
    conn.commit()
    while version < SCHEMA_VERSION:
        version += 1
        # executescript commits first; the script itself runs as one transaction.
        conn.executescript(f"BEGIN;\n{MIGRATIONS[version]}\nUPDATE schema_info SET version = {version};\nCOMMIT;")


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
