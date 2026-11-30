from __future__ import annotations

import csv
import hashlib
import os

import pytest

from attic import consolidate, db, dates, events, plan, scanner, volumes

from .conftest import write


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def setup(tmp_path):
    hd = tmp_path / "hd"
    write(hd / "DCIM/2019/IMG_0001.JPG", b"a" * 3000, mtime=1_552_000_000)
    write(hd / "DCIM/2019/IMG_0002.JPG", b"b" * 3000)
    write(hd / "DCIM/2020/IMG_0003.JPG", b"c" * 3000)
    write(hd / "Faculdade/lista.pdf", b"d" * 1000)
    write(hd / "Diversos/coisa.txt", b"e" * 500)          # triage: goes up even unconfirmed
    write(hd / "Downloads/setup.exe", b"f" * 800)          # discard: never copied
    write(hd / "Backup/IMG_0001.JPG", b"a" * 3000)          # exact duplicate: never copied
    conn = db.connect(tmp_path / "catalog.db")
    volume = volumes.register(conn, "HD Azul", hd)
    scanner.scan_volume(conn, volume, hd)
    from attic import hashing
    hashing.hash_candidates(conn)
    for name, when in (("IMG_0001.JPG", "2019-03-12T10:00:00"), ("IMG_0002.JPG", "2019-03-13T10:00:00"),
                       ("IMG_0003.JPG", "2020-01-02T10:00:00")):
        conn.execute("UPDATE files SET camera_model = 'X', capture_date = ? WHERE name = ?", (when, name))
    conn.commit()
    plan.build(conn)
    plan.confirm_area(conn, "Galeria Pessoal")
    plan.confirm_area(conn, "Estudos", "medium")
    sync = tmp_path / "Sync"
    sync.mkdir()
    yield conn, hd, sync, tmp_path / "work"
    conn.close()


def test_what_goes_to_sync(setup):
    conn, hd, sync, work = setup
    planned = {item["dest"] for item in consolidate.planned_items(conn).values()}
    assert planned == {
        "Galeria Pessoal/2019/03 - Março/2019-03-12/IMG_0001.JPG",
        "Galeria Pessoal/2019/03 - Março/2019-03-13/IMG_0002.JPG",
        "Galeria Pessoal/2020/01 - Janeiro/2020-01-02/IMG_0003.JPG",
        "Estudos/Faculdade/lista.pdf",
        "_Triagem/HD Azul/Diversos/coisa.txt",
    }


def test_batches_copy_verify_and_upload_gate(setup):
    conn, hd, sync, work = setup
    before = {p: (p.stat().st_mtime, sha(p)) for p in hd.rglob("*") if p.is_file()}

    first = consolidate.plan_batch(conn, max_bytes=7000)
    batch = consolidate.list_batches(conn)[0]
    # 2019 fits, 2020 does not; the small Estudos folder still fits after it.
    assert batch["units"] == ["Galeria Pessoal/2019", "Estudos/Faculdade"] and batch["files"] == 3
    with pytest.raises(ValueError):
        consolidate.plan_batch(conn, max_bytes=7000)  # previous batch not uploaded yet

    stats = consolidate.copy_batch(conn, first, sync)
    assert (stats.copied, stats.failed) == (3, 0)
    copied = sync / "Galeria Pessoal/2019/03 - Março/2019-03-12/IMG_0001.JPG"
    assert copied.read_bytes() == b"a" * 3000
    assert copied.stat().st_mtime == 1_552_000_000  # file date kept
    assert not list((sync.parent / consolidate.STAGING_NAME).glob("*"))  # nothing left in staging
    assert {p: (p.stat().st_mtime, sha(p)) for p in hd.rglob("*") if p.is_file()} == before  # source untouched

    log = conn.execute("SELECT * FROM move_log WHERE action = 'copy'").fetchall()
    assert len(log) == 3 and all(row["sha256"] for row in log)
    assert consolidate.list_batches(conn)[0]["status"] == "copied"
    with pytest.raises(ValueError):
        consolidate.copy_batch(conn, first, sync)

    consolidate.mark_uploaded(conn, first)
    second = consolidate.plan_batch(conn, max_bytes=10_000_000)
    consolidate.copy_batch(conn, second, sync)
    consolidate.mark_uploaded(conn, second)
    assert consolidate.plan_batch(conn, max_bytes=10_000_000) is None  # everything is there
    assert not (sync / "_Para Apagar").exists()

    report = {row["name"]: row for row in consolidate.drive_report(conn)}["HD Azul"]
    assert report["can_retire"] and report["uploaded"] == report["planned"] == 5


def test_existing_different_file_is_never_overwritten(setup):
    conn, hd, sync, work = setup
    batch = consolidate.plan_batch(conn, max_bytes=10_000_000)
    clash = sync / "Estudos/Faculdade/lista.pdf"
    write(clash, b"something else")
    stats = consolidate.copy_batch(conn, batch, sync)
    assert stats.failed == 1 and clash.read_bytes() == b"something else"
    assert consolidate.list_batches(conn)[0]["status"] == "copying"
    clash.unlink()  # the user sorted it out
    stats = consolidate.copy_batch(conn, batch, sync)
    assert stats.copied == 1 and consolidate.list_batches(conn)[0]["status"] == "copied"


