"""Content hashing, done as a funnel so most files are never read in full.

1. Files with a unique size cannot have a duplicate: never hashed.
2. Same-size files get a partial hash (size + first and last 64 KB).
3. Only files that still collide get a full hash.

xxHash (XXH3) is used because it is limited by disk speed, not CPU. A
cryptographic hash (SHA-256) is reserved for verifying copies later on.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import xxhash

from . import config, volumes
from .paths import from_rel_path, os_path

ProgressCallback = Callable[["HashStats"], None]


@dataclass
class HashStats:
    stage: str = ""
    done: int = 0
    total: int = 0
    bytes_read: int = 0
    errors: int = 0
    skipped_disconnected: int = 0
    started: float = field(default_factory=time.monotonic)


def partial_hash(path: Path, size: int) -> tuple[str, str | None]:
    """Return (partial_hash, full_hash_or_None).

    Small files are read whole, so their partial hash is also their full hash.
    """
    chunk = config.PARTIAL_HASH_CHUNK
    with open(os_path(path), "rb") as handle:
        if size <= 2 * chunk:
            digest = xxhash.xxh3_128(handle.read()).hexdigest()
            return digest, digest
        hasher = xxhash.xxh3_64()
        hasher.update(size.to_bytes(8, "little"))
        hasher.update(handle.read(chunk))
        handle.seek(size - chunk)
        hasher.update(handle.read(chunk))
        return hasher.hexdigest(), None


def full_hash(path: Path) -> str:
    hasher = xxhash.xxh3_128()
    buffer = bytearray(config.FULL_HASH_BUFFER)
    view = memoryview(buffer)
    with open(os_path(path), "rb", buffering=0) as handle:
        while True:
            read = handle.readinto(buffer)
            if not read:
                break
            hasher.update(view[:read])
    return hasher.hexdigest()


PARTIAL_CANDIDATES = """
SELECT f.id, f.volume_id, f.rel_path, f.size
FROM files f
JOIN (SELECT size FROM files WHERE missing = 0 AND size > 0 GROUP BY size HAVING COUNT(*) > 1) s
  ON s.size = f.size
WHERE f.missing = 0 AND f.partial_hash IS NULL AND f.hash_error IS NULL
ORDER BY f.volume_id, f.rel_path
"""

FULL_CANDIDATES = """
SELECT f.id, f.volume_id, f.rel_path, f.size
FROM files f
JOIN (SELECT size, partial_hash FROM files
      WHERE missing = 0 AND partial_hash IS NOT NULL
      GROUP BY size, partial_hash HAVING COUNT(*) > 1) p
  ON p.size = f.size AND p.partial_hash = f.partial_hash
WHERE f.missing = 0 AND f.full_hash IS NULL AND f.hash_error IS NULL
ORDER BY f.volume_id, f.rel_path
"""


def _volume_roots(conn: sqlite3.Connection) -> dict[int, Path | None]:
    return {row["id"]: volumes.locate(row) for row in volumes.list_all(conn)}


def _run_stage(
    conn: sqlite3.Connection,
    stage: str,
    query: str,
    stats: HashStats,
    progress: ProgressCallback | None,
    progress_every: float,
) -> None:
    roots = _volume_roots(conn)
    rows = conn.execute(query).fetchall()
    stats.stage, stats.done, stats.total = stage, 0, len(rows)
    last_report = 0.0
    pending_commit = 0

    for row in rows:
        root = roots.get(row["volume_id"])
        if root is None:
            stats.skipped_disconnected += 1
            continue
        path = from_rel_path(root, row["rel_path"])
        try:
            if stage == "partial":
                partial, full = partial_hash(path, row["size"])
                conn.execute(
                    "UPDATE files SET partial_hash = ?, full_hash = COALESCE(?, full_hash) WHERE id = ?",
                    (partial, full, row["id"]),
                )
                stats.bytes_read += min(row["size"], 2 * config.PARTIAL_HASH_CHUNK)
            else:
                conn.execute("UPDATE files SET full_hash = ? WHERE id = ?", (full_hash(path), row["id"]))
                stats.bytes_read += row["size"]
        except OSError as error:
            stats.errors += 1
            conn.execute(
                "UPDATE files SET hash_error = ? WHERE id = ?",
                (f"{type(error).__name__}: {error}", row["id"]),
            )
        stats.done += 1
        pending_commit += 1
        if pending_commit >= 200:
            conn.commit()
            pending_commit = 0
        now = time.monotonic()
        if progress and now - last_report >= progress_every:
            last_report = now
            progress(stats)

    conn.commit()
    if progress:
        progress(stats)


def hash_candidates(
    conn: sqlite3.Connection,
    progress: ProgressCallback | None = None,
    progress_every: float = 2.0,
) -> HashStats:
    """Hash every file that could have a duplicate, on all connected volumes."""
    stats = HashStats()
    _run_stage(conn, "partial", PARTIAL_CANDIDATES, stats, progress, progress_every)
    _run_stage(conn, "full", FULL_CANDIDATES, stats, progress, progress_every)
    return stats
