from __future__ import annotations

import os

from attic import scanner

from .conftest import write


def file_rows(conn):
    return {row["rel_path"]: row for row in conn.execute("SELECT * FROM files")}


def test_scan_records_files_and_skips_system_items(conn, volume, drive):
    stats = scanner.scan_volume(conn, volume, drive)
    rows = file_rows(conn)

    assert stats.files_seen == 9
    assert "Fotos/Viagem Floripa 2019/IMG_0001.jpg" in rows
    assert not any(path.startswith("$RECYCLE.BIN") for path in rows)
    assert "Fotos/Thumbs.db" not in rows
    assert rows["docs/a.txt"]["media_kind"] == "document"
    assert rows["docs/a.txt"]["metadata_status"] == "skipped"
    assert rows["Outros/parecido.jpg"]["metadata_status"] == "pending"


def test_scan_never_writes_to_the_drive(conn, volume, drive):
    before = {p: p.stat().st_mtime for p in drive.rglob("*")}
    scanner.scan_volume(conn, volume, drive)
    after = {p: p.stat().st_mtime for p in drive.rglob("*")}
    assert before == after


def test_rescan_keeps_hashes_of_unchanged_files_and_resets_changed_ones(conn, volume, drive):
    scanner.scan_volume(conn, volume, drive)
    conn.execute("UPDATE files SET partial_hash = 'p', full_hash = 'f'")
    conn.commit()

    write(drive / "docs" / "a.txt", b"changed content")
    os.utime(drive / "docs" / "a.txt", (1_700_000_000, 1_700_000_000))
    scanner.scan_volume(conn, volume, drive)
    rows = file_rows(conn)

    assert rows["docs/unique.txt"]["full_hash"] == "f"
    assert rows["docs/a.txt"]["full_hash"] is None
    assert rows["docs/a.txt"]["partial_hash"] is None


def test_files_gone_from_the_drive_are_marked_missing(conn, volume, drive):
    scanner.scan_volume(conn, volume, drive)
    (drive / "docs" / "unique.txt").unlink()
    scanner.scan_volume(conn, volume, drive)
    rows = file_rows(conn)
    assert rows["docs/unique.txt"]["missing"] == 1
    assert rows["docs/a.txt"]["missing"] == 0


def test_scan_status_is_recorded(conn, volume, drive):
    scanner.scan_volume(conn, volume, drive)
    scan = conn.execute("SELECT * FROM scans").fetchone()
    assert scan["status"] == "finished"
    assert scan["files_seen"] == 9


class _FakeStat:
    def __init__(self, attributes):
        self.st_file_attributes = attributes


class _FakeEntry:
    def __init__(self, attributes):
        self._stat = _FakeStat(attributes)

    def stat(self, follow_symlinks=True):
        return self._stat


def test_reparse_point_detection():
    import stat

    assert scanner._is_reparse_dir(_FakeEntry(stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY))
    assert not scanner._is_reparse_dir(_FakeEntry(stat.FILE_ATTRIBUTE_DIRECTORY))


def test_junction_folders_are_not_followed(conn, volume, drive, monkeypatch):
    # Simulates an old Windows drive where "Documents and Settings" is a junction.
    write(drive / "Documents and Settings" / "Fulano" / "foto.jpg", b"x")
    monkeypatch.setattr(scanner, "_is_reparse_dir", lambda entry: entry.name == "Documents and Settings")
    stats = scanner.scan_volume(conn, volume, drive)
    rows = file_rows(conn)
    assert not any(path.startswith("Documents and Settings") for path in rows)
    assert stats.skipped_links == 1
    assert stats.files_seen == 9
