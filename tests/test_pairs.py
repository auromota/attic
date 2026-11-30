from __future__ import annotations

from attic import db, pairs, scanner, volumes

from .conftest import write


def set_date(conn, rel_path, date):
    conn.execute("UPDATE files SET capture_date = ? WHERE rel_path = ?", (date, rel_path))


def test_raw_and_jpeg_of_the_same_shot_are_paired(tmp_path):
    root = tmp_path / "card"
    write(root / "DCIM/100NIKON/DSC_0001.NEF", b"raw1")
    write(root / "DCIM/100NIKON/DSC_0001.JPG", b"jpg1")
    write(root / "DCIM/100NIKON/DSC_0002.NEF", b"raw2")  # no date: same-folder rule
    write(root / "DCIM/100NIKON/DSC_0002.JPG", b"jpg2")
    write(root / "RAW/DSC_0003.NEF", b"raw3")  # different folders, same date
    write(root / "JPG/DSC_0003.jpg", b"jpg3")
    write(root / "Old/DSC_0004.NEF", b"raw4")  # counter reset: same name, different dates
    write(root / "Old/DSC_0004.JPG", b"jpg4")
    write(root / "Other/DSC_0005.NEF", b"raw5")  # no companion

    conn = db.connect(tmp_path / "catalog.db")
    volume = volumes.register(conn, "Card", root)
    scanner.scan_volume(conn, volume, root)
    set_date(conn, "DCIM/100NIKON/DSC_0001.NEF", "2020-01-01T10:00:00")
    set_date(conn, "DCIM/100NIKON/DSC_0001.JPG", "2020-01-01T10:00:00")
    set_date(conn, "RAW/DSC_0003.NEF", "2020-02-02T12:00:00")
    set_date(conn, "JPG/DSC_0003.jpg", "2020-02-02T12:00:00")
    set_date(conn, "Old/DSC_0004.NEF", "2015-05-05T09:00:00")
    set_date(conn, "Old/DSC_0004.JPG", "2021-06-06T09:00:00")
    conn.commit()

    assert pairs.find_pairs(conn) == 3
    found = {
        (row["raw"], row["jpeg"], row["matched_by"])
        for row in conn.execute(
            "SELECT r.name AS raw, j.name AS jpeg, p.matched_by FROM raw_jpeg_pairs p"
            " JOIN files r ON r.id = p.raw_file_id JOIN files j ON j.id = p.jpeg_file_id"
        )
    }
    assert found == {
        ("DSC_0001.NEF", "DSC_0001.JPG", "capture_date"),
        ("DSC_0002.NEF", "DSC_0002.JPG", "same_folder"),
        ("DSC_0003.NEF", "DSC_0003.jpg", "capture_date"),
    }
    assert pairs.summary(conn) == {"pairs": 3, "paired_raws": 3, "raws_without_jpeg": 2}

    raw_id = conn.execute("SELECT id FROM files WHERE name = 'DSC_0001.NEF'").fetchone()[0]
    jpeg_id = conn.execute("SELECT id FROM files WHERE name = 'DSC_0001.JPG'").fetchone()[0]
    assert pairs.companions_of(conn, raw_id) == [jpeg_id]
    assert pairs.companions_of(conn, jpeg_id) == [raw_id]

    # Recomputing replaces the table instead of piling up rows.
    assert pairs.find_pairs(conn) == 3
    conn.close()
