"""Event suggestions for the Galeria Pessoal.

Photos are grouped into folders by day. An event replaces the day folders it
covers with one named folder ("2019-03-12 a 15 - Viagem Floripa"). The program
only suggests; the user names (confirms) or rejects each suggestion.

Two kinds of suggestion:

- trip: consecutive days whose photos were taken far from home. "Home" is the
  place with most GPS photos in that year, so a move to another city is
  followed. Days without GPS (or without photos) may sit inside a trip.
- busy: a session (photos separated by less than 6 hours) with many photos,
  such as a party or a wedding.

A trip absorbs busy sessions inside it. Confirmed and rejected events are kept
across runs; new suggestions never overlap them. Membership of confirmed
events is refreshed, so photos from a drive cataloged later join them.
"""

from __future__ import annotations

import math
import re
import sqlite3
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from . import config, rules
from .db import utc_now
from .selection import EFFECTIVE_DATE, FROM_CAMERA, KEPT

MONTH_NAMES = [
    "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
    "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
]
INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


@dataclass
class Item:
    file_id: int
    when: datetime
    timed: bool  # False when only the day is known
    lat: float | None
    lon: float | None

    @property
    def day(self) -> date:
        return self.when.date()


@dataclass
class Candidate:
    kind: str
    items: list[Item] = field(default_factory=list)
    start_day: date | None = None
    end_day: date | None = None

    def finish(self) -> "Candidate":
        self.items.sort(key=lambda item: item.when)
        self.start_day = self.start_day or self.items[0].day
        self.end_day = self.end_day or self.items[-1].day
        return self


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (lat1, lon1, lat2, lon2))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


# --- folder names ----------------------------------------------------------

def clean_name(name: str) -> str:
    """Make a user-typed event name safe as a folder name on Windows and macOS."""
    name = INVALID_NAME_CHARS.sub(" ", name)
    name = re.sub(r"\s+", " ", name).strip().rstrip(".")
    return name[:80].strip()


def folder_name(start_day: date, end_day: date, name: str) -> str:
    """'2019-03-12 - Nome', '2019-03-12 a 15 - Nome', '2019-03-30 a 04-02 - Nome', '2019-12-30 a 2020-01-02 - Nome'."""
    if end_day == start_day:
        span = start_day.isoformat()
    elif (end_day.year, end_day.month) == (start_day.year, start_day.month):
        span = f"{start_day.isoformat()} a {end_day.day:02d}"
    elif end_day.year == start_day.year:
        span = f"{start_day.isoformat()} a {end_day.month:02d}-{end_day.day:02d}"
    else:
        span = f"{start_day.isoformat()} a {end_day.isoformat()}"
    return f"{span} - {clean_name(name)}"


def month_folder(day: date) -> str:
    return f"{day.year:04d}/{day.month:02d} - {MONTH_NAMES[day.month - 1]}"


# --- loading ---------------------------------------------------------------

def gallery_items(conn: sqlite3.Connection) -> list[Item]:
    rows = conn.execute(
        f"""
        SELECT f.id, f.volume_id, f.rel_path, {EFFECTIVE_DATE} AS taken, f.gps_lat, f.gps_lon
        FROM files f
        WHERE {KEPT} AND {FROM_CAMERA}
        """
    ).fetchall()
    user_rules = rules.load(conn)
    items = []
    for row in rows:
        if not row["taken"]:
            continue
        if user_rules and rules.match_rule(user_rules, row["volume_id"], row["rel_path"]):
            continue  # a rule sends it out of the gallery (e.g. work photos)
        timed = len(row["taken"]) > 10
        when = datetime.fromisoformat(row["taken"] if timed else row["taken"] + "T12:00:00")
        items.append(Item(row["id"], when, timed, row["gps_lat"], row["gps_lon"]))
    items.sort(key=lambda item: item.when)
    return items


# --- suggestions -----------------------------------------------------------

def sessions(items: list[Item], gap_hours: float) -> list[list[Item]]:
    """Timed items split wherever the pause is longer than gap_hours."""
    timed = [item for item in items if item.timed]
    result: list[list[Item]] = []
    for item in timed:
        if result and item.when - result[-1][-1].when <= timedelta(hours=gap_hours):
            result[-1].append(item)
        else:
            result.append([item])
    return result


