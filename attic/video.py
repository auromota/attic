"""Phase 4, part 1: what each video is, and which ones are worth compressing.

`probe_pending` reads codec, bitrate, frame rate, bit depth and HDR with ffprobe
(read-only). Candidates are videos in the plan that are still in a camera codec
(H.264, HEVC...), ordered by the space an AV1 version would save.

Nothing is compressed automatically. Folders (or single files) of the planned
structure are marked "keep original", "compress" or "decide later"; a file
takes the mark of its nearest marked folder, and only "compress" files are
queued. Unmarked means "decide later".
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import time
from dataclasses import dataclass, field
from typing import Callable

from . import volumes
from .db import utc_now
from .paths import from_rel_path, os_path

ProgressCallback = Callable[["ProbeStats"], None]

MARKS = ("keep", "compress", "later")

# Codecs that AV1 can shrink a lot. AV1 itself, and very old or odd codecs, are left alone.
COMPRESSIBLE_CODECS = {"h264", "hevc", "mpeg2video", "mpeg4", "mjpeg", "prores", "vc1", "dvvideo", "wmv3"}

# Rough AV1 bitrate (bits/s) at visually transparent quality for 30 fps, by height.
# Used only to estimate savings; the real number comes from the preset test.
AV1_ESTIMATE = [(2160, 14_000_000), (1440, 9_000_000), (1080, 6_000_000), (720, 3_500_000), (0, 1_800_000)]


@dataclass
class ProbeStats:
    done: int = 0
    total: int = 0
    errors: int = 0
    skipped_disconnected: int = 0
    ffprobe_missing: bool = False
    started: float = field(default_factory=time.monotonic)


def find_ffprobe() -> str | None:
    return shutil.which("ffprobe") or shutil.which("ffprobe.exe")


def run_ffprobe(ffprobe: str, path: str) -> dict:
    completed = subprocess.run(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
        capture_output=True, timeout=120, check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.decode("utf-8", errors="replace").strip() or "ffprobe failed")
    return json.loads(completed.stdout.decode("utf-8", errors="replace"))


def _rate(text: str | None) -> float | None:
    if not text or text in ("0/0",):
        return None
    if "/" in text:
        num, den = text.split("/", 1)
        return float(num) / float(den) if float(den) else None
    return float(text)


def summarize(probe: dict) -> dict:
    """Catalog columns from one ffprobe JSON result."""
    streams = probe.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    fmt = probe.get("format", {})
    if video is None:
        raise ValueError("no video stream")
    pix_fmt = video.get("pix_fmt") or ""
    depth = 10 if "10" in pix_fmt else 12 if "12" in pix_fmt else 8
    transfer = video.get("color_transfer")
    hdr = "pq" if transfer == "smpte2084" else "hlg" if transfer == "arib-std-b67" else None
    bitrate = fmt.get("bit_rate") or video.get("bit_rate")
    duration = fmt.get("duration") or video.get("duration")
    return {
        "video_codec": video.get("codec_name"),
        "video_bitrate": int(bitrate) if bitrate else None,
        "frame_rate": round(_rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate")) or 0, 3) or None,
        "bit_depth": depth,
        "hdr": hdr,
        "width": video.get("width"),
        "height": video.get("height"),
        "duration_seconds": float(duration) if duration else None,
    }


def probe_pending(
    conn: sqlite3.Connection, progress: ProgressCallback | None = None, ffprobe: str | None = None
) -> ProbeStats:
    stats = ProbeStats()
    ffprobe = ffprobe or find_ffprobe()
    if not ffprobe:
        stats.ffprobe_missing = True
        return stats
    roots = {row["id"]: volumes.locate(row) for row in volumes.list_all(conn)}
    rows = conn.execute(
        "SELECT id, volume_id, rel_path FROM files WHERE probe_status = 'pending' AND missing = 0 ORDER BY volume_id, rel_path"
    ).fetchall()
    stats.total = len(rows)
    for row in rows:
        root = roots.get(row["volume_id"])
        if root is None:
            stats.skipped_disconnected += 1
            continue
        path = from_rel_path(root, row["rel_path"])
        try:
            probe = run_ffprobe(ffprobe, os_path(path) if len(str(path)) >= 260 else str(path))
            info = summarize(probe)
            conn.execute(
                """UPDATE files SET probe_status = 'done', probe_json = :json, video_codec = :video_codec,
                   video_bitrate = :video_bitrate, frame_rate = :frame_rate, bit_depth = :bit_depth, hdr = :hdr,
                   width = COALESCE(width, :width), height = COALESCE(height, :height),
                   duration_seconds = COALESCE(duration_seconds, :duration_seconds)
                   WHERE id = :id""",
                {**info, "json": json.dumps(probe), "id": row["id"]},
            )
        except Exception as error:  # broken files are common on old cards
            stats.errors += 1
            conn.execute(
                "UPDATE files SET probe_status = 'error', probe_json = ? WHERE id = ?",
                (json.dumps({"error": f"{type(error).__name__}: {error}"[:500]}), row["id"]),
            )
        stats.done += 1
        if stats.done % 50 == 0:
            conn.commit()
        if progress:
            progress(stats)
    conn.commit()
    return stats


def estimated_av1_bytes(row: sqlite3.Row | dict) -> int | None:
    """Expected size of an AV1 version, or None when it cannot be estimated."""
    if not row["duration_seconds"] or not row["height"]:
        return None
    height = min(row["height"], row["width"] or row["height"])  # portrait phone videos
    rate = next(bits for min_height, bits in AV1_ESTIMATE if height >= min_height)
    fps = row["frame_rate"] or 30
    rate *= max(1.0, min(fps / 30, 2.0)) ** 0.5  # 60 fps costs ~40% more, not double
    if row["bit_depth"] and row["bit_depth"] > 8:
        rate *= 1.1
    return int(rate / 8 * row["duration_seconds"])


# --- marks on the planned structure ---------------------------------------------

def _norm(path: str) -> str:
    return path.replace("\\", "/").strip("/")


def set_mark(conn: sqlite3.Connection, path: str, mark: str | None) -> None:
    """Mark a planned folder or file; mark=None removes the mark (inherit again)."""
    path = _norm(path)
    if mark is None:
        conn.execute("DELETE FROM compression_marks WHERE path = ?", (path,))
    elif mark not in MARKS:
        raise ValueError(f"Mark must be one of {', '.join(MARKS)}.")
    else:
        conn.execute(
            "INSERT INTO compression_marks(path, mark, created_at) VALUES (?, ?, ?)"
            " ON CONFLICT(path) DO UPDATE SET mark = excluded.mark, created_at = excluded.created_at",
            (path, mark, utc_now()),
        )
    conn.commit()


def load_marks(conn: sqlite3.Connection) -> dict[str, str]:
    return {row["path"]: row["mark"] for row in conn.execute("SELECT path, mark FROM compression_marks")}


def effective_mark(marks: dict[str, str], planned_path: str) -> tuple[str, str | None]:
    """(mark, path it came from) for a planned file path; the nearest marked folder wins."""
    path = _norm(planned_path)
    while True:
        if path in marks:
            return marks[path], path
        if not path:
            return "later", None
        path = path.rpartition("/")[0]


CANDIDATES = """
SELECT f.*, v.name AS volume_name, p.target_dir, p.target_name, p.area, p.status AS plan_status,
       j.id AS job_id, j.status AS job_status, j.output_size
