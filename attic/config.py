"""Static configuration: file kinds, ignored folders and tuning constants."""

from __future__ import annotations

import os
from pathlib import Path

# Where the catalog lives unless overridden with --db or ATTIC_DB.
DEFAULT_DB_PATH = Path(os.environ.get("ATTIC_DB", Path.home() / "attic" / "catalog.db"))

# Bytes read from the start and from the end of a file for the partial hash.
PARTIAL_HASH_CHUNK = 64 * 1024

# Read buffer for full hashes. Large sequential reads are kind to old spinning drives.
FULL_HASH_BUFFER = 4 * 1024 * 1024

# How many files are written to the catalog per transaction during a scan.
SCAN_COMMIT_EVERY = 2000

# How many files are sent to ExifTool per call.
METADATA_BATCH_SIZE = 200

# Folder names skipped anywhere in the tree (compared case-insensitively).
IGNORED_DIR_NAMES = {
    "$recycle.bin",
    "system volume information",
    "recycler",
    "$windows.~bt",
    "$windows.~ws",
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "appdata",
    ".trashes",
    ".spotlight-v100",
    ".fseventsd",
    ".temporaryitems",
    ".documentrevisions-v100",
    "__pycache__",
    "node_modules",
    ".git",
}

# File names skipped anywhere (compared case-insensitively).
IGNORED_FILE_NAMES = {
    "thumbs.db",
    "desktop.ini",
    ".ds_store",
    "pagefile.sys",
    "hiberfil.sys",
    "swapfile.sys",
}

MEDIA_KINDS: dict[str, set[str]] = {
    "image": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".heif", ".webp", ".avif"},
    "raw": {".cr2", ".cr3", ".nef", ".arw", ".dng", ".orf", ".rw2", ".raf", ".srw", ".pef"},
    "video": {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".mts", ".m2ts", ".wmv", ".3gp", ".mpg", ".mpeg", ".webm", ".insv", ".lrv"},
    "audio": {".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg", ".wma", ".opus"},
    "document": {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp", ".txt", ".rtf", ".md", ".csv", ".pages", ".numbers", ".key"},
    "archive": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso", ".dmg"},
    "executable": {".exe", ".msi", ".bat", ".cmd", ".apk", ".app", ".pkg", ".deb"},
}

# Kinds whose metadata is extracted with ExifTool.
METADATA_KINDS = {"image", "raw", "video"}

# Kinds that get a thumbnail (and, for images, a perceptual hash).
VISUAL_KINDS = {"image", "video"}

# Thumbnails: longest edge in pixels and JPEG quality. Stored next to the catalog,
# never on the source drives.
THUMB_SIZE = 320
THUMB_QUALITY = 80

# Time zone used for phone videos without GPS (their clocks are stored in UTC).
HOME_TIMEZONE = os.environ.get("ATTIC_TIMEZONE", "America/Sao_Paulo")

# Two photos are "similar" when their perceptual hashes differ in at most this many bits (of 64).
SIMILAR_MAX_DISTANCE = 6

# Events. A new session starts after this many hours without photos.
EVENT_SESSION_GAP_HOURS = 6
# A session with at least this many photos/videos is suggested as an event (party, wedding...).
EVENT_BUSY_MIN_ITEMS = 40
# Days whose photos are farther than this from home are "away"; runs of away days are trips.
EVENT_AWAY_KM = 60
# Grid used to find "home" each year (degrees; 0.25 is ~28 km).
EVENT_HOME_CELL_DEGREES = 0.25
# Days without photos (or without GPS) that may sit inside one trip.
EVENT_TRIP_MAX_GAP_DAYS = 2

# Subfolder of a gallery day (or event) for photos received from other people.
RECEIVED_SUBFOLDER = "Recebidas"

# A folder must hold at least this many files to be reported as a duplicate folder.
FOLDER_MIN_FILES = 2


def thumbs_dir(db_path: Path) -> Path:
    return Path(db_path).parent / "thumbs"

_EXTENSION_TO_KIND = {ext: kind for kind, exts in MEDIA_KINDS.items() for ext in exts}


def media_kind_for(extension: str) -> str:
    """Return the media kind for a lowercase extension such as '.jpg'."""
    return _EXTENSION_TO_KIND.get(extension.lower(), "other")
