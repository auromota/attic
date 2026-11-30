"""Thumbnails and perceptual hashes, in one read per file.

Images are decoded once: the same pixels give a thumbnail (for review screens
that work with the drive disconnected) and a 64-bit perceptual hash (pHash,
for finding resized or recompressed copies). Videos get a thumbnail from one
frame, taken with ffmpeg.

Thumbnails live in a folder next to the catalog, never on the source drives.

HEIC/HEIF photos (iPhone) need the optional `pillow-heif` package
(`pip install -e ".[heic]"`). Without it they stay pending, so installing it
later and running `attic visual` again picks them up.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image, ImageOps

from . import config, volumes
from .paths import from_rel_path, os_path

ProgressCallback = Callable[["VisualStats"], None]

# Personal photos can be huge panoramas; these are the user's own files, not
# untrusted uploads, so allow up to ~500 megapixels before Pillow refuses.
Image.MAX_IMAGE_PIXELS = 500_000_000

HEIF_EXTENSIONS = {".heic", ".heif"}
FLAT_STDDEV = 2.0  # a 32x32 grayscale image this uniform has no usable perceptual hash

try:  # optional HEIC support
    from pillow_heif import register_heif_opener

    register_heif_opener()
    HEIF_SUPPORTED = True
except ImportError:  # pragma: no cover - depends on the machine
    HEIF_SUPPORTED = False


@dataclass
class VisualStats:
    done: int = 0
    total: int = 0
    errors: int = 0
    flat: int = 0
    skipped_disconnected: int = 0
    skipped_unsupported: int = 0
    ffmpeg_missing: bool = False
    started: float = field(default_factory=time.monotonic)


# --- perceptual hash -------------------------------------------------------

def _dct_matrix(n: int = 32) -> np.ndarray:
    k = np.arange(n)[:, None]
    i = np.arange(n)[None, :]
    return np.cos(np.pi * (2 * i + 1) * k / (2 * n))


_DCT_LOW = _dct_matrix(32)[:8]  # only the 8 lowest frequencies are needed


def phash_bits(image: Image.Image) -> int | None:
    """64-bit pHash as an unsigned int, or None for flat images (solid color, black frames).

    Same method as the `imagehash` library: 32x32 grayscale, 2-D DCT, keep the
    8x8 lowest frequencies, one bit per coefficient above their median.
    """
    small = image.convert("L").resize((32, 32), Image.Resampling.LANCZOS)
    pixels = np.asarray(small, dtype=np.float64)
    if pixels.std() < FLAT_STDDEV:
        return None
    low = _DCT_LOW @ pixels @ _DCT_LOW.T
    bits = (low > np.median(low)).flatten()
    value = 0
    for bit in bits:
        value = (value << 1) | int(bit)
    return value


def to_signed(value: int) -> int:
    """SQLite integers are signed 64-bit."""
    return value - (1 << 64) if value >= (1 << 63) else value


def to_unsigned(value: int) -> int:
    return value + (1 << 64) if value < 0 else value


def distance(a: int, b: int) -> int:
    return (to_unsigned(a) ^ to_unsigned(b)).bit_count()


# --- thumbnails ------------------------------------------------------------

def thumb_path(thumbs_root: Path, file_id: int) -> Path:
    return thumbs_root / f"{file_id // 1000:05d}" / f"{file_id}.jpg"


def _save_thumbnail(image: Image.Image, target: Path) -> None:
    thumb = image.copy()
    thumb.thumbnail((config.THUMB_SIZE, config.THUMB_SIZE), Image.Resampling.LANCZOS)
    if thumb.mode in ("RGBA", "LA", "P"):
        thumb = thumb.convert("RGBA")
        background = Image.new("RGB", thumb.size, (255, 255, 255))
        background.paste(thumb, mask=thumb.getchannel("A"))
        thumb = background
    elif thumb.mode != "RGB":
        thumb = thumb.convert("RGB")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    thumb.save(temporary, "JPEG", quality=config.THUMB_QUALITY)
    os.replace(temporary, target)


def process_image(path: Path, target: Path) -> int | None:
    """Write the thumbnail and return the unsigned pHash (None when flat)."""
    return read_image(path, target)[0]


def read_image(path: Path, target: Path) -> tuple[int | None, tuple[int, int]]:
    """Write the thumbnail; return (unsigned pHash or None when flat, full (width, height))."""
    with open(os_path(path), "rb") as handle:
        with Image.open(handle) as image:
            # JPEG can decode at 1/2, 1/4 or 1/8 scale: much faster for big photos.
            full_size = image.size
            if image.getexif().get(0x0112) in (5, 6, 7, 8):  # shown rotated by 90 degrees
                full_size = (full_size[1], full_size[0])
            image.draft("RGB" if image.mode == "RGB" else None, (config.THUMB_SIZE * 2, config.THUMB_SIZE * 2))
            image = ImageOps.exif_transpose(image)  # rotated-by-tag and rotated-pixels copies must match
            _save_thumbnail(image, target)
            return phash_bits(image), full_size


def find_ffmpeg() -> str | None:
    return shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")


def process_video(ffmpeg: str, path: Path, target: Path, duration: float | None) -> None:
    """Grab one frame (10% in, at most 10 s) as the thumbnail."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp.jpg")
    source = os_path(path) if len(str(path)) >= 260 else str(path)
    offsets = [min(duration * 0.1, 10.0) if duration else 1.0, 0.0]
    size = config.THUMB_SIZE
    error = ""
    for offset in offsets:
        completed = subprocess.run(
            [
                ffmpeg, "-nostdin", "-v", "error", "-ss", f"{offset:.2f}", "-i", source,
                "-frames:v", "1", "-vf", f"scale={size}:{size}:force_original_aspect_ratio=decrease",
                "-q:v", "4", "-y", str(temporary),
            ],
            capture_output=True,
            timeout=120,
            check=False,
        )
        if completed.returncode == 0 and temporary.exists() and temporary.stat().st_size > 0:
            os.replace(temporary, target)
            return
        error = completed.stderr.decode("utf-8", errors="replace").strip()
    temporary.unlink(missing_ok=True)
    raise RuntimeError(error.splitlines()[-1] if error else "ffmpeg produced no frame")


