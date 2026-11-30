from __future__ import annotations

import shutil
import subprocess

import pytest
from PIL import Image

from attic import config, db, scanner, visual, volumes

from .images import save, scene


def test_phash_matches_resized_and_recompressed_copies(tmp_path):
    original = scene(1)
    save(original, tmp_path / "small.jpg", quality=60)
    small = Image.open(tmp_path / "small.jpg").resize((400, 267))
    other = scene(2)

    h_original = visual.phash_bits(original)
    assert visual.distance(h_original, visual.phash_bits(small)) <= config.SIMILAR_MAX_DISTANCE
    assert visual.distance(h_original, visual.phash_bits(other)) > 16


def test_flat_images_have_no_phash():
    assert visual.phash_bits(Image.new("RGB", (640, 480), (0, 0, 0))) is None
    assert visual.phash_bits(Image.new("RGB", (640, 480), (200, 180, 90))) is None


def test_signed_round_trip():
    for value in (0, 1, (1 << 63) - 1, 1 << 63, (1 << 64) - 1):
        assert visual.to_unsigned(visual.to_signed(value)) == value
        assert -(1 << 63) <= visual.to_signed(value) < (1 << 63)


def test_exif_rotation_is_applied_before_hashing(tmp_path):
    image = scene(3)
    rotated_pixels = image.rotate(-90, expand=True)
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90 CW to display
    save(image, tmp_path / "tagged.jpg", quality=92, exif=exif)
    save(rotated_pixels, tmp_path / "pixels.jpg", quality=92)

    a = visual.process_image(tmp_path / "tagged.jpg", tmp_path / "t1.jpg")
    b = visual.process_image(tmp_path / "pixels.jpg", tmp_path / "t2.jpg")
    assert visual.distance(a, b) <= 4
    assert Image.open(tmp_path / "t1.jpg").size == Image.open(tmp_path / "t2.jpg").size


@pytest.fixture
def media_drive(tmp_path):
    root = tmp_path / "drive"
    save(scene(10), root / "Fotos/a.jpg", quality=90)
    save(scene(10).resize((600, 400)), root / "WhatsApp/IMG-20190312-WA0001.jpg", quality=50)
    save(scene(11).convert("RGBA"), root / "Fotos/b.png")
    save(Image.new("RGB", (300, 300), (0, 0, 0)), root / "Fotos/black.jpg")
    (root / "Fotos/broken.jpg").write_bytes(b"not really a jpeg")
    (root / "Fotos/iphone.heic").write_bytes(b"heic placeholder")
    if shutil.which("ffmpeg"):
        (root / "Videos").mkdir(parents=True)
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=640x360:rate=10",
             "-pix_fmt", "yuv420p", str(root / "Videos/clip.mp4")],
            check=True,
        )
    return root


def test_visual_pass_writes_thumbnails_off_the_drive(tmp_path, media_drive, monkeypatch):
    monkeypatch.setattr(visual, "HEIF_SUPPORTED", False)
    conn = db.connect(tmp_path / "catalog.db")
    volume = volumes.register(conn, "Drive", media_drive)
    scanner.scan_volume(conn, volume, media_drive)
    before = {p: p.stat().st_mtime for p in media_drive.rglob("*")}

    thumbs = tmp_path / "thumbs"
    stats = visual.process_pending(conn, thumbs)
    rows = {r["rel_path"]: r for r in conn.execute("SELECT * FROM files")}

    assert {p: p.stat().st_mtime for p in media_drive.rglob("*")} == before  # source untouched
    assert rows["Fotos/a.jpg"]["visual_status"] == "done" and rows["Fotos/a.jpg"]["phash"] is not None
    assert rows["Fotos/b.png"]["visual_status"] == "done"
    assert rows["Fotos/black.jpg"]["visual_status"] == "flat" and rows["Fotos/black.jpg"]["phash"] is None
    assert rows["Fotos/broken.jpg"]["visual_status"] == "error"
    assert rows["Fotos/iphone.heic"]["visual_status"] == "pending"  # waits for pillow-heif
    assert stats.skipped_unsupported >= 1 and stats.errors == 1

    thumb = Image.open(visual.thumb_path(thumbs, rows["Fotos/a.jpg"]["id"]))
    assert max(thumb.size) == config.THUMB_SIZE
    assert visual.distance(rows["Fotos/a.jpg"]["phash"], rows["WhatsApp/IMG-20190312-WA0001.jpg"]["phash"]) <= 6

    if shutil.which("ffmpeg"):
        video = rows["Videos/clip.mp4"]
        assert video["visual_status"] == "done" and video["has_thumb"] == 1
        assert visual.thumb_path(thumbs, video["id"]).exists()

    # Nothing left to do on a second run, except what is waiting for HEIC support.
    assert visual.process_pending(conn, thumbs).done == 0
    assert visual.retry_errors(conn) == 1
    conn.close()


def test_changed_file_gets_a_new_thumbnail(tmp_path, media_drive):
    conn = db.connect(tmp_path / "catalog.db")
    volume = volumes.register(conn, "Drive", media_drive)
    scanner.scan_volume(conn, volume, media_drive)
    visual.process_pending(conn, tmp_path / "thumbs")

    save(scene(99), media_drive / "Fotos/a.jpg", quality=90)
    scanner.scan_volume(conn, volume, media_drive)
    row = conn.execute("SELECT * FROM files WHERE rel_path = 'Fotos/a.jpg'").fetchone()
    assert row["visual_status"] == "pending" and row["phash"] is None and row["has_thumb"] == 0
    conn.close()
