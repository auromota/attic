from __future__ import annotations

from attic import db, duplicates, folders, hashing, scanner, volumes

from .conftest import write

A = b"a" * 300_000
B = b"b" * 310_000
C = b"c" * 320_000


def build(tmp_path):
    hd = tmp_path / "hd"
    write(hd / "Fotos/2019/Floripa/a.jpg", A)
    write(hd / "Fotos/2019/Floripa/b.jpg", B)
    write(hd / "Fotos/2019/c.jpg", C)
    write(hd / "Backup/Fotos/2019/Floripa/a.jpg", A)
    write(hd / "Backup/Fotos/2019/Floripa/b.jpg", B)
    write(hd / "Backup/Fotos/2019/c.jpg", C)
    write(hd / "Backup/Fotos/2019/vazio.txt", b"")  # empty files do not count
    write(hd / "docs/unique.txt", b"only here")  # unknown content: the HD root is never "covered"

    card = tmp_path / "card"
    write(card / "DCIM/100CANON/a.jpg", A)
    write(card / "DCIM/100CANON/b.jpg", B)

    partial = tmp_path / "pendrive"
    write(partial / "Floripa/a.jpg", A)
    write(partial / "Floripa/b.jpg", B)
    write(partial / "Floripa/new.jpg", b"n" * 330_000)  # not anywhere else

    conn = db.connect(tmp_path / "catalog.db")
    for name, root in (("HD", hd), ("Card", card), ("Pendrive", partial)):
        volume = volumes.register(conn, name, root)
        scanner.scan_volume(conn, volume, root)
    hashing.hash_candidates(conn)
    duplicates.auto_resolve(conn)
    return conn


def reported(conn):
    return {
        (row["volume_name"], row["rel_dir"], row["other_volume_name"], row["other_rel_dir"], row["identical"])
        for row in folders.list_folder_duplicates(conn)
    }


def test_largest_covered_folders_are_reported_once(tmp_path):
    conn = build(tmp_path)
    folders.find_folder_duplicates(conn)
    found = reported(conn)

    # Backup <-> Fotos is one identical pair, listed once (in either direction).
    assert ("HD", "Fotos", "HD", "Backup", 1) in found or ("HD", "Backup", "HD", "Fotos", 1) in found
    assert not {("HD", "Fotos", "HD", "Backup", 1), ("HD", "Backup", "HD", "Fotos", 1)} <= found
    # The whole card is inside the HD, but the HD folder has more (c.jpg is not on the card).
    assert any(v == "Card" and d == "" and ov == "HD" and od.endswith("Floripa") for v, d, ov, od, _ in found)
    # Subfolders of a reported folder are not listed again.
    assert not any(v == "Card" and d.startswith("DCIM") for v, d, *_ in found)
    assert not any(v == "HD" and d.startswith(("Fotos/", "Backup/")) for v, d, *_ in found)
    # A folder with a file that exists nowhere else is never covered.
    assert not any(v == "Pendrive" for v, *_ in found)
    assert not any(v == "HD" and d == "" for v, d, *_ in found)


def test_identical_flag_and_sizes(tmp_path):
    conn = build(tmp_path)
    folders.find_folder_duplicates(conn)
    rows = {(r["volume_name"], r["rel_dir"]): r for r in folders.list_folder_duplicates(conn)}
    card = rows[("Card", "")]
    assert card["identical"] == 1  # HD's Floripa folder has exactly a.jpg and b.jpg
    assert card["file_count"] == 2
    assert card["bytes"] == len(A) + len(B)
    assert folders.summary(conn)["folders"] == len(rows)


def test_prefer_folder_moves_keepers_into_the_kept_folder(tmp_path):
    conn = build(tmp_path)
    hd = volumes.get_by_name(conn, "HD")["id"]

    changed = folders.prefer_folder(conn, keep=(hd, "Backup"), drop=(hd, "Fotos"))
    keepers = {
        row["rel_path"]
        for row in conn.execute(
            "SELECT f.rel_path FROM duplicate_resolutions r JOIN files f ON f.id = r.keeper_file_id"
            " WHERE f.volume_id = ?",
            (hd,),
        )
    }
    assert {"Backup/Fotos/2019/Floripa/a.jpg", "Backup/Fotos/2019/Floripa/b.jpg", "Backup/Fotos/2019/c.jpg"} <= keepers
    assert not any(path.startswith("Fotos/") for path in keepers)
    assert changed >= 1

    # Running it again changes nothing, and the decision shows on the listing.
    assert folders.prefer_folder(conn, keep=(hd, "Backup"), drop=(hd, "Fotos")) == 0
    folders.find_folder_duplicates(conn)
    row = next(r for r in folders.list_folder_duplicates(conn) if r["volume_name"] == "HD")
    assert row["kept"] in {"this", "other"}

    # The decision survives auto_resolve, like any user choice.
    duplicates.auto_resolve(conn)
    group = next(g for g in duplicates.list_groups(conn) if g["size"] == len(C))
    keeper = next(f for f in group["files"] if f["id"] == group["keeper_file_id"])
    assert keeper["rel_path"] == "Backup/Fotos/2019/c.jpg"


def test_helpers():
    assert folders.ancestors((1, "a/b")) == [(1, "a/b"), (1, "a"), (1, "")]
    assert folders.is_inside("a/b", "a") and folders.is_inside("a", "a") and folders.is_inside("x", "")
    assert not folders.is_inside("ab", "a")
