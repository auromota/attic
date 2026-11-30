"""Dates for photos and videos that have none in their metadata.

Scanned, edited, exported and received (WhatsApp) files often lost their
EXIF date. The date is inferred, in this order, from:

1. the file name   (IMG_20190312_101500.jpg, IMG-20190312-WA0001.jpg,
                    WhatsApp Image 2019-03-12 at 10.15.00.jpeg, Screenshot_2019...)
2. the numbering   (IMG_0012 sits between IMG_0011 and IMG_0013, both dated)
3. the neighbors   (other dated photos in the same folder span only a few days)
4. the folder name ("2019-03-12 Praia", "Fotos/2019/03", "Março 2019", "2019")
5. the file's modified time (last resort: copies often reset it)

Every result is a suggestion the user confirms, usually a whole folder at once.
"""

from __future__ import annotations

import re
import sqlite3
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .db import utc_now

MONTHS = {
    "jan": 1, "janeiro": 1, "january": 1,
    "fev": 2, "fevereiro": 2, "feb": 2, "february": 2,
    "mar": 3, "março": 3, "marco": 3, "march": 3,
    "abr": 4, "abril": 4, "apr": 4, "april": 4,
    "mai": 5, "maio": 5, "may": 5,
    "jun": 6, "junho": 6, "june": 6,
    "jul": 7, "julho": 7, "july": 7,
    "ago": 8, "agosto": 8, "aug": 8, "august": 8,
    "set": 9, "setembro": 9, "sep": 9, "sept": 9, "september": 9,
    "out": 10, "outubro": 10, "oct": 10, "october": 10,
    "nov": 11, "novembro": 11, "november": 11,
    "dez": 12, "dezembro": 12, "dec": 12, "december": 12,
}

MIN_YEAR = 1990
NEIGHBOR_MAX_SPAN_DAYS = 3

# 20190312, 2019-03-12, 2019_03_12, 2019.03.12, optionally followed by a time.
YMD = re.compile(
    r"(?<!\d)((?:19|20)\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])"
    r"(?:(?:[ _T-]|\s+at\s+)?([01]\d|2[0-3])[-_.:h]?([0-5]\d)[-_.:m]?([0-5]\d)(?:\d{3})?)?(?!\d)",  # optional milliseconds (Pixel)
    re.IGNORECASE,
)
DMY = re.compile(r"(?<!\d)(0[1-9]|[12]\d|3[01])[-_.](0[1-9]|1[0-2])[-_.]((?:19|20)\d{2})(?!\d)")
YM = re.compile(r"(?<!\d)((?:19|20)\d{2})[-_.](0[1-9]|1[0-2])(?![-_.]?\d)")
YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
MONTH_NAME_YEAR = re.compile(r"(?<![a-zà-ÿ])([a-zà-ÿ]{3,9})\.?[\s_-]*(?:de\s+)?((?:19|20)\d{2})(?!\d)", re.IGNORECASE)
EPOCH = re.compile(r"(?<!\d)(1[0-9]{9})(\d{3})?(?!\d)")  # unix seconds or milliseconds (2001-2033)
SEQUENCE = re.compile(r"^(.*?)(\d{3,6})(\D*)$")


@dataclass(frozen=True)
class Guess:
    value: str          # 'YYYY-MM-DD', 'YYYY-MM' or 'YYYY'; may carry 'THH:MM:SS' when from a name
    source: str         # filename | sequence | neighbors | folder | mtime
    confidence: str     # high | medium | low
    detail: str = ""

    @property
    def precision(self) -> str:
        return {4: "year", 7: "month"}.get(len(self.value), "day")


def _valid(year: int, month: int = 1, day: int = 1) -> bool:
    if not MIN_YEAR <= year <= datetime.now().year + 1:
        return False
    try:
        date(year, month, day)
    except ValueError:
        return False
    return True


def from_name(name: str) -> Guess | None:
    """Date (and time when present) written in a file name."""
    stem = name.rsplit(".", 1)[0]
    for match in YMD.finditer(stem):
        year, month, day = int(match[1]), int(match[2]), int(match[3])
        if not _valid(year, month, day):
            continue
        value = f"{year:04d}-{month:02d}-{day:02d}"
        if match[4]:
            value += f"T{match[4]}:{match[5]}:{match[6]}"
        return Guess(value, "filename", "high", name)
    for match in DMY.finditer(stem):
        day, month, year = int(match[1]), int(match[2]), int(match[3])
        if _valid(year, month, day):
            return Guess(f"{year:04d}-{month:02d}-{day:02d}", "filename", "high", name)
    match = EPOCH.search(stem)
    if match:
        moment = datetime.fromtimestamp(int(match[1]))
        if _valid(moment.year):
            return Guess(moment.isoformat(timespec="seconds"), "filename", "medium", f"{name} (timestamp)")
    return None