def test_offline_drive_is_skipped_and_reported(setup, monkeypatch):
    conn, hd, sync, work = setup
    batch = consolidate.plan_batch(conn, max_bytes=10_000_000)
    monkeypatch.setattr(consolidate.volumes, "locate", lambda row: None)
    stats = consolidate.copy_batch(conn, batch, sync)
    assert stats.skipped_disconnected == 5 and stats.offline_volumes == {"HD Azul"}


def test_not_enough_space(setup, monkeypatch):
    conn, hd, sync, work = setup
    batch = consolidate.plan_batch(conn, max_bytes=10_000_000)
    monkeypatch.setattr(consolidate.shutil, "disk_usage", lambda path: type("U", (), {"free": 10})())
    with pytest.raises(OSError):
        consolidate.copy_batch(conn, batch, sync)


def test_undo_moves_copies_out_without_deleting(setup):
    conn, hd, sync, work = setup
    batch = consolidate.plan_batch(conn, max_bytes=10_000_000)
    consolidate.copy_batch(conn, batch, sync)
    assert consolidate.undo_batch(conn, batch, sync, work) == 5
    assert not any(p.is_file() for p in sync.rglob("*"))
    assert (work / f"undo/batch-{batch}/Estudos/Faculdade/lista.pdf").read_bytes() == b"d" * 1000
    # Undone files are planned again.
    assert consolidate.pending_summary(conn)["files"] == 5


def test_relocate_follows_plan_changes(setup):
    conn, hd, sync, work = setup
    batch = consolidate.plan_batch(conn, max_bytes=10_000_000)
    consolidate.copy_batch(conn, batch, sync)

    # The user names an event covering March 12-13: the copies move inside Sync.
    conn.execute(
        "INSERT INTO events(kind, start_at, end_at, start_day, end_day, item_count, name, status, created_at)"
        " VALUES ('trip', '2019-03-12T00:00:00', '2019-03-13T23:59:59', '2019-03-12', '2019-03-13', 2, 'Praia', 'confirmed', 'now')"
    )
    conn.commit()
    plan.build(conn)
    plan.confirm_area(conn, "Galeria Pessoal")
    # And the triage file turns out to be junk.
    conn.execute("UPDATE proposals SET area = '_Para Apagar', target_dir = '_Para Apagar/x'"
                 " WHERE file_id = (SELECT id FROM files WHERE name = 'coisa.txt')")
    conn.commit()

    result = consolidate.relocate(conn, sync, work)
    assert result == {"moved": 2, "removed": 1}
    assert (sync / "Galeria Pessoal/2019/03 - Março/2019-03-12 a 13 - Praia/IMG_0001.JPG").is_file()
    assert not (sync / "_Triagem/HD Azul/Diversos/coisa.txt").exists()
    assert (work / "removed-from-sync/_Triagem/HD Azul/Diversos/coisa.txt").is_file()
    assert consolidate.relocate(conn, sync, work) == {"moved": 0, "removed": 0}


def test_discard_list(setup, tmp_path):
    conn, hd, sync, work = setup
    path = tmp_path / "discards.csv"
    count = consolidate.write_discard_list(conn, path)
    with open(path, encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    assert count == len(rows) == 2
    reasons = {row["path"]: row["reason"] for row in rows}
    assert reasons["Downloads/setup.exe"] == "junk"
    assert "duplicate" in reasons.values()


def test_approved_av1_version_replaces_the_original(setup, tmp_path):
    conn, hd, sync, work = setup
    write(hd / "DCIM/2019/MVI_0001.MOV", b"original 4k" * 1000)
    volume = volumes.get_by_name(conn, "HD Azul")
    scanner.scan_volume(conn, volume, hd)
    conn.execute("UPDATE files SET media_kind = 'video', camera_model = 'X', capture_date = '2019-03-12T11:00:00'"
                 " WHERE name = 'MVI_0001.MOV'")
    file_id = conn.execute("SELECT id FROM files WHERE name = 'MVI_0001.MOV'").fetchone()[0]
    av1 = write(work / "encoded" / f"{file_id}.mp4", b"small av1", mtime=1_552_000_000)
    conn.execute("INSERT INTO encode_jobs(file_id, preset, status, output_path, output_size, created_at)"
                 " VALUES (?, 'svt-crf35', 'approved', ?, ?, 'now')", (file_id, str(av1), av1.stat().st_size))
    conn.commit()
    plan.build(conn)
    plan.confirm_area(conn, "Galeria Pessoal")

    batch = consolidate.plan_batch(conn, max_bytes=10_000_000)
    consolidate.copy_batch(conn, batch, sync)
    copied = sync / "Galeria Pessoal/2019/03 - Março/2019-03-12/MVI_0001.mp4"
    assert copied.read_bytes() == b"small av1"
    assert not (sync / "Galeria Pessoal/2019/03 - Março/2019-03-12/MVI_0001.MOV").exists()
    rows = {row["rel_path"]: row["reason"] for row in consolidate.discard_rows(conn)}
    assert rows["DCIM/2019/MVI_0001.MOV"] == "av1_original"
