"""RAW + JPEG files of the same shot.

Cameras set to "RAW + JPEG" write two files per click with the same base name
(DSC_0412.NEF and DSC_0412.JPG). They are not duplicates: they must stay
together, and later phases move them as one unit.

A RAW and a JPEG are paired when they share the base name and either
- have the same capture date (works even when they ended up in different folders), or
- sit in the same folder and at least one of them has no capture date.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from pathlib import PurePosixPath

# Extensions that the camera writes next to a RAW file.
COMPANION_EXTENSIONS = {".jpg", ".jpeg", ".heic", ".heif"}


def _stem(name: str) -> str:
    return PurePosixPath(name).stem.casefold()


def _folder(rel_path: str) -> str:
    return rel_path.rpartition("/")[0]


def find_pairs(conn: sqlite3.Connection) -> int:
    """Recompute the raw_jpeg_pairs table. Returns the number of pairs."""
    raws = conn.execute(
        "SELECT id, volume_id, rel_path, name, capture_date FROM files WHERE missing = 0 AND media_kind = 'raw'"
    ).fetchall()
    placeholders = ",".join("?" * len(COMPANION_EXTENSIONS))
    companions = conn.execute(
        "SELECT id, volume_id, rel_path, name, capture_date FROM files"
        f" WHERE missing = 0 AND extension IN ({placeholders})",
        tuple(COMPANION_EXTENSIONS),
    ).fetchall()

    by_date: dict[tuple[str, str], list[sqlite3.Row]] = defaultdict(list)
    by_folder: dict[tuple[int, str, str], list[sqlite3.Row]] = defaultdict(list)
    for row in companions:
        stem = _stem(row["name"])
        if row["capture_date"]:
            by_date[(stem, row["capture_date"])].append(row)
        by_folder[(row["volume_id"], _folder(row["rel_path"]), stem)].append(row)

    pairs: dict[tuple[int, int], str] = {}
    for raw in raws:
        stem = _stem(raw["name"])
        if raw["capture_date"]:
            for jpeg in by_date.get((stem, raw["capture_date"]), ()):
                pairs[(raw["id"], jpeg["id"])] = "capture_date"
        for jpeg in by_folder.get((raw["volume_id"], _folder(raw["rel_path"]), stem), ()):
            if raw["capture_date"] and jpeg["capture_date"]:
                continue  # both dated: only the date rule may pair them
            pairs.setdefault((raw["id"], jpeg["id"]), "same_folder")

    conn.execute("DELETE FROM raw_jpeg_pairs")
    conn.executemany(
        "INSERT INTO raw_jpeg_pairs(raw_file_id, jpeg_file_id, matched_by) VALUES (?, ?, ?)",
        [(raw_id, jpeg_id, how) for (raw_id, jpeg_id), how in pairs.items()],
    )
    conn.commit()
    return len(pairs)


def summary(conn: sqlite3.Connection) -> dict:
    row = conn.execute(
        "SELECT COUNT(*) AS pairs, COUNT(DISTINCT raw_file_id) AS raws FROM raw_jpeg_pairs"
    ).fetchone()
    unpaired = conn.execute(
        "SELECT COUNT(*) FROM files WHERE missing = 0 AND media_kind = 'raw'"
        " AND id NOT IN (SELECT raw_file_id FROM raw_jpeg_pairs)"
    ).fetchone()[0]
    return {"pairs": row["pairs"], "paired_raws": row["raws"], "raws_without_jpeg": unpaired}


def companions_of(conn: sqlite3.Connection, file_id: int) -> list[int]:
    """Ids of the files paired with `file_id` (either side of the pair)."""
    rows = conn.execute(
        "SELECT jpeg_file_id AS other FROM raw_jpeg_pairs WHERE raw_file_id = ?"
        " UNION SELECT raw_file_id FROM raw_jpeg_pairs WHERE jpeg_file_id = ?",
        (file_id, file_id),
    ).fetchall()
    return [row["other"] for row in rows]
