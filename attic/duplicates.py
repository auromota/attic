"""Exact duplicate groups and the choice of which copy to keep.

Nothing is deleted here. Choosing a keeper only records a decision in the
catalog; later phases use it to copy one file and leave the rest behind.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from .db import utc_now

# Folder or file name fragments that say "this is not the meaningful copy".
GENERIC_PATH_TOKENS = (
    "nova pasta",
    "new folder",
    "sem título",
    "sem titulo",
    "untitled",
    "copy",
    "cópia",
    "copia",
    "backup",
    "bkp",
    "temp",
    "tmp",
    "downloads",
    "download",
    "lixo",
    "recycle",
    "recovered",
    "recuperado",
    "found.000",
)

NUMBERED_COPY = re.compile(r"\(\d+\)|\s-\s(copy|cópia|copia)\b", re.IGNORECASE)
DEVICE_FOLDER = re.compile(r"^(dcim|\d{3}[a-z_]{5}|100apple|camera|câmera)$", re.IGNORECASE)


@dataclass
class DuplicateSummary:
    groups: int
    redundant_files: int
    redundant_bytes: int


def path_score(rel_path: str) -> int:
    """Higher means the path tells more about the file (e.g. an event folder name)."""
    parts = rel_path.split("/")
    folders, name = parts[:-1], parts[-1]
    score = 0
    for folder in folders:
        lower = folder.lower()
        if any(token in lower for token in GENERIC_PATH_TOKENS) or NUMBERED_COPY.search(folder):
            score -= 3
        elif DEVICE_FOLDER.match(folder):
            score += 0  # camera dump folders say nothing about the content
        elif len(re.sub(r"[^a-zA-ZÀ-ÿ]", "", folder)) >= 3:
            score += 2
        else:
            score += 1
    if NUMBERED_COPY.search(name):
        score -= 4
    return score


def metadata_score(row: sqlite3.Row) -> int:
    score = 0
    if row["capture_date"]:
        score += 2
    if row["camera_model"]:
        score += 1
    return score


def keeper_sort_key(row: sqlite3.Row) -> tuple:
    """Best copy first: richest metadata, most descriptive path, oldest, stable tie-break."""
    return (-metadata_score(row), -path_score(row["rel_path"]), row["mtime"], row["volume_id"], row["rel_path"])


def choose_keeper(rows: list[sqlite3.Row]) -> sqlite3.Row:
    return min(rows, key=keeper_sort_key)


GROUPS_QUERY = """
SELECT full_hash, size, COUNT(*) AS copies
FROM files
WHERE missing = 0 AND full_hash IS NOT NULL
GROUP BY full_hash
HAVING COUNT(*) > 1
"""


def summary(conn: sqlite3.Connection) -> DuplicateSummary:
    row = conn.execute(
        f"SELECT COUNT(*) AS groups, COALESCE(SUM(copies - 1), 0) AS redundant,"
        f" COALESCE(SUM((copies - 1) * size), 0) AS bytes FROM ({GROUPS_QUERY})"
    ).fetchone()
    return DuplicateSummary(row["groups"], row["redundant"], row["bytes"])


def group_files(conn: sqlite3.Connection, full_hash: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT f.*, v.name AS volume_name FROM files f JOIN volumes v ON v.id = f.volume_id"
        " WHERE f.full_hash = ? AND f.missing = 0 ORDER BY v.name, f.rel_path",
        (full_hash,),
    ).fetchall()


def auto_resolve(conn: sqlite3.Connection) -> int:
    """Pick a keeper for every group without a valid decision. User choices are kept."""
    decided = 0
    for group in conn.execute(GROUPS_QUERY).fetchall():
        rows = group_files(conn, group["full_hash"])
        existing = conn.execute(
            "SELECT keeper_file_id, decided_by FROM duplicate_resolutions WHERE full_hash = ?",
            (group["full_hash"],),
        ).fetchone()
        if existing and any(r["id"] == existing["keeper_file_id"] for r in rows):
            continue  # still valid (user or auto)
        keeper = choose_keeper(rows)
        conn.execute(
            "INSERT INTO duplicate_resolutions(full_hash, keeper_file_id, decided_by, decided_at)"
            " VALUES (?, ?, 'auto', ?)"
            " ON CONFLICT(full_hash) DO UPDATE SET keeper_file_id = excluded.keeper_file_id,"
            " decided_by = 'auto', decided_at = excluded.decided_at",
            (group["full_hash"], keeper["id"], utc_now()),
        )
        decided += 1
    conn.commit()
    return decided


def set_keeper(conn: sqlite3.Connection, full_hash: str, file_id: int) -> None:
    rows = group_files(conn, full_hash)
    if not any(r["id"] == file_id for r in rows):
        raise ValueError("That file is not part of this duplicate group.")
    conn.execute(
        "INSERT INTO duplicate_resolutions(full_hash, keeper_file_id, decided_by, decided_at)"
        " VALUES (?, ?, 'user', ?)"
        " ON CONFLICT(full_hash) DO UPDATE SET keeper_file_id = excluded.keeper_file_id,"
        " decided_by = 'user', decided_at = excluded.decided_at",
        (full_hash, file_id, utc_now()),
    )
    conn.commit()


def list_groups(
    conn: sqlite3.Connection,
    limit: int = 50,
    offset: int = 0,
    media_kind: str | None = None,
) -> list[dict]:
    """Duplicate groups ordered by wasted space, each with its files and keeper."""
    kind_filter = "AND media_kind = ?" if media_kind else ""
    params: list = [media_kind] if media_kind else []
    groups = conn.execute(
        f"""
        SELECT g.full_hash, g.size, g.copies, (g.copies - 1) * g.size AS wasted,
               r.keeper_file_id, r.decided_by
        FROM (SELECT full_hash, size, COUNT(*) AS copies FROM files
              WHERE missing = 0 AND full_hash IS NOT NULL {kind_filter}
              GROUP BY full_hash HAVING COUNT(*) > 1) g
        LEFT JOIN duplicate_resolutions r ON r.full_hash = g.full_hash
        ORDER BY wasted DESC, g.full_hash
        LIMIT ? OFFSET ?
        """,
        (*params, limit, offset),
    ).fetchall()
    return [
        {
            "full_hash": g["full_hash"],
            "size": g["size"],
            "copies": g["copies"],
            "wasted": g["wasted"],
            "keeper_file_id": g["keeper_file_id"],
            "decided_by": g["decided_by"],
            "files": group_files(conn, g["full_hash"]),
        }
        for g in groups
    ]
