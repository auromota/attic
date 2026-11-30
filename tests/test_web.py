from __future__ import annotations

from fastapi.testclient import TestClient

from attic import duplicates, hashing, scanner
from attic.web.app import create_app


def test_dashboard_and_duplicate_review(conn, volume, drive, tmp_path):
    scanner.scan_volume(conn, volume, drive)
    hashing.hash_candidates(conn)
    client = TestClient(create_app(tmp_path / "catalog.db"))

    page = client.get("/")
    assert page.status_code == 200
    assert "Test drive" in page.text
    assert "connected" in page.text

    page = client.get("/duplicates")
    assert page.status_code == 200
    assert "Viagem Floripa 2019" in page.text

    group = next(g for g in duplicates.list_groups(conn) if g["copies"] == 3)
    other = next(f for f in group["files"] if f["id"] != group["keeper_file_id"])
    response = client.post(
        f"/duplicates/{group['full_hash']}/keeper",
        data={"file_id": other["id"], "back": "/duplicates"},
        follow_redirects=False,
    )
    assert response.status_code == 303

    group = next(g for g in duplicates.list_groups(conn) if g["copies"] == 3)
    assert group["keeper_file_id"] == other["id"]


def test_rejects_keeper_outside_group(conn, volume, drive, tmp_path):
    scanner.scan_volume(conn, volume, drive)
    hashing.hash_candidates(conn)
    client = TestClient(create_app(tmp_path / "catalog.db"))
    group = duplicates.list_groups(conn)[0]
    response = client.post(f"/duplicates/{group['full_hash']}/keeper", data={"file_id": 999999})
    assert response.status_code == 400


def test_thumbnails_similar_and_folder_screens(tmp_path):
    from PIL import Image

    from attic import db, folders, similar, visual, volumes

    from .conftest import write
    from .images import save, scene

    root = tmp_path / "drive"
    save(scene(1), root / "Fotos/Floripa/IMG_0001.jpg", quality=92)
    save(scene(1).resize((600, 400)), root / "WhatsApp/IMG-WA0001.jpg", quality=55)
    write(root / "Fotos/Floripa/notes.txt", b"n" * 200_000)
    write(root / "Backup/Floripa/IMG_0001.jpg", (root / "Fotos/Floripa/IMG_0001.jpg").read_bytes())
    write(root / "Backup/Floripa/notes.txt", b"n" * 200_000)

    db_path = tmp_path / "catalog.db"
    conn = db.connect(db_path)
    volume = volumes.register(conn, "Drive", root)
    scanner.scan_volume(conn, volume, root)
    hashing.hash_candidates(conn)
    duplicates.auto_resolve(conn)
    visual.process_pending(conn, tmp_path / "thumbs")
    similar.find_similar(conn)
    folders.find_folder_duplicates(conn)
    client = TestClient(create_app(db_path))

    file_id = conn.execute("SELECT id FROM files WHERE rel_path = 'Fotos/Floripa/IMG_0001.jpg'").fetchone()[0]
    response = client.get(f"/thumbs/{file_id}")
    assert response.status_code == 200 and response.headers["content-type"] == "image/jpeg"
    assert client.get("/thumbs/999999").status_code == 404

    page = client.get("/duplicates")
    assert f'src="/thumbs/{file_id}"' in page.text

    page = client.get("/similar")
    assert page.status_code == 200 and "IMG-WA0001.jpg" in page.text
    group = similar.list_groups(conn)[0]
    response = client.post(f"/similar/{group['group_id']}", data={"action": "suggested"}, follow_redirects=False)
    assert response.status_code == 303
    assert similar.get_group(conn, group["group_id"])["decided"]
    assert "Nothing left to review" in client.get("/similar").text
    response = client.post(f"/similar/{group['group_id']}", data={"action": "selected"})
    assert response.status_code == 400  # nothing checked

    page = client.get("/folders")
    assert page.status_code == 200 and "Backup" in page.text
    row = folders.list_folder_duplicates(conn)[0]
    response = client.post(f"/folders/{row['id']}/prefer", data={"keep": "other"}, follow_redirects=False)
    assert response.status_code == 303
    assert folders.list_folder_duplicates(conn)[0]["kept"] == "other"
    conn.close()
