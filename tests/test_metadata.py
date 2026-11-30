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
