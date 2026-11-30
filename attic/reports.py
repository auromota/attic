"""Aggregate numbers for the dashboard and the CLI report."""

from __future__ import annotations

import sqlite3

from . import duplicates


def human_bytes(value: int | float | None) -> str:
    if value is None:
        return "-"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(size) < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def volume_totals(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT v.id, v.name, v.label, v.serial, v.root_path, v.total_bytes, v.last_scanned_at,
               COUNT(f.id) AS files, COALESCE(SUM(f.size), 0) AS bytes,
               (SELECT error_count FROM scans s WHERE s.volume_id = v.id ORDER BY s.id DESC LIMIT 1) AS last_errors,
               (SELECT status FROM scans s WHERE s.volume_id = v.id ORDER BY s.id DESC LIMIT 1) AS last_status
        FROM volumes v
        LEFT JOIN files f ON f.volume_id = v.id AND f.missing = 0
        GROUP BY v.id
        ORDER BY v.name
        """
    ).fetchall()


def kind_totals(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT media_kind, COUNT(*) AS files, SUM(size) AS bytes FROM files WHERE missing = 0"
        " GROUP BY media_kind ORDER BY bytes DESC"
    ).fetchall()


def year_totals(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Files per year, using the capture date when known, else the modification date."""
    return conn.execute(
        """
        SELECT COALESCE(substr(capture_date, 1, 4), strftime('%Y', mtime, 'unixepoch')) AS year,
               COUNT(*) AS files, SUM(size) AS bytes,
               SUM(CASE WHEN capture_date IS NOT NULL THEN 1 ELSE 0 END) AS dated_by_metadata
        FROM files WHERE missing = 0
        GROUP BY year ORDER BY year
        """
    ).fetchall()


def pending_work(conn: sqlite3.Connection) -> dict[str, int]:
    row = conn.execute(
        """
        SELECT
          (SELECT COUNT(*) FROM files f JOIN (SELECT size FROM files WHERE missing = 0 AND size > 0
             GROUP BY size HAVING COUNT(*) > 1) s ON s.size = f.size
           WHERE f.missing = 0 AND f.partial_hash IS NULL AND f.hash_error IS NULL) AS hash_pending,
          (SELECT COUNT(*) FROM files WHERE missing = 0 AND metadata_status = 'pending') AS metadata_pending,
          (SELECT COUNT(*) FROM files WHERE hash_error IS NOT NULL) AS hash_errors,
          (SELECT COUNT(*) FROM files WHERE missing = 0 AND visual_status = 'pending') AS visual_pending
        """
    ).fetchone()
    return dict(row)


def overview(conn: sqlite3.Connection) -> dict:
    totals = conn.execute(
        "SELECT COUNT(*) AS files, COALESCE(SUM(size), 0) AS bytes FROM files WHERE missing = 0"
    ).fetchone()
    dup = duplicates.summary(conn)
    return {
        "files": totals["files"],
        "bytes": totals["bytes"],
        "duplicate_groups": dup.groups,
        "redundant_files": dup.redundant_files,
        "redundant_bytes": dup.redundant_bytes,
        "unique_bytes": totals["bytes"] - dup.redundant_bytes,
        **pending_work(conn),
    }
