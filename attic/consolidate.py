"""Phase 5: copy the plan into the local Sync folder, in batches, verified.

Sync.com has no public API, so the official Sync app uploads whatever lands
in its folder. Attic only copies:

1. `plan_batch` picks the next planned folders (e.g. Galeria Pessoal/2019)
   up to a size limit. A new batch waits until the previous one is marked
   uploaded, so the Sync folder never fills the disk.
2. `copy_batch` copies each file through a staging folder next to the Sync
   folder (same disk, so the final move is instant and the Sync app never sees
   half-written files). SHA-256 is computed while reading the source and again
   from the written copy; only a match counts. File dates are kept.
3. The user marks the batch uploaded once the Sync app finishes.

What is copied: confirmed proposals of every area, plus everything in
_Triagem (it goes up as _Triagem). _Para Apagar is never copied: it is only a
list (`discard_list`); those files stay on the old drives. Approved AV1
encodes replace their originals.

Every operation is logged (move_log). Undo moves copies out of the Sync
folder into the work folder; nothing is ever deleted. If the plan changes
after a copy (a date confirmed, an event named), `relocate` moves the copy
inside the Sync folder, or out of it when the file became a discard.
"""

from __future__ import annotations

import csv
import hashlib
import os
import shutil
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import volumes
from .db import utc_now
from .paths import from_rel_path, os_path
from .plan import AREAS, DISCARD, TRIAGE

CHUNK = 4 * 1024 * 1024
FREE_SPACE_MARGIN = 1.02  # keep 2% extra free
STAGING_NAME = ".attic-staging"


@dataclass
class CopyStats:
    copied: int = 0
    already_there: int = 0
    failed: int = 0
    skipped_disconnected: int = 0
    bytes: int = 0
    offline_volumes: set[str] = field(default_factory=set)


# --- what goes where -----------------------------------------------------------------

PLANNED = f"""
SELECT f.id AS file_id, f.size, f.volume_id, f.rel_path, f.mtime, v.name AS volume_name,
       p.area, p.target_dir, p.target_name, p.status,
       j.id AS job_id, j.output_path, j.output_size
FROM proposals p
JOIN files f ON f.id = p.file_id
JOIN volumes v ON v.id = f.volume_id
LEFT JOIN encode_jobs j ON j.file_id = f.id AND j.is_test = 0 AND j.status = 'approved'
WHERE p.area != '{DISCARD}' AND (p.status = 'confirmed' OR p.area = '{TRIAGE}')
"""


def _dest(row: sqlite3.Row) -> str:
    name = row["target_name"]
    if row["job_id"] is not None:
        name = PurePosixPath(name).stem + ".mp4"  # the AV1 version is always MP4
    return f"{row['target_dir']}/{name}"


def planned_items(conn: sqlite3.Connection) -> dict[int, dict]:
    """file_id -> what should be in the Sync folder for it right now."""
    items = {}
    used: set[str] = set()
    for row in conn.execute(PLANNED + " ORDER BY f.id").fetchall():
        dest = _dest(row)
        if dest.casefold() in used:  # VID.MOV became VID.mp4 next to an existing VID.mp4
            stem, _, ext = dest.rpartition(".")
            dest = f"{stem} (av1).{ext}"
        used.add(dest.casefold())
        items[row["file_id"]] = {
            **dict(row), "dest": dest,
            "copy_size": row["output_size"] if row["job_id"] is not None else row["size"],
        }
    return items


def unit_of(dest: str) -> str:
    """Batches are built from whole units: area + first folder (Galeria Pessoal/2019, Trabalho/ACME)."""
    return "/".join(dest.split("/")[:2]) if dest.count("/") >= 2 else dest.split("/")[0]