# --- batch -----------------------------------------------------------------

PENDING = """
SELECT id, volume_id, rel_path, extension, media_kind, duration_seconds
FROM files
WHERE visual_status = 'pending' AND missing = 0
ORDER BY volume_id, rel_path
"""


def process_pending(
    conn: sqlite3.Connection,
    thumbs_root: Path,
    progress: ProgressCallback | None = None,
    progress_every: float = 2.0,
    ffmpeg: str | None = None,
) -> VisualStats:
    """Thumbnail (and pHash) every pending image and video on connected volumes."""
    stats = VisualStats()
    ffmpeg = ffmpeg or find_ffmpeg()
    roots = {row["id"]: volumes.locate(row) for row in volumes.list_all(conn)}
    rows = conn.execute(PENDING).fetchall()
    stats.total = len(rows)
    last_report = 0.0
    pending_commit = 0

    for row in rows:
        root = roots.get(row["volume_id"])
        if root is None:
            stats.skipped_disconnected += 1
            continue
        if row["media_kind"] == "image" and row["extension"] in HEIF_EXTENSIONS and not HEIF_SUPPORTED:
            stats.skipped_unsupported += 1
            continue
        if row["media_kind"] == "video" and not ffmpeg:
            stats.ffmpeg_missing = True
            stats.skipped_unsupported += 1
            continue

        path = from_rel_path(root, row["rel_path"])
        target = thumb_path(thumbs_root, row["id"])
        try:
            if row["media_kind"] == "image":
                bits, (width, height) = read_image(path, target)
                status = "done" if bits is not None else "flat"
                stats.flat += bits is None
                conn.execute(
                    "UPDATE files SET visual_status = ?, phash = ?, has_thumb = 1, visual_error = NULL,"
                    " width = COALESCE(width, ?), height = COALESCE(height, ?) WHERE id = ?",
                    (status, to_signed(bits) if bits is not None else None, width, height, row["id"]),
                )
            else:
                process_video(ffmpeg, path, target, row["duration_seconds"])
                conn.execute(
                    "UPDATE files SET visual_status = 'done', has_thumb = 1, visual_error = NULL WHERE id = ?",
                    (row["id"],),
                )
        except Exception as error:  # corrupt files are common on old drives; record and go on
            stats.errors += 1
            conn.execute(
                "UPDATE files SET visual_status = 'error', visual_error = ? WHERE id = ?",
                (f"{type(error).__name__}: {error}"[:500], row["id"]),
            )
        stats.done += 1
        pending_commit += 1
        if pending_commit >= 50:
            conn.commit()
            pending_commit = 0
        now = time.monotonic()
        if progress and now - last_report >= progress_every:
            last_report = now
            progress(stats)

    conn.commit()
    if progress:
        progress(stats)
    return stats


def retry_errors(conn: sqlite3.Connection) -> int:
    """Put files that failed back in the queue (e.g. after installing pillow-heif)."""
    cur = conn.execute("UPDATE files SET visual_status = 'pending' WHERE visual_status = 'error'")
    conn.commit()
    return cur.rowcount
