from __future__ import annotations

import sqlite3

import pytest

from attic import db


def test_v1_catalog_is_upgraded_in_place(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(db.SCHEMA)
    old.execute("INSERT INTO schema_info(version) VALUES (1)")
    old.execute("INSERT INTO volumes(name, root_path, registered_at) VALUES ('HD', '/x', 'now')")
    for name, kind in (("a.jpg", "image"), ("b.mp4", "video"), ("c.txt", "document")):
        old.execute(
            "INSERT INTO files(volume_id, rel_path, name, extension, media_kind, size, mtime)"
            " VALUES (1, ?, ?, '', ?, 1, 0)",
            (name, name, kind),
        )
    old.commit()
    old.close()

    conn = db.connect(path)
    assert conn.execute("SELECT version FROM schema_info").fetchone()[0] == db.SCHEMA_VERSION
    status = dict(conn.execute("SELECT name, visual_status FROM files").fetchall())
    assert status == {"a.jpg": "pending", "b.mp4": "pending", "c.txt": "skipped"}
    conn.execute("SELECT * FROM folder_duplicates").fetchall()
    conn.close()

    # Opening again is a no-op.
    db.connect(path).close()


def test_newer_catalog_is_refused(tmp_path):
    path = tmp_path / "new.db"
    db.connect(path).close()
    raw = sqlite3.connect(path)
    raw.execute("UPDATE schema_info SET version = 999")
    raw.commit()
    raw.close()
    with pytest.raises(RuntimeError):
        db.connect(path)