def homes_by_year(items: list[Item], cell: float) -> dict[int, tuple[float, float]]:
    """Center of the grid cell with most GPS photos in each year (overall home for sparse years)."""
    located = [item for item in items if item.lat is not None]

    def home_of(group: list[Item]) -> tuple[float, float]:
        cells = Counter((math.floor(i.lat / cell), math.floor(i.lon / cell)) for i in group)
        best = cells.most_common(1)[0][0]
        inside = [i for i in group if (math.floor(i.lat / cell), math.floor(i.lon / cell)) == best]
        return statistics.fmean(i.lat for i in inside), statistics.fmean(i.lon for i in inside)

    if not located:
        return {}
    overall = home_of(located)
    by_year: dict[int, list[Item]] = defaultdict(list)
    for item in located:
        by_year[item.when.year].append(item)
    years = range(min(by_year), max(by_year) + 1)
    return {year: home_of(by_year[year]) if len(by_year.get(year, [])) >= 20 else overall for year in years}


def trips(items: list[Item]) -> list[Candidate]:
    homes = homes_by_year(items, config.EVENT_HOME_CELL_DEGREES)
    if not homes:
        return []
    by_day: dict[date, list[Item]] = defaultdict(list)
    for item in items:
        by_day[item.day].append(item)

    def is_away(day: date) -> bool | None:
        located = [i for i in by_day[day] if i.lat is not None]
        if not located:
            return None
        home = homes.get(day.year) or next(iter(homes.values()))
        lat = statistics.median(i.lat for i in located)
        lon = statistics.median(i.lon for i in located)
        return haversine_km(lat, lon, *home) > config.EVENT_AWAY_KM

    result: list[Candidate] = []
    current: list[date] = []
    pending_unknown: list[date] = []
    for day in sorted(by_day):
        away = is_away(day)
        gap_ok = current and (day - current[-1]).days - 1 <= config.EVENT_TRIP_MAX_GAP_DAYS
        if away:
            if current and gap_ok:
                current.extend(pending_unknown)
                current.append(day)
            else:
                if current:
                    result.append(_trip(current, by_day))
                current = [day]
            pending_unknown = []
        elif away is None and current and gap_ok and len(pending_unknown) < config.EVENT_TRIP_MAX_GAP_DAYS:
            pending_unknown.append(day)
        else:
            if current:
                result.append(_trip(current, by_day))
            current, pending_unknown = [], []
    if current:
        result.append(_trip(current, by_day))
    return result


def _trip(days: list[date], by_day: dict[date, list[Item]]) -> Candidate:
    items = [item for day in days for item in by_day[day]]
    return Candidate("trip", items, days[0], days[-1]).finish()


def busy_sessions(items: list[Item]) -> list[Candidate]:
    result = []
    for session in sessions(items, config.EVENT_SESSION_GAP_HOURS):
        if len(session) < config.EVENT_BUSY_MIN_ITEMS:
            continue
        candidate = Candidate("busy", list(session)).finish()
        # Day-only items of the first day go with the event too.
        candidate.items += [i for i in items if not i.timed and i.day == candidate.start_day]
        result.append(candidate)
    return result


def _overlaps(a_start: date, a_end: date, b_start: date, b_end: date) -> bool:
    return a_start <= b_end and b_start <= a_end


def _members(conn_items: list[Item], kind: str, start_at: str, end_at: str, start_day: str, end_day: str) -> list[Item]:
    """Items of an existing event, recomputed from its range."""
    if kind == "trip":
        first, last = date.fromisoformat(start_day), date.fromisoformat(end_day)
        return [item for item in conn_items if first <= item.day <= last]
    begin, end = datetime.fromisoformat(start_at), datetime.fromisoformat(end_at)
    return [
        item for item in conn_items
        if (item.timed and begin <= item.when <= end) or (not item.timed and item.day == begin.date())
    ]


def _place(items: list[Item]) -> tuple[float | None, float | None]:
    located = [item for item in items if item.lat is not None]
    if not located:
        return None, None
    return statistics.median(i.lat for i in located), statistics.median(i.lon for i in located)