def from_folder(rel_dir: str) -> Guess | None:
    """Most precise date found in the folder path, deepest folder first."""
    parts = [part for part in rel_dir.split("/") if part]
    best: Guess | None = None
    year_from_parent: int | None = None
    for part in parts:  # walk down so "2019/03" combines
        guess = None
        if match := YMD.search(part):
            if _valid(int(match[1]), int(match[2]), int(match[3])):
                guess = Guess(f"{match[1]}-{match[2]}-{match[3]}", "folder", "high", part)
        if guess is None and (match := DMY.search(part)):
            if _valid(int(match[3]), int(match[2]), int(match[1])):
                guess = Guess(f"{match[3]}-{match[2]}-{match[1]}", "folder", "high", part)
        if guess is None and (match := YM.search(part)):
            if _valid(int(match[1]), int(match[2])):
                guess = Guess(f"{match[1]}-{match[2]}", "folder", "medium", part)
        if guess is None:
            for match in MONTH_NAME_YEAR.finditer(part):
                month = MONTHS.get(match[1].lower())
                if month and _valid(int(match[2]), month):
                    guess = Guess(f"{match[2]}-{month:02d}", "folder", "medium", part)
                    break
        if guess is None and year_from_parent and re.fullmatch(r"(0[1-9]|1[0-2])(\s*-\s*\D+)?", part.strip()):
            month = int(part.strip()[:2])  # "2019/03" or "2019/03 - Março"
            guess = Guess(f"{year_from_parent:04d}-{month:02d}", "folder", "medium", part)
        if guess is None and (match := YEAR.search(part)):
            if _valid(int(match[1])):
                guess = Guess(match[1], "folder", "low", part)
        if guess is not None:
            if len(guess.value) >= len(best.value if best else ""):
                best = guess
            year_from_parent = int(guess.value[:4])
    return best


def _day(value: str) -> date:
    return date.fromisoformat(value[:10])


def from_sequence(name: str, dated_names: dict[str, str]) -> Guess | None:
    """IMG_0012 between dated IMG_0011 and IMG_0013 of the same day."""
    match = SEQUENCE.match(name.rsplit(".", 1)[0])
    if not match:
        return None
    prefix, number = match[1].lower(), int(match[2])
    below = above = None
    for other, captured in dated_names.items():
        other_match = SEQUENCE.match(other.rsplit(".", 1)[0])
        if not other_match or other_match[1].lower() != prefix:
            continue
        other_number = int(other_match[2])
        if other_number < number and (below is None or other_number > below[0]):
            below = (other_number, captured, other)
        elif other_number > number and (above is None or other_number < above[0]):
            above = (other_number, captured, other)
    if below and above:
        if _day(below[1]) == _day(above[1]):
            return Guess(below[1][:10], "sequence", "high", f"between {below[2]} and {above[2]}")
        return Guess(below[1][:10], "sequence", "medium", f"after {below[2]}")
    nearest = below or above
    if nearest and abs(nearest[0] - number) <= 5:
        return Guess(nearest[1][:10], "sequence", "medium", f"next to {nearest[2]}")
    return None


def from_neighbors(dates: list[str]) -> Guess | None:
    """Other dated photos in the same folder, when they span only a few days."""
    if len(dates) < 2:
        return None
    days = sorted(_day(value) for value in dates)
    if (days[-1] - days[0]).days > NEIGHBOR_MAX_SPAN_DAYS:
        return None
    middle = days[0] + timedelta(days=round(statistics.median([(d - days[0]).days for d in days])))
    return Guess(middle.isoformat(), "neighbors", "medium", f"{len(days)} dated files in the folder")


def infer(name: str, rel_dir: str, mtime: float, dated_names: dict[str, str]) -> Guess:
    """Best guess for one file. Always returns something (mtime at worst)."""
    for guess in (
        from_name(name),
        from_sequence(name, dated_names),
        from_neighbors(list(dated_names.values())),
    ):
        if guess is not None:
            return guess
    folder = from_folder(rel_dir)
    modified = datetime.fromtimestamp(mtime)
    if folder is not None:
        # A folder that only gives the year or month is refined by mtime when they agree.
        if folder.precision != "day" and modified.isoformat().startswith(folder.value):
            return Guess(modified.date().isoformat(), "folder", "low", f"{folder.detail} + file date")
        return folder
    return Guess(modified.isoformat(timespec="seconds"), "mtime", "low", "file modified time")


UPSERT = """
INSERT INTO date_inferences(file_id, value, precision, source, confidence, detail, status, decided_at)
VALUES (:file_id, :value, :precision, :source, :confidence, :detail, 'suggested', NULL)
ON CONFLICT(file_id) DO UPDATE SET value = excluded.value, precision = excluded.precision,
    source = excluded.source, confidence = excluded.confidence, detail = excluded.detail
WHERE date_inferences.status = 'suggested'
"""


