from __future__ import annotations

from attic import metadata


def test_parse_exif_date():
    assert metadata.parse_exif_date("2019:03:12 10:04:55") == "2019-03-12T10:04:55"
    assert metadata.parse_exif_date("2019:03:12 10:04:55+02:00") == "2019-03-12T10:04:55"
    assert metadata.parse_exif_date("0000:00:00 00:00:00") is None
    assert metadata.parse_exif_date("garbage") is None
    assert metadata.parse_exif_date(None) is None


def test_extract_fields_falls_back_through_date_tags():
    fields = metadata.extract_fields(
        {"CreateDate": "2021:07:01 18:30:00", "Make": "Apple ", "Model": "iPhone 12", "ImageWidth": 4032,
         "ImageHeight": 3024, "Duration": 12.5}
    )
    assert fields == {
        "capture_date": "2021-07-01T18:30:00",
        "camera_make": "Apple",
        "camera_model": "iPhone 12",
        "width": 4032,
        "height": 3024,
        "duration_seconds": 12.5,
        "gps_lat": None,
        "gps_lon": None,
        "capture_source": "exif",
    }


def test_extract_pending_without_exiftool_reports_it(conn, volume, drive, monkeypatch):
    monkeypatch.setattr(metadata, "find_exiftool", lambda: None)
    stats = metadata.extract_pending(conn)
    assert stats.exiftool_missing


def test_extract_pending_stores_results(conn, volume, drive, monkeypatch):
    from attic import scanner

    scanner.scan_volume(conn, volume, drive)

    def fake_exiftool(_exe, paths):
        return {
            metadata._normalize(str(p)): {"SourceFile": str(p), "DateTimeOriginal": "2019:03:12 10:00:00", "Model": "X-T3"}
            for p in paths
        }

    monkeypatch.setattr(metadata, "run_exiftool", fake_exiftool)
    stats = metadata.extract_pending(conn, exiftool="exiftool")
    row = conn.execute("SELECT * FROM files WHERE rel_path = 'Outros/parecido.jpg'").fetchone()

    assert stats.done == 4
    assert row["metadata_status"] == "done"
    assert row["capture_date"] == "2019-03-12T10:00:00"
    assert row["camera_model"] == "X-T3"


def test_phone_video_utc_time_is_converted_to_local():
    # 01:30 UTC on the 13th is 22:30 on the 12th in Brazil (no GPS: home zone).
    fields = metadata.extract_fields({"CreateDate": "2019:03:13 01:30:00", "Make": "samsung"}, "video")
    assert (fields["capture_date"], fields["capture_source"]) == ("2019-03-12T22:30:00", "quicktime_utc")
    # Android videos often have no Make at all: still UTC.
    fields = metadata.extract_fields({"CreateDate": "2019:03:13 01:30:00"}, "video")
    assert fields["capture_date"] == "2019-03-12T22:30:00"


def test_video_local_times_are_kept():
    fields = metadata.extract_fields(
        {"CreationDate": "2019:03:12 22:30:00-03:00", "CreateDate": "2019:03:13 01:30:00", "Make": "Apple"}, "video"
    )
    assert (fields["capture_date"], fields["capture_source"]) == ("2019-03-12T22:30:00", "quicktime_local")
    fields = metadata.extract_fields({"CreateDate": "2019:03:12 22:30:00", "Make": "Canon"}, "video")
    assert (fields["capture_date"], fields["capture_source"]) == ("2019-03-12T22:30:00", "camera_local")


def test_gps_time_zone_is_used_when_available(monkeypatch):
    from attic import timezones

    monkeypatch.setattr(timezones, "_zone_for_cell", lambda lat, lon: "Europe/Lisbon")
    fields = metadata.extract_fields(
        {"CreateDate": "2019:07:01 20:00:00", "Make": "Apple", "GPSLatitude": 38.72, "GPSLongitude": -9.14}, "video"
    )
    assert fields["capture_date"] == "2019-07-01T21:00:00"  # Lisbon summer time, UTC+1
    assert (fields["gps_lat"], fields["gps_lon"]) == (38.72, -9.14)


def test_zero_gps_is_treated_as_missing():
    fields = metadata.extract_fields({"GPSLatitude": 0, "GPSLongitude": 0}, "image")
    assert fields["gps_lat"] is None and fields["gps_lon"] is None


def test_recompute_captures_uses_stored_records(conn, volume, drive):
    import json

    from attic import scanner

    scanner.scan_volume(conn, volume, drive)
    conn.execute(
        "UPDATE files SET metadata_status = 'done', media_kind = 'video', metadata_json = ?, capture_date = NULL"
        " WHERE rel_path = 'Outros/parecido.jpg'",
        (json.dumps({"CreateDate": "2019:03:13 01:30:00"}),),
    )
    conn.commit()
    assert metadata.recompute_captures(conn) == 1
    row = conn.execute("SELECT * FROM files WHERE rel_path = 'Outros/parecido.jpg'").fetchone()
    assert row["capture_date"] == "2019-03-12T22:30:00"
    assert metadata.recompute_captures(conn) == 0  # only missing ones by default
