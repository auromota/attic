from __future__ import annotations

import json
import os

import pytest

from attic import db, encode, plan, scanner, settings, video, volumes

from .videos import make_video, needs_ffmpeg

PRESET = "svt-crf35"  # software AV1: works without a GPU


def probe(codec="hevc", pix_fmt="yuv420p10le", transfer="arib-std-b67", audio=("aac", "pcm_s16le")):
    return {"streams": [
        {"codec_type": "video", "codec_name": codec, "pix_fmt": pix_fmt, "color_transfer": transfer,
         "color_primaries": "bt2020", "color_space": "bt2020nc", "color_range": "tv"},
        *({"codec_type": "audio", "codec_name": a} for a in audio),
    ]}


def test_command_keeps_ten_bit_hdr_tags_and_audio():
    command = encode.build_command("ffmpeg", "in.mov", "out.mp4", probe(), "nvenc-cq32")
    joined = " ".join(command)
    assert "-c:v av1_nvenc" in joined and "-pix_fmt p010le" in joined
    assert "-color_trc arib-std-b67" in joined and "-color_primaries bt2020" in joined
    assert "-c:a:0 copy" in joined and "-c:a:1 alac" in joined  # PCM cannot go in MP4 as is
    assert "-map 0:a?" in joined and "-map_metadata 0" in joined
    command = encode.build_command("ffmpeg", "in.mp4", "out.mp4", probe(pix_fmt="yuv420p", transfer=None, audio=()), PRESET)
    joined = " ".join(command)
    assert "-c:v libsvtav1" in joined and "-pix_fmt yuv420p" in joined and "color_trc" not in joined


@pytest.fixture
def catalog(tmp_path):
    root = tmp_path / "card"
    make_video(root / "DCIM/MVI_0001.MP4", seconds=2)
    make_video(root / "DCIM/MVI_0002.MOV", seconds=1, audio="pcm_s16le")
    os.utime(root / "DCIM/MVI_0001.MP4", (1_550_000_000, 1_550_000_000))
    conn = db.connect(tmp_path / "catalog.db")
    volume = volumes.register(conn, "Card", root)
    scanner.scan_volume(conn, volume, root)
    conn.execute("UPDATE files SET camera_model = 'EOS', capture_date = '2019-03-12T10:00:00'")
    conn.commit()
    video.probe_pending(conn)
    plan.build(conn)
    yield conn, root, tmp_path / "work"
    conn.close()


@needs_ffmpeg
def test_queue_encode_and_approve(catalog):
    conn, root, work = catalog
    if "libsvtav1" not in encode.available_encoders(encode.find_ffmpeg()):
        pytest.skip("ffmpeg without libsvtav1")
    before = {p: p.stat().st_mtime for p in root.rglob("*")}

    assert encode.queue_marked(conn, PRESET) == 0  # nothing marked "compress" yet
    folder = video.candidates(conn)[0]["target_dir"]
    video.set_mark(conn, folder, "compress")
    settings.set_value(conn, "encode_preset", PRESET)
    assert encode.queue_marked(conn) == 2
    assert encode.queue_marked(conn) == 0  # already queued

    stats = encode.run_queue(conn, work)
    assert (stats.done, stats.failed) == (2, 0)
    assert {p: p.stat().st_mtime for p in root.rglob("*")} == before  # source drive untouched

    jobs = {job["name"]: job for job in encode.list_jobs(conn, is_test=False)}
    job = jobs["MVI_0001.MP4"]
    assert job["status"] == "done"
    output = job["output_path"]
    assert os.path.isfile(output) and output.endswith(".mp4")
    assert abs(job["output_duration"] - job["source_duration"]) < 0.5
    assert os.stat(output).st_mtime == 1_550_000_000  # original file date kept
    info = video.run_ffprobe(video.find_ffprobe(), output)
    codecs = [s["codec_name"] for s in info["streams"]]
    assert codecs[0] == "av1" and "aac" in codecs
    pcm_job = jobs["MVI_0002.MOV"]
    pcm_codecs = [s["codec_name"] for s in video.run_ffprobe(video.find_ffprobe(), pcm_job["output_path"])["streams"]]
    assert pcm_codecs == ["av1", "alac"]
    before_frame, after_frame = encode.compare_frames(work, job["id"])
    assert before_frame.exists() and after_frame.exists()

    encode.decide(conn, job["id"], approve=True)
    encode.decide(conn, pcm_job["id"], approve=False)
    assert encode.approved_output(conn, job["file_id"])["id"] == job["id"]
    assert encode.summary(conn)["approved"] == 1 and encode.summary(conn)["rejected"] == 1


@needs_ffmpeg
def test_preset_test_jobs_and_failures(catalog):
    conn, root, work = catalog
    file_id = conn.execute("SELECT id FROM files WHERE name = 'MVI_0001.MP4'").fetchone()[0]
    assert encode.queue_test(conn, [file_id], ["svt-crf30", "svt-crf35"]) == 2
    with pytest.raises(ValueError):
        encode.queue_test(conn, [file_id], ["nope"])
    with pytest.raises(ValueError):
        encode.queue_test(conn, [999_999])

    # A source that vanished after probing fails cleanly, without leftovers.
    real = conn.execute(
        "INSERT INTO encode_jobs(file_id, preset, is_test, status, created_at) VALUES (?, ?, 0, 'queued', 'now')",
        (conn.execute("SELECT id FROM files WHERE name = 'MVI_0002.MOV'").fetchone()[0], PRESET),
    ).lastrowid
    conn.commit()
    (root / "DCIM/MVI_0002.MOV").rename(root / "moved.mov")
    if "libsvtav1" not in encode.available_encoders(encode.find_ffmpeg()):
        pytest.skip("ffmpeg without libsvtav1")
    stats = encode.run_queue(conn, work)
    assert stats.failed == 1 and stats.done == 2
    failed = next(j for j in encode.list_jobs(conn, status="failed"))
    assert failed["id"] == real and failed["error"]
    assert not list((work / "encoded").glob("*.partial.mp4"))

    tests = encode.list_jobs(conn, is_test=True)
    assert {t["preset"] for t in tests} == {"svt-crf30", "svt-crf35"}
    assert all(t["status"] == "done" for t in tests)
    with pytest.raises(ValueError):
        encode.decide(conn, tests[0]["id"], approve=True)  # tests are only for comparing
    with pytest.raises(ValueError):
        encode.decide(conn, failed["id"], approve=True)


def test_running_jobs_go_back_to_the_queue(tmp_path, monkeypatch):
    conn = db.connect(tmp_path / "catalog.db")
    conn.execute("INSERT INTO volumes(id, name, root_path, registered_at) VALUES (1, 'HD', '/nowhere', 'now')")
    conn.execute("INSERT INTO files(id, volume_id, rel_path, name, extension, media_kind, size, mtime, probe_json)"
                 " VALUES (1, 1, 'a.mp4', 'a.mp4', '.mp4', 'video', 1, 0, ?)", (json.dumps(probe()),))
    conn.execute("INSERT INTO encode_jobs(file_id, preset, status, created_at) VALUES (1, 'svt-crf35', 'running', 'now')")
    conn.commit()
    monkeypatch.setattr(encode, "find_ffmpeg", lambda: "ffmpeg")
    stats = encode.run_queue(conn, tmp_path / "work")
    assert stats.skipped_disconnected == 1
    assert conn.execute("SELECT status FROM encode_jobs").fetchone()[0] == "queued"
    conn.close()
