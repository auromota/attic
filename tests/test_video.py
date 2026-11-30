from __future__ import annotations

import pytest

from attic import db, plan, scanner, video, volumes

from .videos import make_video, needs_ffmpeg


def test_summarize_reads_hdr_and_depth():
    probe = {
        "streams": [
            {"codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p10le", "color_transfer": "arib-std-b67",
             "avg_frame_rate": "60000/1001", "width": 3840, "height": 2160},
            {"codec_type": "audio", "codec_name": "aac"},
        ],
        "format": {"bit_rate": "52000000", "duration": "10.5"},
    }
    info = video.summarize(probe)
    assert info == {
        "video_codec": "hevc", "video_bitrate": 52_000_000, "frame_rate": 59.94, "bit_depth": 10, "hdr": "hlg",
        "width": 3840, "height": 2160, "duration_seconds": 10.5,
    }
    with pytest.raises(ValueError):
        video.summarize({"streams": [{"codec_type": "audio"}], "format": {}})


def test_estimate_grows_with_resolution_and_handles_portrait():
    base = {"duration_seconds": 60, "frame_rate": 30, "bit_depth": 8}
    uhd = video.estimated_av1_bytes({**base, "width": 3840, "height": 2160})
    hd = video.estimated_av1_bytes({**base, "width": 1920, "height": 1080})
    portrait = video.estimated_av1_bytes({**base, "width": 1080, "height": 1920})
    assert uhd > hd == portrait
    assert video.estimated_av1_bytes({**base, "width": None, "height": None}) is None


def test_marks_are_inherited_from_the_nearest_folder():
    marks = {"": "keep", "Galeria Pessoal/2019": "compress", "Galeria Pessoal/2019/03 - Março/x.mp4": "keep"}
    assert video.effective_mark(marks, "Galeria Pessoal/2019/05 - Maio/2019-05-01/a.mp4") == ("compress", "Galeria Pessoal/2019")
    assert video.effective_mark(marks, "Galeria Pessoal/2019/03 - Março/x.mp4")[0] == "keep"
    assert video.effective_mark(marks, "Trabalho/a.mp4") == ("keep", "")
    assert video.effective_mark({}, "Trabalho/a.mp4") == ("later", None)


@needs_ffmpeg
def test_probe_and_candidates(tmp_path):
    root = tmp_path / "card"
    make_video(root / "DCIM/MVI_0001.MP4", seconds=2)
    make_video(root / "DCIM/MVI_0002.MP4", seconds=1)
    (root / "DCIM/broken.mp4").write_bytes(b"nope")
    conn = db.connect(tmp_path / "catalog.db")
    volume = volumes.register(conn, "Card", root)
    scanner.scan_volume(conn, volume, root)
    conn.execute("UPDATE files SET camera_model = 'EOS', capture_date = '2019-03-12T10:00:00'")
    conn.commit()

    stats = video.probe_pending(conn)
    assert (stats.done, stats.errors) == (3, 1)
    row = conn.execute("SELECT * FROM files WHERE name = 'MVI_0001.MP4'").fetchone()
    assert (row["video_codec"], row["width"], row["height"], row["bit_depth"]) == ("h264", 640, 360, 8)
    assert row["duration_seconds"] == pytest.approx(2, abs=0.1)

    plan.build(conn)
    found = video.candidates(conn)
    assert [item["name"] for item in found] == ["MVI_0001.MP4", "MVI_0002.MP4"]  # most savings first
    assert all(item["mark"] == "later" for item in found)

    folder = found[0]["target_dir"]
    video.set_mark(conn, folder, "compress")
    video.set_mark(conn, found[1]["planned_path"], "keep")
    marks = {item["name"]: item["mark"] for item in video.candidates(conn)}
    assert marks == {"MVI_0001.MP4": "compress", "MVI_0002.MP4": "keep"}
    summary = video.folder_summary(conn)[0]
    assert summary["folder"] == folder and summary["marks"] == {"keep": 1, "compress": 1, "later": 0}

    video.set_mark(conn, found[1]["planned_path"], None)
    assert {item["mark"] for item in video.candidates(conn)} == {"compress"}
    with pytest.raises(ValueError):
        video.set_mark(conn, folder, "maybe")
    conn.close()
