"""Local time of a capture, for files that store it in UTC.

Phone videos (QuickTime/MP4) store their creation time in UTC. To put a video
recorded at 22:00 in Brazil on the right day, the UTC time is converted to the
time zone of the place where it was recorded (from its GPS position) or, with
no GPS, to the home time zone (America/Sao_Paulo by default).

The GPS -> time zone lookup uses the optional `timezonefinder` package, which
works offline. Without it every conversion uses the home time zone.
"""

from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

from . import config

try:  # optional, offline GPS -> time zone name
    from timezonefinder import TimezoneFinder

    _FINDER = TimezoneFinder()
except ImportError:  # pragma: no cover - depends on the machine
    _FINDER = None


def home_zone() -> ZoneInfo:
    return ZoneInfo(config.HOME_TIMEZONE)


@lru_cache(maxsize=4096)
def _zone_for_cell(lat: float, lon: float) -> str | None:
    if _FINDER is None:
        return None
    return _FINDER.timezone_at(lat=lat, lng=lon)


def zone_for(lat: float | None, lon: float | None) -> ZoneInfo:
    """Time zone at a GPS position (rounded to ~1 km for caching), else the home zone."""
    if lat is None or lon is None:
        return home_zone()
    name = _zone_for_cell(round(lat, 2), round(lon, 2))
    return ZoneInfo(name) if name else home_zone()


def utc_to_local(utc_iso: str, lat: float | None = None, lon: float | None = None) -> str:
    """'2019-03-13T01:00:00' (UTC) -> '2019-03-12T22:00:00' (local wall time, no offset)."""
    moment = datetime.fromisoformat(utc_iso).replace(tzinfo=timezone.utc)
    return moment.astimezone(zone_for(lat, lon)).replace(tzinfo=None).isoformat(timespec="seconds")
