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
