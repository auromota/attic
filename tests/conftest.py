from __future__ import annotations

import os
from pathlib import Path

import pytest

from attic import config, db, volumes


def write(path: Path, data: bytes, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(tmp_path / "catalog.db")
    yield connection
    connection.close()


@pytest.fixture
def drive(tmp_path) -> Path:
    """A fake drive with duplicates, near misses and junk that must be skipped."""
    root = tmp_path / "drive"
    big = os.urandom(3 * config.PARTIAL_HASH_CHUNK)
    write(root / "Fotos" / "Viagem Floripa 2019" / "IMG_0001.jpg", big, mtime=1_550_000_000)
    write(root / "Nova pasta (2)" / "IMG_0001 (1).jpg", big, mtime=1_560_000_000)
    write(root / "backup" / "IMG_0001.jpg", big, mtime=1_570_000_000)

    # Same size and same head/tail as `big`, different middle: partial collides, full does not.
    tricky = bytearray(big)
    tricky[len(big) // 2] ^= 0xFF
    write(root / "Outros" / "parecido.jpg", bytes(tricky))

    write(root / "docs" / "a.txt", b"hello")
    write(root / "docs" / "copy of a.txt", b"hello")
    write(root / "docs" / "unique.txt", b"only one of these")
    write(root / "docs" / "empty1.txt", b"")
    write(root / "docs" / "empty2.txt", b"")

    write(root / "$RECYCLE.BIN" / "trash.jpg", big)
    write(root / "Fotos" / "Thumbs.db", b"junk")
    return root


@pytest.fixture
def volume(conn, drive):
    return volumes.register(conn, "Test drive", drive)