def infer_missing(conn: sqlite3.Connection) -> int:
    """Suggest a date for every photo/video without a capture date. User decisions are kept."""
    rows = conn.execute(
        "SELECT id, volume_id, rel_path, name, mtime, capture_date FROM files"
        " WHERE missing = 0 AND media_kind IN ('image', 'video', 'raw')"
    ).fetchall()
    by_folder: dict[tuple[int, str], list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        by_folder[(row["volume_id"], row["rel_path"].rpartition("/")[0])].append(row)

    suggested = 0
    for (_, rel_dir), files in by_folder.items():
        dated = {row["name"]: row["capture_date"] for row in files if row["capture_date"]}
        for row in files:
            if row["capture_date"]:
                continue
            guess = infer(row["name"], rel_dir, row["mtime"], dated)
            conn.execute(
                UPSERT,
                {
                    "file_id": row["id"], "value": guess.value, "precision": guess.precision,
                    "source": guess.source, "confidence": guess.confidence, "detail": guess.detail,
                },
            )
            suggested += 1
    conn.commit()
    return suggested


def effective_date(row: sqlite3.Row | dict) -> tuple[str | None, str]:
    """(date to organize by, state) where state is exif | confirmed | waiting | none.

    `row` needs capture_date, inferred_value and inferred_status (see plan queries).
    """
    if row["capture_date"]:
        return row["capture_date"], "exif"
    if row["inferred_value"] and row["inferred_status"] == "confirmed":
        return row["inferred_value"], "confirmed"
    if row["inferred_value"] and row["inferred_status"] == "suggested":
        return row["inferred_value"], "waiting"
    return None, "none"


def list_batches(conn: sqlite3.Connection, status: str = "suggested", limit: int = 50, offset: int = 0) -> list[dict]:
    """Suggestions grouped by folder + date + source, for one-click confirmation."""
    rows = conn.execute(
        """
        SELECT f.volume_id, v.name AS volume_name,
               rtrim(f.rel_path, replace(f.rel_path, '/', '')) AS folder,
               substr(d.value, 1, 10) AS day, d.source, d.confidence,
               COUNT(*) AS files, MIN(f.id) AS sample_id, MIN(d.detail) AS detail
        FROM date_inferences d
        JOIN files f ON f.id = d.file_id
        JOIN volumes v ON v.id = f.volume_id
        WHERE d.status = ? AND f.missing = 0
        GROUP BY f.volume_id, folder, day, d.source, d.confidence
        ORDER BY CASE d.confidence WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, files DESC, folder
        LIMIT ? OFFSET ?
        """,
        (status, limit, offset),
    ).fetchall()
    batches = []
    for row in rows:
        batch = dict(row)
        batch["folder"] = batch["folder"].rstrip("/")
        samples = conn.execute(
            """
            SELECT f.id, f.name, f.has_thumb FROM date_inferences d JOIN files f ON f.id = d.file_id
            WHERE d.status = ? AND f.volume_id = ? AND rtrim(f.rel_path, replace(f.rel_path, '/', '')) = ?
              AND substr(d.value, 1, 10) = ? AND d.source = ?
            ORDER BY f.name LIMIT 6
            """,
            (status, row["volume_id"], row["folder"], row["day"], row["source"]),
        ).fetchall()
        batch["samples"] = [dict(sample) for sample in samples]
        batches.append(batch)
    return batches


def decide_batch(
    conn: sqlite3.Connection, volume_id: int, folder: str, day: str, source: str, accept: bool, new_value: str | None = None
) -> int:
    """Confirm (optionally with a corrected date) or reject one batch."""
    if new_value is not None:
        if not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", new_value):
            raise ValueError("Use YYYY-MM-DD, YYYY-MM or YYYY.")
        parts = [int(p) for p in new_value.split("-")]
        if not _valid(*parts):
            raise ValueError("That date does not exist.")
    prefix = folder + "/" if folder else ""
    ids = [
        row["file_id"]
        for row in conn.execute(
            """
            SELECT d.file_id, f.rel_path FROM date_inferences d JOIN files f ON f.id = d.file_id
            WHERE d.status = 'suggested' AND f.volume_id = ? AND substr(d.value, 1, 10) = ? AND d.source = ?
            """,
            (volume_id, day, source),
        )
        if row["rel_path"].startswith(prefix) and "/" not in row["rel_path"][len(prefix):]
    ]
    now = utc_now()
    for file_id in ids:
        if accept:
            conn.execute(
                "UPDATE date_inferences SET status = 'confirmed', decided_at = ?,"
                " value = COALESCE(?, value), precision = CASE WHEN ? IS NULL THEN precision"
                " WHEN length(?) = 4 THEN 'year' WHEN length(?) = 7 THEN 'month' ELSE 'day' END"
                " WHERE file_id = ?",
                (now, new_value, new_value, new_value, new_value, file_id),
            )
        else:
            conn.execute("UPDATE date_inferences SET status = 'rejected', decided_at = ? WHERE file_id = ?", (now, file_id))
    conn.commit()
    return len(ids)


def summary(conn: sqlite3.Connection) -> dict:
    rows = conn.execute("SELECT status, COUNT(*) AS n FROM date_inferences GROUP BY status").fetchall()
    counts = {row["status"]: row["n"] for row in rows}
    return {status: counts.get(status, 0) for status in ("suggested", "confirmed", "rejected")}
