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


def test_plan_events_and_dates_screens(tmp_path):
    from datetime import datetime, timedelta

    from attic import dates, db, events, plan, volumes

    from .conftest import write

    root = tmp_path / "drive"
    write(root / "Faculdade/Calculo/lista1.pdf", b"lista")
    write(root / "WhatsApp Images/IMG-20190312-WA0001.jpg", b"wa")
    for i in range(6):
        write(root / f"DCIM/IMG_{i:04d}.JPG", bytes([i]) * (10 + i))
    db_path = tmp_path / "catalog.db"
    conn = db.connect(db_path)
    volume = volumes.register(conn, "Drive", root)
    scanner.scan_volume(conn, volume, root)
    base = datetime(2019, 9, 1, 12)
    for i in range(6):
        conn.execute(
            "UPDATE files SET camera_model = 'X', capture_date = ?, gps_lat = ?, gps_lon = ? WHERE name = ?",
            ((base + timedelta(days=i)).isoformat(), -27.59 if i == 5 else -23.55, -48.55 if i == 5 else -46.63,
             f"IMG_{i:04d}.JPG"),
        )
    conn.commit()
    plan.build(conn)
    client = TestClient(create_app(db_path))

    page = client.get("/plan")
    assert page.status_code == 200 and "Galeria Pessoal" in page.text
    page = client.get("/plan?area=Estudos")
    assert "Estudos/Faculdade/Calculo" in page.text
    response = client.post("/plan/batch", data={"volume_id": volume["id"], "source_dir": "Faculdade/Calculo",
                                                "target_dir": "Estudos/Faculdade/Calculo", "action": "confirm"},
                           follow_redirects=False)
    assert response.status_code == 303
    assert {r["area"]: r for r in plan.area_summary(conn)}["Estudos"]["confirmed"] == 1
    assert client.post("/plan/area", data={"area": "Galeria Pessoal"}, follow_redirects=False).status_code == 303
    assert {r["area"]: r for r in plan.area_summary(conn)}["Galeria Pessoal"]["proposed"] == 0

    page = client.get("/dates")
    assert page.status_code == 200 and "2019-03-12" in page.text
    batch = dates.list_batches(conn)[0]
    response = client.post("/dates/batch", data={"volume_id": volume["id"], "folder": batch["folder"], "day": batch["day"],
                                                 "source": batch["source"], "action": "confirm_as_is",
                                                 "new_value": "ignored"}, follow_redirects=False)
    assert response.status_code == 303 and dates.summary(conn)["confirmed"] == 1
    assert client.post("/dates/batch", data={"volume_id": 1, "folder": "", "day": "x", "source": "filename",
                                             "action": "confirm", "new_value": "2019-13"}).status_code == 400

    page = client.get("/events")
    assert page.status_code == 200
    suggested = events.list_events(conn)
    assert suggested, "the day in Floripa should be suggested as a trip"
    event_id = suggested[0]["id"]
    assert client.post(f"/events/{event_id}", data={"action": "confirm", "name": ""}).status_code == 400
    response = client.post(f"/events/{event_id}", data={"action": "confirm", "name": "Floripa"}, follow_redirects=False)
    assert response.status_code == 303
    assert "2019-09-06 - Floripa" in client.get("/events?status=confirmed").text
    conn.close()


def test_video_and_sync_screens(tmp_path):
    from attic import consolidate, db, encode, plan, settings, video, volumes

    from .conftest import write
    from .videos import make_video, needs_ffmpeg  # noqa: F401

    root = tmp_path / "drive"
    write(root / "DCIM/MVI_0001.MP4", b"v" * 5000)
    write(root / "Faculdade/lista.pdf", b"l" * 100)
    write(root / "Downloads/setup.exe", b"e" * 10)
    db_path = tmp_path / "catalog.db"
    conn = db.connect(db_path)
    volume = volumes.register(conn, "Drive", root)
    scanner.scan_volume(conn, volume, root)
    conn.execute("UPDATE files SET camera_model = 'X', capture_date = '2019-03-12T10:00:00', probe_status = 'done',"
                 " video_codec = 'h264', width = 1920, height = 1080, duration_seconds = 60, frame_rate = 30,"
                 " bit_depth = 8 WHERE name = 'MVI_0001.MP4'")
    conn.commit()
    plan.build(conn)
    client = TestClient(create_app(db_path))

    page = client.get("/video")
    assert page.status_code == 200 and "Galeria Pessoal/2019/03 - Março/2019-03-12" in page.text
    folder = video.candidates(conn)[0]["target_dir"]
    assert client.post("/video/mark", data={"path": folder, "mark": "compress"}, follow_redirects=False).status_code == 303
    assert video.candidates(conn)[0]["mark"] == "compress"
    assert client.post("/video/mark", data={"path": folder, "mark": "maybe"}).status_code == 400

    # A finished encode shows up for review with its before/after frames.
    work = settings.work_dir(conn, db_path)
    output = write(work / "encoded" / "1.mp4", b"av1")
    job_id = conn.execute(
        "INSERT INTO encode_jobs(file_id, preset, status, output_path, output_size, metadata_restored, created_at)"
        " VALUES (1, 'svt-crf35', 'done', ?, 3, 1, 'now')", (str(output),)).lastrowid
    conn.commit()
    original, av1 = encode.compare_frames(work, job_id)
    write(original, b"jpg")
    write(av1, b"jpg")
    assert "Approve (use AV1)" in client.get("/video").text
    assert client.get(f"/compare/{job_id}/av1").status_code == 200
    assert client.get(f"/compare/{job_id}/other").status_code == 404
    client.post(f"/video/jobs/{job_id}", data={"action": "approve"})
    assert encode.summary(conn)["approved"] == 1

    page = client.get("/sync")
    assert page.status_code == 200 and "not set" in page.text
    response = client.get("/discards.csv")
    assert response.status_code == 200 and "setup.exe" in response.text and "av1_original" in response.text

    sync = tmp_path / "Sync"
    sync.mkdir()
    plan.confirm_area(conn, "Galeria Pessoal")
    batch = consolidate.plan_batch(conn, 10**9)
    consolidate.copy_batch(conn, batch, sync)
    assert "Sync finished uploading" in client.get("/sync").text
    client.post(f"/sync/batches/{batch}", data={"action": "uploaded"})
    assert consolidate.list_batches(conn)[0]["status"] == "uploaded"
    assert client.post(f"/sync/batches/{batch}", data={"action": "undo"}).status_code == 400
    conn.close()
