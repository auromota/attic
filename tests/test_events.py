from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from attic import db, events

HOME = (-23.55, -46.63)       # São Paulo
FLORIPA = (-27.59, -48.55)    # ~490 km away
NEARBY = (-23.60, -46.70)     # same city


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(tmp_path / "catalog.db")
    connection.execute("INSERT INTO volumes(id, name, root_path, registered_at) VALUES (1, 'HD', '/x', 'now')")
    yield connection
    connection.close()


class Photos:
    def __init__(self, conn):
        self.conn = conn
        self.n = 0

    def add(self, when: datetime, where=None, camera=True, count=1, step_minutes=5):
        ids = []
        for i in range(count):
            self.n += 1
            taken = when + timedelta(minutes=i * step_minutes)
            cur = self.conn.execute(
                "INSERT INTO files(volume_id, rel_path, name, extension, media_kind, size, mtime, capture_date,"
                " camera_model, gps_lat, gps_lon) VALUES (1, ?, ?, '.jpg', 'image', ?, 0, ?, ?, ?, ?)",
                (f"p/{self.n}.jpg", f"{self.n}.jpg", 1000 + self.n, taken.isoformat(timespec="seconds"),
                 "Phone" if camera else None, where[0] if where else None, where[1] if where else None),
            )
            ids.append(cur.lastrowid)
        self.conn.commit()
        return ids


def at(day: str, hour: int = 12) -> datetime:
    return datetime.fromisoformat(day) + timedelta(hours=hour)


def home_background(photos):
    # Enough GPS photos at home during the year for it to be "home".
    for i in range(25):
        photos.add(at("2019-09-01") + timedelta(days=i * 3), HOME)


def test_trip_with_a_day_without_gps_inside(conn):
    photos = Photos(conn)
    home_background(photos)
    photos.add(at("2019-03-12", 10), FLORIPA, count=5)
    photos.add(at("2019-03-13", 10), None, count=3)  # no GPS: still inside the trip
    photos.add(at("2019-03-14", 10), FLORIPA, count=5)
    photos.add(at("2019-03-15", 9), FLORIPA, count=2)
    photos.add(at("2019-03-16", 10), NEARBY, count=2)  # back home

    assert events.suggest(conn) == 1
    trip = events.list_events(conn)[0]
    assert (trip["kind"], trip["start_day"], trip["end_day"], trip["item_count"]) == ("trip", "2019-03-12", "2019-03-15", 15)
    assert trip["days"] == 4 and round(trip["lat"]) == -28


def test_busy_session_is_suggested_and_small_ones_are_not(conn):
    photos = Photos(conn)
    home_background(photos)
    photos.add(at("2019-06-01", 20), HOME, count=50, step_minutes=4)  # party 20:00 -> 23:16
    photos.add(at("2019-06-02", 10), HOME, count=10)                    # next morning, separate
    photos.add(at("2019-07-01", 15), HOME, count=12)                    # small outing

    assert events.suggest(conn) == 1
    busy = events.list_events(conn)[0]
    assert (busy["kind"], busy["start_day"], busy["item_count"]) == ("busy", "2019-06-01", 50)


def test_busy_session_crossing_midnight_keeps_its_photos_only(conn):
    photos = Photos(conn)
    home_background(photos)
    photos.add(at("2019-06-01", 22), HOME, count=45, step_minutes=6)  # 22:00 -> 02:24
    photos.add(at("2019-06-02", 14), HOME, count=3)
    events.suggest(conn)
    busy = events.list_events(conn)[0]
    assert (busy["start_day"], busy["end_day"], busy["item_count"]) == ("2019-06-01", "2019-06-02", 45)


def test_photos_without_camera_exif_are_not_in_events(conn):
    photos = Photos(conn)
    home_background(photos)
    photos.add(at("2019-03-12", 10), FLORIPA, count=5, camera=False)
    assert events.suggest(conn) == 0


def test_decisions_survive_reruns_and_confirmed_events_gain_new_photos(conn):
    photos = Photos(conn)
    home_background(photos)
    photos.add(at("2019-03-12", 10), FLORIPA, count=5)
    photos.add(at("2019-08-20", 10), FLORIPA, count=5)
    assert events.suggest(conn) == 2
    first, second = events.list_events(conn)
    events.confirm(conn, first["id"], "Viagem Floripa")
    events.reject(conn, second["id"])

    # A drive cataloged later has more photos of the confirmed trip.
    photos.add(at("2019-03-12", 15), FLORIPA, count=3)
    assert events.suggest(conn) == 0
    confirmed = events.list_events(conn, "confirmed")[0]
    assert confirmed["item_count"] == 8 and confirmed["name"] == "Viagem Floripa"
    assert events.summary(conn) == {"suggested": 0, "confirmed": 1, "rejected": 1}

    events.reopen(conn, second["id"])
    assert events.summary(conn)["suggested"] == 1


def test_confirm_needs_a_usable_name(conn):
    photos = Photos(conn)
    home_background(photos)
    photos.add(at("2019-03-12", 10), FLORIPA, count=5)
    events.suggest(conn)
    event_id = events.list_events(conn)[0]["id"]
    with pytest.raises(ValueError):
        events.confirm(conn, event_id, '  /:*  ')
    events.confirm(conn, event_id, 'Praia: "Joaquina"')
    assert events.list_events(conn, "confirmed")[0]["name"] == "Praia Joaquina"


@pytest.mark.parametrize(
    "start, end, expected",
    [
        ("2019-03-12", "2019-03-12", "2019-03-12 - Nome"),
        ("2019-03-12", "2019-03-15", "2019-03-12 a 15 - Nome"),
        ("2019-03-30", "2019-04-02", "2019-03-30 a 04-02 - Nome"),
        ("2019-12-30", "2020-01-02", "2019-12-30 a 2020-01-02 - Nome"),
    ],
)
def test_folder_names(start, end, expected):
    assert events.folder_name(date.fromisoformat(start), date.fromisoformat(end), "Nome") == expected


def test_month_folder():
    assert events.month_folder(date(2019, 3, 2)) == "2019/03 - Março"


def test_haversine():
    assert 480 < events.haversine_km(*HOME, *FLORIPA) < 500
