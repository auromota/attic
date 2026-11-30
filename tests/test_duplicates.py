from __future__ import annotations

from attic import duplicates, hashing, scanner


def prepare(conn, volume, drive):
    scanner.scan_volume(conn, volume, drive)
    hashing.hash_candidates(conn)


def rows_by_path(conn):
    return {row["rel_path"]: row for row in conn.execute("SELECT * FROM files")}


def test_hash_funnel_only_reads_what_it_must(conn, volume, drive):
    prepare(conn, volume, drive)
    rows = rows_by_path(conn)

    # Unique size: never touched.
    assert rows["docs/unique.txt"]["partial_hash"] is None
    # Empty files are not duplicates worth tracking.
    assert rows["docs/empty1.txt"]["partial_hash"] is None
    # Small files: partial hash is a full read, so the full hash comes for free.
    assert rows["docs/a.txt"]["full_hash"] == rows["docs/copy of a.txt"]["full_hash"]
    # Same size, same head and tail, different middle: only the full hash tells them apart.
    original = rows["Fotos/Viagem Floripa 2019/IMG_0001.jpg"]
    tricky = rows["Outros/parecido.jpg"]
    assert original["partial_hash"] == tricky["partial_hash"]
    assert original["full_hash"] != tricky["full_hash"]


def test_summary_counts_reclaimable_space(conn, volume, drive):
    prepare(conn, volume, drive)
    summary = duplicates.summary(conn)
    big = rows_by_path(conn)["backup/IMG_0001.jpg"]["size"]
    assert summary.groups == 2
    assert summary.redundant_files == 3
    assert summary.redundant_bytes == 2 * big + 5


def test_keeper_prefers_descriptive_folder_over_generic_ones(conn, volume, drive):
    prepare(conn, volume, drive)
    duplicates.auto_resolve(conn)
    group = next(g for g in duplicates.list_groups(conn) if g["copies"] == 3)
    keeper = next(f for f in group["files"] if f["id"] == group["keeper_file_id"])
    assert keeper["rel_path"] == "Fotos/Viagem Floripa 2019/IMG_0001.jpg"


def test_keeper_prefers_richer_metadata(conn, volume, drive):
    prepare(conn, volume, drive)
    conn.execute(
        "UPDATE files SET capture_date = '2019-03-12T10:00:00', camera_model = 'X-T3' WHERE rel_path = 'backup/IMG_0001.jpg'"
    )
    conn.commit()
    duplicates.auto_resolve(conn)
    group = next(g for g in duplicates.list_groups(conn) if g["copies"] == 3)
    keeper = next(f for f in group["files"] if f["id"] == group["keeper_file_id"])
    assert keeper["rel_path"] == "backup/IMG_0001.jpg"


def test_user_choice_survives_auto_resolve(conn, volume, drive):
    prepare(conn, volume, drive)
    duplicates.auto_resolve(conn)
    group = next(g for g in duplicates.list_groups(conn) if g["copies"] == 3)
    other = next(f for f in group["files"] if f["id"] != group["keeper_file_id"])

    duplicates.set_keeper(conn, group["full_hash"], other["id"])
    duplicates.auto_resolve(conn)

    group = next(g for g in duplicates.list_groups(conn) if g["copies"] == 3)
    assert group["keeper_file_id"] == other["id"]
    assert group["decided_by"] == "user"


def test_path_score_examples():
    assert duplicates.path_score("Fotos/Viagem Floripa 2019/IMG_0001.jpg") > duplicates.path_score(
        "Nova pasta (2)/IMG_0001 (1).jpg"
    )
    assert duplicates.path_score("DCIM/100APPLE/IMG_1.jpg") > duplicates.path_score("backup/IMG_1.jpg")
