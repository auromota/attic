from __future__ import annotations

from datetime import datetime

import pytest

from attic import dates, db, scanner, volumes

from .conftest import write


@pytest.mark.parametrize(
    "name, value",
    [
        ("IMG_20190312_101500.jpg", "2019-03-12T10:15:00"),
        ("IMG-20190312-WA0001.jpg", "2019-03-12"),
        ("WhatsApp Image 2019-03-12 at 10.15.00.jpeg", "2019-03-12T10:15:00"),
        ("Screenshot_20190312-101500_WhatsApp.jpg", "2019-03-12T10:15:00"),
        ("PXL_20210704_183012345.jpg", "2021-07-04T18:30:12"),
        ("VID_20190312_220000.mp4", "2019-03-12T22:00:00"),
        ("2019-03-12 10.15.00.jpg", "2019-03-12T10:15:00"),
        ("foto 12-03-2019.jpg", "2019-03-12"),
    ],
)
def test_dates_in_file_names(name, value):
    guess = dates.from_name(name)
    assert guess is not None and guess.value == value and guess.confidence == "high"


def test_names_without_a_real_date():
    assert dates.from_name("IMG_0001.jpg") is None
    assert dates.from_name("DSC_20191399.jpg") is None  # month 13
    assert dates.from_name("scan 1850-01-01.jpg") is None  # outside the plausible range


def test_unix_timestamps_in_names():
    guess = dates.from_name("FB_IMG_1552400000000.jpg")
    assert guess.value.startswith(datetime.fromtimestamp(1552400000).date().isoformat())
    assert guess.confidence == "medium"


@pytest.mark.parametrize(
    "folder, value, confidence",
    [
        ("Fotos/2019-03-12 Praia", "2019-03-12", "high"),
        ("Fotos/12.03.2019", "2019-03-12", "high"),
        ("Fotos/2019/03", "2019-03", "medium"),
        ("Galeria/2019/03 - Março", "2019-03", "medium"),
        ("Fotos/Março de 2019", "2019-03", "medium"),
        ("Fotos/Natal 2018", "2018", "low"),
        ("Fotos/Diversas", None, None),
    ],
)
def test_dates_in_folder_names(folder, value, confidence):
    guess = dates.from_folder(folder)
    assert (guess.value if guess else None) == value
    assert (guess.confidence if guess else None) == confidence


def test_sequence_numbering():
    dated = {"IMG_0011.JPG": "2019-03-12T10:00:00", "IMG_0013.JPG": "2019-03-12T11:00:00", "DSC_0012.JPG": "2001-01-01"}
    guess = dates.from_sequence("IMG_0012.JPG", dated)
    assert (guess.value, guess.confidence) == ("2019-03-12", "high")
    guess = dates.from_sequence("IMG_0015.JPG", dated)
    assert (guess.value, guess.confidence) == ("2019-03-12", "medium")
    assert dates.from_sequence("IMG_0500.JPG", dated) is None  # too far from any dated neighbor


def test_neighbors_only_when_close_together():
    assert dates.from_neighbors(["2019-03-12T10:00:00", "2019-03-13T10:00:00", "2019-03-14"]).value == "2019-03-13"
    assert dates.from_neighbors(["2019-03-12", "2019-05-01"]) is None


def test_infer_falls_back_to_folder_then_mtime():
    mtime = datetime(2019, 3, 20, 12).timestamp()
    assert dates.infer("scan.jpg", "Fotos/2019/03", mtime, {}).value == "2019-03-20"  # folder month + file date
    assert dates.infer("scan.jpg", "Fotos/2018", mtime, {}).value == "2018"  # mtime disagrees: keep the year
    guess = dates.infer("scan.jpg", "Diversas", mtime, {})
    assert (guess.source, guess.confidence) == ("mtime", "low")


def test_infer_missing_and_batch_confirmation(tmp_path):
    root = tmp_path / "drive"
    write(root / "Recebidas/IMG-20190312-WA0001.jpg", b"1")
    write(root / "Recebidas/IMG-20190312-WA0002.jpg", b"22")
    write(root / "Recebidas/IMG-20190401-WA0003.jpg", b"333")
    write(root / "Camera/IMG_0001.jpg", b"4444")
    conn = db.connect(tmp_path / "catalog.db")
    volume = volumes.register(conn, "Drive", root)
    scanner.scan_volume(conn, volume, root)
    conn.execute("UPDATE files SET capture_date = '2020-01-01T10:00:00' WHERE name = 'IMG_0001.jpg'")
    conn.commit()

    assert dates.infer_missing(conn) == 3
    batches = dates.list_batches(conn)
    assert [(b["folder"], b["day"], b["files"]) for b in batches] == [
        ("Recebidas", "2019-03-12", 2),
        ("Recebidas", "2019-04-01", 1),
    ]
    assert len(batches[0]["samples"]) == 2

    assert dates.decide_batch(conn, volume["id"], "Recebidas", "2019-03-12", "filename", accept=True) == 2
    assert dates.decide_batch(conn, volume["id"], "Recebidas", "2019-04-01", "filename", accept=True, new_value="2019-04") == 1
    assert dates.summary(conn) == {"suggested": 0, "confirmed": 3, "rejected": 0}
    row = conn.execute(
        "SELECT d.value, d.precision FROM date_inferences d JOIN files f ON f.id = d.file_id WHERE f.name LIKE '%WA0003%'"
    ).fetchone()
    assert (row["value"], row["precision"]) == ("2019-04", "month")

    # Re-running keeps decisions.
    dates.infer_missing(conn)
    assert dates.summary(conn)["confirmed"] == 3
    with pytest.raises(ValueError):
        dates.decide_batch(conn, volume["id"], "Recebidas", "2019-03-12", "filename", True, new_value="2019-13-01")
    conn.close()
