"""Photo and video metadata through ExifTool.

ExifTool (https://exiftool.org) reads EXIF, XMP and QuickTime tags from almost
every camera and phone format. It is optional: without it the catalog still
works, but capture dates and camera models stay empty.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from . import config, volumes
from .paths import from_rel_path

ProgressCallback = Callable[["MetadataStats"], None]

EXIFTOOL_TAGS = [
    "-DateTimeOriginal",
    "-CreateDate",
    "-MediaCreateDate",
    "-Make",
    "-Model",
    "-ImageWidth",
    "-ImageHeight",
    "-Duration",
    "-GPSLatitude",
    "-GPSLongitude",
    "-CompressorID",
    "-AvgBitrate",
    "-VideoFrameRate",
]

EXIF_DATE = re.compile(r"^(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})")


@dataclass
class MetadataStats:
    done: int = 0
    total: int = 0
    errors: int = 0
    skipped_disconnected: int = 0
    exiftool_missing: bool = False
    started: float = field(default_factory=time.monotonic)


def find_exiftool() -> str | None:
    return shutil.which("exiftool") or shutil.which("exiftool.exe")


def parse_exif_date(value: object) -> str | None:
    """'2019:03:12 10:04:55+02:00' -> '2019-03-12T10:04:55'. Rejects zero dates."""
    if not isinstance(value, str):
        return None
    match = EXIF_DATE.match(value.strip())
    if not match:
        return None
    year, month, day, hour, minute, second = match.groups()
    if year == "0000" or month == "00" or day == "00":
        return None
    return f"{year}-{month}-{day}T{hour}:{minute}:{second}"


def extract_fields(tags: dict) -> dict:
    """Pick the catalog columns out of one ExifTool JSON record."""
    capture = None
    for key in ("DateTimeOriginal", "CreateDate", "MediaCreateDate"):
        capture = parse_exif_date(tags.get(key))
        if capture:
            break

    def as_int(key: str) -> int | None:
        value = tags.get(key)
        return int(value) if isinstance(value, (int, float)) else None

    duration = tags.get("Duration")
    make = tags.get("Make")
    model = tags.get("Model")
    return {
        "capture_date": capture,
        "camera_make": str(make).strip() if make else None,
        "camera_model": str(model).strip() if model else None,
        "width": as_int("ImageWidth"),
        "height": as_int("ImageHeight"),
        "duration_seconds": float(duration) if isinstance(duration, (int, float)) else None,
    }


def _normalize(path: str) -> str:
    return path.replace("\\", "/").casefold()


def run_exiftool(exiftool: str, paths: Iterable[Path]) -> dict[str, dict]:
    """Run ExifTool once for a batch. Returns records keyed by normalized path."""
    paths = list(paths)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".args", delete=False) as argfile:
        argfile.write("\n".join(str(p) for p in paths))
        argfile_path = argfile.name
    try:
        completed = subprocess.run(
            [exiftool, "-json", "-n", "-charset", "filename=utf8", *EXIFTOOL_TAGS, "-@", argfile_path],
            capture_output=True,
            check=False,
        )
    finally:
        os.unlink(argfile_path)
    output = completed.stdout.decode("utf-8", errors="replace").strip()
    if not output:
        return {}
    return {_normalize(record["SourceFile"]): record for record in json.loads(output)}


UPDATE_METADATA = """
UPDATE files SET metadata_status = :status, metadata_json = :json, capture_date = :capture_date,
    camera_make = :camera_make, camera_model = :camera_model, width = :width, height = :height,
    duration_seconds = :duration_seconds
WHERE id = :id
"""


def extract_pending(
    conn: sqlite3.Connection,
    progress: ProgressCallback | None = None,
    exiftool: str | None = None,
) -> MetadataStats:
    """Read metadata for every pending photo/video on connected volumes."""
    stats = MetadataStats()
    exiftool = exiftool or find_exiftool()
    if not exiftool:
        stats.exiftool_missing = True
        return stats

    roots = {row["id"]: volumes.locate(row) for row in volumes.list_all(conn)}
    rows = conn.execute(
        "SELECT id, volume_id, rel_path FROM files WHERE metadata_status = 'pending' AND missing = 0"
        " ORDER BY volume_id, rel_path"
    ).fetchall()
    stats.total = len(rows)

    connected = []
    for row in rows:
        root = roots.get(row["volume_id"])
        if root is None:
            stats.skipped_disconnected += 1
        else:
            connected.append((row["id"], from_rel_path(root, row["rel_path"])))

    for start in range(0, len(connected), config.METADATA_BATCH_SIZE):
        batch = connected[start : start + config.METADATA_BATCH_SIZE]
        records = run_exiftool(exiftool, (path for _, path in batch))
        for file_id, path in batch:
            record = records.get(_normalize(str(path)))
            if record is None:
                stats.errors += 1
                conn.execute("UPDATE files SET metadata_status = 'error' WHERE id = ?", (file_id,))
                continue
            record.pop("SourceFile", None)
            conn.execute(
                UPDATE_METADATA,
                {"id": file_id, "status": "done", "json": json.dumps(record), **extract_fields(record)},
            )
        stats.done += len(batch)
        conn.commit()
        if progress:
            progress(stats)
    return stats