FROM files f
JOIN proposals p ON p.file_id = f.id
JOIN volumes v ON v.id = f.volume_id
LEFT JOIN encode_jobs j ON j.file_id = f.id AND j.is_test = 0
WHERE f.media_kind = 'video' AND f.probe_status = 'done' AND p.area != '_Para Apagar'
"""


def candidates(conn: sqlite3.Connection, include_all: bool = False) -> list[dict]:
    """Videos in the plan with their mark and estimated savings, biggest savings first."""
    marks = load_marks(conn)
    result = []
    for row in conn.execute(CANDIDATES).fetchall():
        compressible = (row["video_codec"] or "") in COMPRESSIBLE_CODECS
        if not compressible and not include_all:
            continue
        estimate = estimated_av1_bytes(row) if compressible else None
        savings = max(0, row["size"] - estimate) if estimate is not None else 0
        planned = f"{row['target_dir']}/{row['target_name']}"
        mark, mark_from = effective_mark(marks, planned)
        result.append({
            **dict(row), "planned_path": planned, "mark": mark, "mark_from": mark_from,
            "estimate": estimate, "savings": savings, "compressible": compressible,
        })
    result.sort(key=lambda item: -item["savings"])
    return result


def folder_summary(conn: sqlite3.Connection) -> list[dict]:
    """Candidates grouped by planned folder, for marking whole folders at once."""
    groups: dict[str, dict] = {}
    for item in candidates(conn):
        group = groups.setdefault(item["target_dir"], {
            "folder": item["target_dir"], "videos": 0, "bytes": 0, "savings": 0,
            "marks": {mark: 0 for mark in MARKS},
        })
        group["videos"] += 1
        group["bytes"] += item["size"]
        group["savings"] += item["savings"]
        group["marks"][item["mark"]] += 1
    return sorted(groups.values(), key=lambda g: -g["savings"])