def suggest(conn: sqlite3.Connection) -> int:
    """Recompute suggestions. Returns how many events are waiting for review."""
    items = gallery_items(conn)
    kept = conn.execute("SELECT * FROM events WHERE status IN ('confirmed', 'rejected')").fetchall()

    conn.execute("DELETE FROM event_files")  # membership is rebuilt below, confirmed events included
    conn.execute("DELETE FROM events WHERE status = 'suggested'")

    taken: set[int] = set()
    for event in kept:
        if event["status"] != "confirmed":
            continue
        members = [i for i in _members(items, event["kind"], event["start_at"], event["end_at"],
                                       event["start_day"], event["end_day"]) if i.file_id not in taken]
        taken.update(i.file_id for i in members)
        conn.executemany(
            "INSERT INTO event_files(file_id, event_id) VALUES (?, ?)", [(i.file_id, event["id"]) for i in members]
        )
        conn.execute("UPDATE events SET item_count = ? WHERE id = ?", (len(members), event["id"]))

    blocked = [(date.fromisoformat(e["start_day"]), date.fromisoformat(e["end_day"])) for e in kept]
    found = trips(items)
    found += [
        busy for busy in busy_sessions(items)
        if not any(_overlaps(busy.start_day, busy.end_day, t.start_day, t.end_day) for t in found)
    ]

    now = utc_now()
    created = 0
    for candidate in sorted(found, key=lambda c: c.start_day):
        if any(_overlaps(candidate.start_day, candidate.end_day, start, end) for start, end in blocked):
            continue
        members = [item for item in candidate.items if item.file_id not in taken]
        if not members:
            continue
        lat, lon = _place(members)
        cur = conn.execute(
            "INSERT INTO events(kind, start_at, end_at, start_day, end_day, item_count, lat, lon, status, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'suggested', ?)",
            (
                candidate.kind, members[0].when.isoformat(timespec="seconds"),
                members[-1].when.isoformat(timespec="seconds"), candidate.start_day.isoformat(),
                candidate.end_day.isoformat(), len(members), lat, lon, now,
            ),
        )
        conn.executemany(
            "INSERT INTO event_files(file_id, event_id) VALUES (?, ?)", [(i.file_id, cur.lastrowid) for i in members]
        )
        taken.update(item.file_id for item in members)
        created += 1
    conn.commit()
    return created


# --- decisions -------------------------------------------------------------

def confirm(conn: sqlite3.Connection, event_id: int, name: str) -> None:
    name = clean_name(name)
    if not name:
        raise ValueError("Give the event a name.")
    cur = conn.execute(
        "UPDATE events SET status = 'confirmed', name = ?, decided_at = ? WHERE id = ?", (name, utc_now(), event_id)
    )
    if cur.rowcount == 0:
        raise ValueError("Unknown event.")
    conn.commit()


def reject(conn: sqlite3.Connection, event_id: int) -> None:
    cur = conn.execute("UPDATE events SET status = 'rejected', decided_at = ? WHERE id = ?", (utc_now(), event_id))
    if cur.rowcount == 0:
        raise ValueError("Unknown event.")
    conn.execute("DELETE FROM event_files WHERE event_id = ?", (event_id,))
    conn.commit()


def reopen(conn: sqlite3.Connection, event_id: int) -> None:
    """Undo a decision: the event becomes a suggestion again on the next run."""
    conn.execute("UPDATE events SET status = 'suggested', decided_at = NULL WHERE id = ?", (event_id,))
    conn.commit()


def list_events(conn: sqlite3.Connection, status: str = "suggested", limit: int = 30, offset: int = 0) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM events WHERE status = ? ORDER BY start_day, id LIMIT ? OFFSET ?", (status, limit, offset)
    ).fetchall()
    result = []
    for row in rows:
        samples = conn.execute(
            """
            SELECT f.id, f.name, f.has_thumb FROM event_files e JOIN files f ON f.id = e.file_id
            WHERE e.event_id = ? ORDER BY f.capture_date, f.id
            """,
            (row["id"],),
        ).fetchall()
        step = max(1, len(samples) // 8)
        event = dict(row)
        event["samples"] = [dict(s) for s in samples[::step][:8]]
        start, end = date.fromisoformat(row["start_day"]), date.fromisoformat(row["end_day"])
        event["days"] = (end - start).days + 1
        event["folder_preview"] = folder_name(start, end, row["name"] or "Nome")
        result.append(event)
    return result


def summary(conn: sqlite3.Connection) -> dict:
    counts = dict(conn.execute("SELECT status, COUNT(*) FROM events GROUP BY status").fetchall())
    return {status: counts.get(status, 0) for status in ("suggested", "confirmed", "rejected")}