def _copied(conn: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    return {
        row["file_id"]: row
        for row in conn.execute(
            "SELECT i.* FROM sync_items i JOIN sync_batches b ON b.id = i.batch_id"
            " WHERE i.status IN ('pending', 'copied', 'failed') AND b.status != 'undone'"
        )
    }


# --- batches -----------------------------------------------------------------------

def open_batch(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM sync_batches WHERE status IN ('planned', 'copying', 'copied') ORDER BY id LIMIT 1"
    ).fetchone()


def plan_batch(conn: sqlite3.Connection, max_bytes: int, force: bool = False) -> int | None:
    """Create the next batch. Returns its id, or None when everything is already copied."""
    current = open_batch(conn)
    if current is not None and not force:
        raise ValueError(
            f"Batch #{current['id']} is {current['status']}. Copy it and mark it uploaded when the Sync app "
            "finishes (or use --force)."
        )
    copied = _copied(conn)
    pending = [item for file_id, item in planned_items(conn).items() if file_id not in copied]
    if not pending:
        return None
    order = {area: index for index, area in enumerate(AREAS)}
    units: dict[str, list[dict]] = defaultdict(list)
    for item in pending:
        units[unit_of(item["dest"])].append(item)
    chosen: list[dict] = []
    names: list[str] = []
    total = 0
    for unit in sorted(units, key=lambda u: (order.get(u.split("/")[0], len(AREAS)), u)):
        unit_items = sorted(units[unit], key=lambda i: i["dest"])
        unit_bytes = sum(i["copy_size"] for i in unit_items)
        if total + unit_bytes <= max_bytes:
            chosen += unit_items
            names.append(unit)
            total += unit_bytes
        elif not chosen:
            # A single unit bigger than the limit: take as many of its files as fit.
            for item in unit_items:
                if total + item["copy_size"] > max_bytes and chosen:
                    break
                chosen.append(item)
                total += item["copy_size"]
            names.append(unit + " (part)")
            break
    cur = conn.execute(
        "INSERT INTO sync_batches(units, files, bytes, status, created_at) VALUES (?, ?, ?, 'planned', ?)",
        ("\n".join(names), len(chosen), total, utc_now()),
    )
    batch_id = cur.lastrowid
    conn.executemany(
        "INSERT INTO sync_items(batch_id, file_id, encode_job_id, dest_rel_path, size, status) VALUES (?, ?, ?, ?, ?, 'pending')",
        [(batch_id, i["file_id"], i["job_id"], i["dest"], i["copy_size"]) for i in chosen],
    )
    conn.commit()
    return batch_id


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb", buffering=0) as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_verified(source: str, staging: Path) -> str:
    """Copy source to staging, hashing on the way; re-read the copy and compare."""
    digest = hashlib.sha256()
    staging.parent.mkdir(parents=True, exist_ok=True)
    with open(source, "rb", buffering=0) as reader, open(os_path(staging), "wb") as writer:
        while chunk := reader.read(CHUNK):
            digest.update(chunk)
            writer.write(chunk)
        writer.flush()
        os.fsync(writer.fileno())
    expected = digest.hexdigest()
    actual = _sha256(os_path(staging))
    if actual != expected:
        raise OSError(f"verification failed: copy hash {actual[:12]} != source {expected[:12]}")
    return expected


def _log(conn, action, file_id, volume_id, source, destination, sha256, batch_id) -> None:
    conn.execute(
        "INSERT INTO move_log(at, action, file_id, volume_id, source, destination, sha256, batch_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (utc_now(), action, file_id, volume_id, source, destination, sha256, batch_id),
    )


def _abs(root: Path, rel: str) -> Path:
    return root.joinpath(*rel.split("/"))


def copy_batch(conn: sqlite3.Connection, batch_id: int, sync_dir: Path, progress=None) -> CopyStats:
    batch = conn.execute("SELECT * FROM sync_batches WHERE id = ?", (batch_id,)).fetchone()
    if batch is None or batch["status"] not in ("planned", "copying"):
        raise ValueError(f"Batch #{batch_id} cannot be copied (status: {batch['status'] if batch else 'unknown'}).")
    sync_dir = Path(sync_dir)
    if not sync_dir.is_dir():
        raise FileNotFoundError(f"Sync folder not found: {sync_dir}")
    items = conn.execute(
        "SELECT i.*, f.volume_id, f.rel_path, f.mtime, v.name AS volume_name, j.output_path"
        " FROM sync_items i JOIN files f ON f.id = i.file_id JOIN volumes v ON v.id = f.volume_id"
        " LEFT JOIN encode_jobs j ON j.id = i.encode_job_id"
        " WHERE i.batch_id = ? AND i.status IN ('pending', 'failed') ORDER BY i.dest_rel_path",
        (batch_id,),
    ).fetchall()
    needed = sum(item["size"] for item in items)
    free = shutil.disk_usage(sync_dir).free
    if needed * FREE_SPACE_MARGIN > free:
        raise OSError(f"Not enough free space: the batch needs {needed:,} bytes, the Sync disk has {free:,}.")

    conn.execute("UPDATE sync_batches SET status = 'copying' WHERE id = ?", (batch_id,))
    conn.commit()
    roots = {row["id"]: volumes.locate(row) for row in volumes.list_all(conn)}
    staging_root = sync_dir.parent / STAGING_NAME
    stats = CopyStats()

    for item in items:
        if item["output_path"]:
            source, volume_id, log_source = item["output_path"], None, item["output_path"]
        else:
            root = roots.get(item["volume_id"])
            if root is None:
                stats.skipped_disconnected += 1
                stats.offline_volumes.add(item["volume_name"])
                continue
            source = os_path(from_rel_path(root, item["rel_path"]))
            volume_id, log_source = item["volume_id"], item["rel_path"]
        dest = _abs(sync_dir, item["dest_rel_path"])
        try:
            if dest.exists():
                existing = _sha256(os_path(dest))
                if existing != _sha256(source):
                    raise FileExistsError("a different file already exists at the destination")
                sha, stats.already_there = existing, stats.already_there + 1
            else:
                staging = staging_root / f"{item['id']}.partial"
                sha = _copy_verified(source, staging)
                os.utime(os_path(staging), (item["mtime"], item["mtime"]))
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.replace(os_path(staging), os_path(dest))
                stats.copied += 1
                stats.bytes += item["size"]
            conn.execute("UPDATE sync_items SET status = 'copied', sha256 = ?, error = NULL, copied_at = ? WHERE id = ?",
                         (sha, utc_now(), item["id"]))
            _log(conn, "copy", item["file_id"], volume_id, log_source, item["dest_rel_path"], sha, batch_id)
        except OSError as error:
            stats.failed += 1
            conn.execute("UPDATE sync_items SET status = 'failed', error = ? WHERE id = ?",
                         (f"{type(error).__name__}: {error}"[:500], item["id"]))
        conn.commit()
        if progress:
            progress(stats)

    remaining = conn.execute(
        "SELECT COUNT(*) FROM sync_items WHERE batch_id = ? AND status != 'copied'", (batch_id,)
    ).fetchone()[0]
    if remaining == 0:
        conn.execute("UPDATE sync_batches SET status = 'copied', copied_at = ? WHERE id = ?", (utc_now(), batch_id))
        conn.commit()
    return stats


def mark_uploaded(conn: sqlite3.Connection, batch_id: int) -> None:
    batch = conn.execute("SELECT status FROM sync_batches WHERE id = ?", (batch_id,)).fetchone()
    if batch is None or batch["status"] != "copied":
        raise ValueError(f"Batch #{batch_id} is not fully copied yet.")
    conn.execute("UPDATE sync_batches SET status = 'uploaded', uploaded_at = ? WHERE id = ?", (utc_now(), batch_id))
    conn.commit()


def _move_out(sync_dir: Path, work_dir: Path, rel: str, folder: str) -> str:
    """Move a copy out of the Sync folder into the work folder (never delete). Returns the new path."""
    source = _abs(sync_dir, rel)
    target = _abs(work_dir / folder, rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(os_path(source), os_path(target))
    return str(target)


def undo_batch(conn: sqlite3.Connection, batch_id: int, sync_dir: Path, work_dir: Path) -> int:
    """Take a batch's copies out of the Sync folder (into the work folder)."""
    batch = conn.execute("SELECT * FROM sync_batches WHERE id = ?", (batch_id,)).fetchone()
    if batch is None or batch["status"] == "undone":
        raise ValueError(f"Batch #{batch_id} cannot be undone.")
    moved = 0
    for item in conn.execute("SELECT * FROM sync_items WHERE batch_id = ? AND status = 'copied'", (batch_id,)).fetchall():
        if _abs(Path(sync_dir), item["dest_rel_path"]).exists():
            target = _move_out(Path(sync_dir), Path(work_dir), item["dest_rel_path"], f"undo/batch-{batch_id}")
            _log(conn, "undo", item["file_id"], None, item["dest_rel_path"], target, item["sha256"], batch_id)
            moved += 1
        conn.execute("UPDATE sync_items SET status = 'undone' WHERE id = ?", (item["id"],))
    conn.execute("UPDATE sync_items SET status = 'undone' WHERE batch_id = ? AND status != 'undone'", (batch_id,))
    conn.execute("UPDATE sync_batches SET status = 'undone' WHERE id = ?", (batch_id,))
    conn.commit()
    return moved


def relocate(conn: sqlite3.Connection, sync_dir: Path, work_dir: Path) -> dict:
    """Follow plan changes for files already copied: move inside Sync, or out when no longer planned."""
    planned = planned_items(conn)
    moved = removed = 0
    rows = conn.execute(
        "SELECT i.* FROM sync_items i JOIN sync_batches b ON b.id = i.batch_id"
        " WHERE i.status = 'copied' AND b.status != 'undone'"
    ).fetchall()
    for item in rows:
        target = planned.get(item["file_id"])
        current = _abs(Path(sync_dir), item["dest_rel_path"])
        if target is not None and target["dest"] == item["dest_rel_path"] and target["job_id"] == item["encode_job_id"]:
            continue
        if not current.exists():
            continue
        if target is not None and target["job_id"] == item["encode_job_id"]:
            new = _abs(Path(sync_dir), target["dest"])
            if new.exists():
                continue  # never overwrite; shows up as not moved
            new.parent.mkdir(parents=True, exist_ok=True)
            os.replace(os_path(current), os_path(new))
            _log(conn, "move", item["file_id"], None, item["dest_rel_path"], target["dest"], item["sha256"], item["batch_id"])
            conn.execute("UPDATE sync_items SET dest_rel_path = ? WHERE id = ?", (target["dest"], item["id"]))
            moved += 1
        else:
            # No longer planned (became a discard), or the AV1 version replaced it.
            out = _move_out(Path(sync_dir), Path(work_dir), item["dest_rel_path"], "removed-from-sync")
            _log(conn, "move", item["file_id"], None, item["dest_rel_path"], out, item["sha256"], item["batch_id"])
            conn.execute("UPDATE sync_items SET status = 'removed' WHERE id = ?", (item["id"],))
            removed += 1
    conn.commit()
    return {"moved": moved, "removed": removed}


# --- reports ------------------------------------------------------------------------

def list_batches(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM sync_batches ORDER BY id DESC").fetchall()
    result = []
    for row in rows:
        counts = dict(conn.execute(
            "SELECT status, COUNT(*) FROM sync_items WHERE batch_id = ? GROUP BY status", (row["id"],)
        ).fetchall())
        errors = conn.execute(
            "SELECT dest_rel_path, error FROM sync_items WHERE batch_id = ? AND status = 'failed' LIMIT 5", (row["id"],)
        ).fetchall()
        result.append({**dict(row), "units": row["units"].split("\n"), "counts": counts, "errors": [dict(e) for e in errors]})
    return result


def pending_summary(conn: sqlite3.Connection) -> dict:
    copied = _copied(conn)
    planned = planned_items(conn)
    waiting = [item for file_id, item in planned.items() if file_id not in copied]
    return {"files": len(waiting), "bytes": sum(item["copy_size"] for item in waiting)}


def drive_report(conn: sqlite3.Connection) -> list[dict]:
    """Per drive: can it be retired? Only when every planned file is copied and uploaded."""
    rows = conn.execute(
        """
        SELECT v.id, v.name,
               COUNT(p.file_id) AS planned,
               SUM(p.status != 'confirmed' AND p.area != ?) AS unconfirmed,
               SUM(EXISTS (SELECT 1 FROM sync_items i JOIN sync_batches b ON b.id = i.batch_id
                           WHERE i.file_id = f.id AND i.status = 'copied' AND b.status IN ('copied', 'uploaded'))) AS copied,
               SUM(EXISTS (SELECT 1 FROM sync_items i JOIN sync_batches b ON b.id = i.batch_id
                           WHERE i.file_id = f.id AND i.status = 'copied' AND b.status = 'uploaded')) AS uploaded
        FROM volumes v
        LEFT JOIN files f ON f.volume_id = v.id AND f.missing = 0
        LEFT JOIN proposals p ON p.file_id = f.id AND p.area != ?
        GROUP BY v.id ORDER BY v.name
        """,
        (TRIAGE, DISCARD),
    ).fetchall()
    result = []
    for row in rows:
        report = dict(row)
        for key in ("unconfirmed", "copied", "uploaded"):
            report[key] = report[key] or 0
        read_errors = conn.execute(
            "SELECT COUNT(*) FROM files WHERE volume_id = ? AND missing = 0 AND full_hash IS NULL AND hash_error IS NOT NULL",
            (row["id"],),
        ).fetchone()[0]
        report["read_errors"] = read_errors
        report["can_retire"] = report["planned"] > 0 and report["uploaded"] == report["planned"]
        result.append(report)
    return result


def discard_rows(conn: sqlite3.Connection) -> list[dict]:
    """Everything that stays behind on the old drives, and why."""
    rows = []
    for row in conn.execute(
        "SELECT v.name AS drive, f.rel_path, f.size, p.reason, p.detail FROM proposals p"
        " JOIN files f ON f.id = p.file_id JOIN volumes v ON v.id = f.volume_id WHERE p.area = ?"
        " ORDER BY v.name, f.rel_path",
        (DISCARD,),
    ):
        rows.append({**dict(row), "why": row["detail"] or row["reason"]})
    for row in conn.execute(
        "SELECT v.name AS drive, f.rel_path, f.size, j.output_size FROM encode_jobs j"
        " JOIN files f ON f.id = j.file_id JOIN volumes v ON v.id = f.volume_id"
        " WHERE j.is_test = 0 AND j.status = 'approved' ORDER BY v.name, f.rel_path"
    ):
        rows.append({"drive": row["drive"], "rel_path": row["rel_path"], "size": row["size"], "reason": "av1_original",
                     "why": f"original of an approved AV1 version ({row['output_size']:,} bytes)"})
    for row in conn.execute(
        "SELECT v.name AS drive, f.rel_path, f.size, kv.name AS keeper_drive, k.rel_path AS keeper_path"
        " FROM files f JOIN volumes v ON v.id = f.volume_id"
        " JOIN duplicate_resolutions r ON r.full_hash = f.full_hash AND r.keeper_file_id != f.id"
        " JOIN files k ON k.id = r.keeper_file_id JOIN volumes kv ON kv.id = k.volume_id"
        " WHERE f.missing = 0 ORDER BY v.name, f.rel_path"
    ):
        rows.append({"drive": row["drive"], "rel_path": row["rel_path"], "size": row["size"], "reason": "duplicate",
                     "why": f"same content as [{row['keeper_drive']}] {row['keeper_path']}"})
    return rows


def write_discard_list(conn: sqlite3.Connection, path: Path) -> int:
    rows = discard_rows(conn)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:  # BOM: Excel opens accents right
        writer = csv.writer(handle)
        writer.writerow(["drive", "path", "size", "reason", "why"])
        for row in rows:
            writer.writerow([row["drive"], row["rel_path"], row["size"], row["reason"], row["why"]])
    return len(rows)
