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

from . import config, timezones, volumes
from .paths import from_rel_path

ProgressCallback = Callable[["MetadataStats"], None]

EXIFTOOL_TAGS = [
    "-DateTimeOriginal",
    "-CreationDate",      # QuickTime Keys (iPhone): local time with offset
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


# Video makers whose QuickTime CreateDate is UTC. Phones follow the standard;
# many dedicated cameras (Canon, Sony, GoPro...) write local time instead.
# An empty Make is typical of Android phone videos, so it counts as UTC too.
UTC_VIDEO_MAKES = (
    "apple", "samsung", "google", "xiaomi", "motorola", "huawei", "oneplus", "oppo", "vivo", "realme",
    "lg", "nokia", "asus", "honor", "zte", "lenovo",
)


def _as_float(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def capture_time(tags: dict, media_kind: str, lat: float | None, lon: float | None) -> tuple[str | None, str | None]:
    """(local capture time, source) for one ExifTool record."""
    if media_kind != "video":
        for key in ("DateTimeOriginal", "CreateDate", "MediaCreateDate"):
            if capture := parse_exif_date(tags.get(key)):
                return capture, "exif"
        return None, None

    # Videos: an explicit local time beats a UTC one.
    if capture := parse_exif_date(tags.get("CreationDate")):
        return capture, "quicktime_local"
    if capture := parse_exif_date(tags.get("DateTimeOriginal")):
        return capture, "exif"
    for key in ("CreateDate", "MediaCreateDate"):
        if capture := parse_exif_date(tags.get(key)):
            make = str(tags.get("Make") or "").strip().lower()
            if not make or make.startswith(UTC_VIDEO_MAKES):
                return timezones.utc_to_local(capture, lat, lon), "quicktime_utc"
            return capture, "camera_local"
    return None, None


def extract_fields(tags: dict, media_kind: str = "image") -> dict:
    """Pick the catalog columns out of one ExifTool JSON record."""
    lat, lon = _as_float(tags.get("GPSLatitude")), _as_float(tags.get("GPSLongitude"))
    if lat == 0 and lon == 0:
        lat = lon = None  # "no fix" written as 0,0
    capture, source = capture_time(tags, media_kind, lat, lon)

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
        "gps_lat": lat,
        "gps_lon": lon,
        "capture_source": source,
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
    duration_seconds = :duration_seconds, gps_lat = :gps_lat, gps_lon = :gps_lon, capture_source = :capture_source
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
        "SELECT id, volume_id, rel_path, media_kind FROM files WHERE metadata_status = 'pending' AND missing = 0"
        " ORDER BY volume_id, rel_path"
    ).fetchall()
    stats.total = len(rows)

    connected = []
    for row in rows:
        root = roots.get(row["volume_id"])
        if root is None:
            stats.skipped_disconnected += 1
        else:
            connected.append((row["id"], from_rel_path(root, row["rel_path"]), row["media_kind"]))

    for start in range(0, len(connected), config.METADATA_BATCH_SIZE):
        batch = connected[start : start + config.METADATA_BATCH_SIZE]
        records = run_exiftool(exiftool, (path for _, path, _ in batch))
        for file_id, path, kind in batch:
            record = records.get(_normalize(str(path)))
            if record is None:
                stats.errors += 1
                conn.execute("UPDATE files SET metadata_status = 'error' WHERE id = ?", (file_id,))
                continue
            record.pop("SourceFile", None)
            conn.execute(
                UPDATE_METADATA,
                {"id": file_id, "status": "done", "json": json.dumps(record), **extract_fields(record, kind)},
            )
        stats.done += len(batch)
        conn.commit()
        if progress:
            progress(stats)
    return stats


def recompute_captures(conn: sqlite3.Connection, only_missing: bool = True) -> int:
    """Re-derive capture time, GPS and source from the stored ExifTool records.

    Cheap (no drive access). Run after upgrading the catalog, or with
    only_missing=False after installing timezonefinder or changing the home zone.
    """
    where = " AND capture_source IS NULL" if only_missing else ""
    rows = conn.execute(
        "SELECT id, media_kind, metadata_json FROM files WHERE metadata_status = 'done' AND metadata_json IS NOT NULL" + where
    ).fetchall()
    for row in rows:
        fields = extract_fields(json.loads(row["metadata_json"]), row["media_kind"])
        conn.execute(
            "UPDATE files SET capture_date = :capture_date, capture_source = :capture_source,"
            " gps_lat = :gps_lat, gps_lon = :gps_lon WHERE id = :id",
            {**fields, "id": row["id"]},
        )
    conn.commit()
    return len(rows)
