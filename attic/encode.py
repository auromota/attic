"""Phase 4, part 2: AV1 encoding queue.

Rules (docs/SPEC.md, Fase 4):
- Only videos marked "compress" are queued, and nothing starts by itself:
  `attic encode run` works through the queue, and Ctrl+C stops it safely.
- The source drive is only read. The AV1 file is written to the work folder.
- Resolution, frame rate and every audio track are kept (PCM audio becomes
  lossless ALAC, because MP4 cannot hold PCM). 10-bit and HDR (HLG/PQ)
  sources stay 10-bit with their color tags.
- After each encode: same duration as the original, decodes from start to
  end, metadata (date, GPS, camera) copied back with ExifTool, file date kept.
- The user compares a before/after frame and approves. Only an approved AV1
  file replaces the original in the Sync copy; the original stays on its old
  drive and is listed for discard.

Presets: on the PC the GPU encoder (av1_nvenc) is used. The software encoder
(libsvtav1) works anywhere and is what the tests use. The final preset is
chosen with `attic encode test`, which encodes a few real videos with several
presets side by side.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import metadata, settings, video, volumes
from .db import utc_now
from .paths import from_rel_path, os_path

PRESETS: dict[str, tuple[str, list[str]]] = {
    # GPU (RTX 40/50). Lower CQ = better quality, bigger file.
    "nvenc-cq28": ("av1_nvenc", ["-preset", "p6", "-tune", "hq", "-rc", "vbr", "-cq", "28", "-b:v", "0"]),
    "nvenc-cq32": ("av1_nvenc", ["-preset", "p6", "-tune", "hq", "-rc", "vbr", "-cq", "32", "-b:v", "0"]),
    "nvenc-cq36": ("av1_nvenc", ["-preset", "p6", "-tune", "hq", "-rc", "vbr", "-cq", "36", "-b:v", "0"]),
    # Software. Slower, slightly smaller files at the same quality.
    "svt-crf30": ("libsvtav1", ["-preset", "6", "-crf", "30"]),
    "svt-crf35": ("libsvtav1", ["-preset", "8", "-crf", "35"]),
}
DEFAULT_PRESET = "nvenc-cq32"
TEST_PRESETS = ["nvenc-cq28", "nvenc-cq32", "nvenc-cq36"]

# Audio codecs MP4 can carry as they are.
MP4_AUDIO = {"aac", "mp3", "ac3", "eac3", "opus", "flac", "alac"}


@dataclass
class RunStats:
    done: int = 0
    failed: int = 0
    skipped_disconnected: int = 0
    ffmpeg_missing: bool = False
    current: str = ""


def find_ffmpeg() -> str | None:
    return shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")


def available_encoders(ffmpeg: str) -> set[str]:
    out = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, check=False).stdout.decode()
    return {line.split()[1] for line in out.splitlines() if line.startswith(" V") and len(line.split()) > 1}


def current_preset(conn: sqlite3.Connection) -> str:
    return settings.get(conn, "encode_preset") or DEFAULT_PRESET


# --- command line -----------------------------------------------------------------

def build_command(ffmpeg: str, source: str, output: str, probe: dict, preset: str) -> list[str]:
    encoder, options = PRESETS[preset]
    streams = probe.get("streams", [])
    video_stream = next(s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic"))
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    ten_bit = any(mark in (video_stream.get("pix_fmt") or "") for mark in ("10", "12"))
    if encoder == "av1_nvenc":
        pix_fmt = "p010le" if ten_bit else "yuv420p"
    else:
        pix_fmt = "yuv420p10le" if ten_bit else "yuv420p"

    command = [ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y", "-i", source,
               "-map", "0:v:0", "-map", "0:a?", "-map_metadata", "0",
               "-c:v", encoder, *options, "-pix_fmt", pix_fmt]
    for option, key in (("-color_primaries", "color_primaries"), ("-color_trc", "color_transfer"),
                        ("-colorspace", "color_space"), ("-color_range", "color_range")):
        value = video_stream.get(key)
        if value and value != "unknown":
            command += [option, value]
    for index, stream in enumerate(audio_streams):
        codec = "copy" if stream.get("codec_name") in MP4_AUDIO else "alac"
        command += [f"-c:a:{index}", codec]
    command += ["-movflags", "+faststart+use_metadata_tags", "-f", "mp4", output]
    return command


def _duration(ffmpeg: str, path: str) -> float | None:
    ffprobe = video.find_ffprobe()
    if not ffprobe:
        return None
    try:
        info = video.run_ffprobe(ffprobe, path)
    except Exception:
        return None
    value = info.get("format", {}).get("duration")
    return float(value) if value else None


def decodes_cleanly(ffmpeg: str, path: str) -> str | None:
    """Read the whole file; returns an error message or None."""
    completed = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-i", path, "-f", "null", "-"],
                               capture_output=True, check=False)
    errors = completed.stderr.decode("utf-8", errors="replace").strip()
    if completed.returncode != 0 or errors:
        return errors.splitlines()[-1] if errors else "decode failed"
    return None


def restore_metadata(exiftool: str | None, source: str, output: str) -> bool:
    """Copy dates, GPS and camera tags from the original into the AV1 file."""
    if not exiftool:
        return False
    completed = subprocess.run(
        [exiftool, "-m", "-q", "-overwrite_original", "-charset", "filename=utf8",
         "-tagsFromFile", source, "-all:all", "-FileModifyDate", output],
        capture_output=True, check=False,
    )
    return completed.returncode == 0


def grab_frame(ffmpeg: str, path: str, target: Path, offset: float) -> bool:
    target.parent.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-y", "-ss", f"{offset:.2f}", "-i", path, "-frames:v", "1",
         "-vf", "scale=960:960:force_original_aspect_ratio=decrease", "-q:v", "3", str(target)],
        capture_output=True, check=False,
    )
    return completed.returncode == 0 and target.exists()


# --- queue ----------------------------------------------------------------------

def queue_marked(conn: sqlite3.Connection, preset: str | None = None, retry_failed: bool = False) -> int:
    """Queue every video whose effective mark is 'compress' and that has no job yet."""
    preset = preset or current_preset(conn)
    if preset not in PRESETS:
        raise ValueError(f"Unknown preset '{preset}'. Known: {', '.join(PRESETS)}.")
    queued = 0
    now = utc_now()
    for item in video.candidates(conn):
        if item["mark"] != "compress":
            continue
        if item["job_id"] is not None:
            if retry_failed and item["job_status"] == "failed":
                conn.execute("UPDATE encode_jobs SET status = 'queued', preset = ?, error = NULL WHERE id = ?",
                             (preset, item["job_id"]))
                queued += 1
            continue
        conn.execute(
            "INSERT INTO encode_jobs(file_id, preset, is_test, status, created_at) VALUES (?, ?, 0, 'queued', ?)",
            (item["id"], preset, now),
        )
        queued += 1
    conn.commit()
    return queued


def queue_test(conn: sqlite3.Connection, file_ids: list[int], presets: list[str] | None = None) -> int:
    """Encode the same videos with several presets, to compare and choose one."""
    presets = presets or TEST_PRESETS
    unknown = [p for p in presets if p not in PRESETS]
    if unknown:
        raise ValueError(f"Unknown preset(s): {', '.join(unknown)}.")
    now = utc_now()
    count = 0
    for file_id in file_ids:
        row = conn.execute("SELECT media_kind, probe_status FROM files WHERE id = ?", (file_id,)).fetchone()
        if row is None or row["media_kind"] != "video" or row["probe_status"] != "done":
            raise ValueError(f"File {file_id} is not a probed video (run 'attic video probe').")
        for preset in presets:
            conn.execute(
                "INSERT INTO encode_jobs(file_id, preset, is_test, status, created_at) VALUES (?, ?, 1, 'queued', ?)",
                (file_id, preset, now),
            )
            count += 1
    conn.commit()
    return count


def _output_path(work: Path, job: sqlite3.Row) -> Path:
    if job["is_test"]:
        return work / "tests" / f"{job['file_id']}-{job['preset']}.mp4"
    return work / "encoded" / f"{job['file_id']}.mp4"


def compare_frames(work: Path, job_id: int) -> tuple[Path, Path]:
    return work / "compare" / f"{job_id}-original.jpg", work / "compare" / f"{job_id}-av1.jpg"


def run_queue(conn: sqlite3.Connection, work: Path, limit: int | None = None, progress=None) -> RunStats:
    """Encode queued jobs one by one. Safe to interrupt: the current job goes back to the queue."""
    stats = RunStats()
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        stats.ffmpeg_missing = True
        return stats
    exiftool = metadata.find_exiftool()
    conn.execute("UPDATE encode_jobs SET status = 'queued', started_at = NULL WHERE status = 'running'")
    conn.commit()
    roots = {row["id"]: volumes.locate(row) for row in volumes.list_all(conn)}
    jobs = conn.execute(
        "SELECT j.*, f.volume_id, f.rel_path, f.mtime, f.probe_json, f.duration_seconds, f.name"
        " FROM encode_jobs j JOIN files f ON f.id = j.file_id WHERE j.status = 'queued' ORDER BY j.is_test DESC, j.id"
    ).fetchall()

    for job in jobs:
        if limit is not None and stats.done + stats.failed >= limit:
            break
        root = roots.get(job["volume_id"])
        if root is None:
            stats.skipped_disconnected += 1
            continue
        source_path = from_rel_path(root, job["rel_path"])
        source = os_path(source_path) if len(str(source_path)) >= 260 else str(source_path)
        output = _output_path(work, job)
        partial = output.with_name(output.stem + ".partial.mp4")
        output.parent.mkdir(parents=True, exist_ok=True)
        stats.current = job["name"]
        if progress:
            progress(stats)
        conn.execute("UPDATE encode_jobs SET status = 'running', started_at = ?, error = NULL WHERE id = ?",
                     (utc_now(), job["id"]))
        conn.commit()

        process = None
        try:
            command = build_command(ffmpeg, source, str(partial), json.loads(job["probe_json"]), job["preset"])
            process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            _, stderr = process.communicate()
            if process.returncode != 0:
                lines = stderr.decode("utf-8", errors="replace").strip().splitlines()
                raise RuntimeError(lines[-1] if lines else "ffmpeg failed")
            source_duration = job["duration_seconds"]
            output_duration = _duration(ffmpeg, str(partial))
            if source_duration and (output_duration is None or
                                    abs(output_duration - source_duration) > max(0.5, source_duration * 0.01)):
                raise RuntimeError(f"duration changed: {source_duration:.2f}s -> {output_duration}s")
            if error := decodes_cleanly(ffmpeg, str(partial)):
                raise RuntimeError(f"AV1 file does not decode cleanly: {error}")
            restored = restore_metadata(exiftool, source, str(partial))
            os.replace(partial, output)
            os.utime(output, (job["mtime"], job["mtime"]))  # keep the original file date
            offset = min((source_duration or 2) * 0.3, 30.0)
            before, after = compare_frames(work, job["id"])
            grab_frame(ffmpeg, source, before, offset)
            grab_frame(ffmpeg, str(output), after, offset)
            conn.execute(
                "UPDATE encode_jobs SET status = 'done', output_path = ?, output_size = ?, source_duration = ?,"
                " output_duration = ?, metadata_restored = ?, finished_at = ? WHERE id = ?",
                (str(output), output.stat().st_size, source_duration, output_duration, int(restored), utc_now(), job["id"]),
            )
            stats.done += 1
        except KeyboardInterrupt:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()
            partial.unlink(missing_ok=True)  # our own unfinished output, never a user file
            conn.execute("UPDATE encode_jobs SET status = 'queued', started_at = NULL WHERE id = ?", (job["id"],))
            conn.commit()
            raise
        except Exception as error:
            partial.unlink(missing_ok=True)
            message = str(error) or type(error).__name__
            conn.execute("UPDATE encode_jobs SET status = 'failed', error = ?, finished_at = ? WHERE id = ?",
                         (message[:500], utc_now(), job["id"]))
            stats.failed += 1
        conn.commit()
        if progress:
            progress(stats)
    return stats


# --- review -----------------------------------------------------------------------

def list_jobs(conn: sqlite3.Connection, status: str | None = None, is_test: bool | None = None,
              limit: int = 50, offset: int = 0) -> list[dict]:
    conditions, params = [], []
    if status:
        conditions.append("j.status = ?")
        params.append(status)
    if is_test is not None:
        conditions.append("j.is_test = ?")
        params.append(int(is_test))
    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    rows = conn.execute(
        f"""SELECT j.*, f.name, f.size, f.rel_path, f.width, f.height, f.video_codec, f.hdr, f.bit_depth,
                   v.name AS volume_name, p.target_dir
            FROM encode_jobs j JOIN files f ON f.id = j.file_id JOIN volumes v ON v.id = f.volume_id
            LEFT JOIN proposals p ON p.file_id = f.id
            {where} ORDER BY j.file_id, j.preset LIMIT ? OFFSET ?""",
        (*params, limit, offset),
    ).fetchall()
    result = []
    for row in rows:
        job = dict(row)
        job["saved"] = (row["size"] - row["output_size"]) if row["output_size"] else None
        job["ratio"] = (row["output_size"] / row["size"]) if row["output_size"] and row["size"] else None
        result.append(job)
    return result


def summary(conn: sqlite3.Connection) -> dict:
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n, COALESCE(SUM(f.size - j.output_size), 0) AS saved"
        " FROM encode_jobs j JOIN files f ON f.id = j.file_id WHERE j.is_test = 0 GROUP BY status"
    ).fetchall()
    counts = {row["status"]: row["n"] for row in rows}
    saved = sum(row["saved"] for row in rows if row["status"] == "approved")
    return {**{s: counts.get(s, 0) for s in ("queued", "running", "done", "failed", "approved", "rejected")},
            "approved_saved": saved}


def decide(conn: sqlite3.Connection, job_id: int, approve: bool) -> None:
    job = conn.execute("SELECT * FROM encode_jobs WHERE id = ?", (job_id,)).fetchone()
    if job is None:
        raise ValueError("Unknown encode job.")
    if job["is_test"]:
        raise ValueError("Test encodes are only for comparing presets.")
    if job["status"] not in ("done", "approved", "rejected"):
        raise ValueError("Only finished encodes can be approved or rejected.")
    if approve and job["output_path"] and not Path(job["output_path"]).is_file():
        raise ValueError("The AV1 file is missing from the work folder.")
    conn.execute("UPDATE encode_jobs SET status = ?, decided_at = ? WHERE id = ?",
                 ("approved" if approve else "rejected", utc_now(), job_id))
    conn.commit()


def approved_output(conn: sqlite3.Connection, file_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM encode_jobs WHERE file_id = ? AND is_test = 0 AND status = 'approved'", (file_id,)
    ).fetchone()
