"""Vlog: picking photos (no ffmpeg) and rendering (small synthetic media)."""

import json
import shutil
import subprocess
from datetime import datetime, timedelta

import pytest
from PIL import Image, ImageFilter

from app import vlog
from app.db import connect
from tests.test_ingest import make_video, needs_ffmpeg


def row(id, when, kind="photo", sharpness=100.0, phash=None, faces=False, decision=None, path=None, duration=None):
    return {
        "id": id, "file_path": path or f"test://{id}", "taken_at": when, "media_type": kind, "phash": phash,
        "sharpness": sharpness, "width": 4000, "height": 3000, "file_bytes": 1000, "duration_seconds": duration,
        "has_faces": faces, "decision": decision,
    }


T0 = datetime(2026, 12, 29, 9)


def test_screenshots_and_photos_approved_for_cleanup_are_left_out():
    rows = [row(1, T0), row(2, T0, kind="screenshot"), row(3, T0, decision="remove"), row(4, T0, decision="keep")]
    selection = vlog.select(rows, 10)
    assert [r["id"] for r in selection.chosen] == [1, 4]
    assert selection.left_out == {2: "screenshot", 3: "approved for cleanup"}


def test_a_burst_keeps_only_its_sharpest_photo():
    burst = [row(i, T0 + timedelta(seconds=i), sharpness=s, phash=0b1010 << i % 2) for i, s in ((1, 80), (2, 200), (3, 90))]
    selection = vlog.select(burst + [row(9, T0 + timedelta(hours=5), phash=2**40 - 1)], 10)
    assert [r["id"] for r in selection.chosen] == [2, 9]
    assert selection.left_out == {1: "duplicate or burst", 3: "duplicate or burst"}


def test_blurry_photos_are_left_out_relative_to_the_trip():
    rows = [row(i, T0 + timedelta(hours=i), sharpness=s) for i, s in enumerate([100, 120, 90, 110, 20])]
    selection = vlog.select(rows, 10)
    assert selection.left_out == {4: "blurry"}


def test_every_part_of_the_trip_is_in_the_video_and_faces_win():
    rows = []
    for day in range(3):
        for i in range(10):
            rows.append(row(day * 10 + i, T0 + timedelta(days=day, minutes=i), sharpness=100 + i, faces=(i == 2)))
    chosen = vlog.select(rows, 3).chosen
    assert [r["taken_at"].day for r in chosen] == [29, 30, 31]
    # Sharpest of each day is i=9 (109), but i=2 (102) has a face and is nearly as sharp.
    assert [r["id"] % 10 for r in chosen] == [2, 2, 2]


def test_videos_are_at_most_a_third_of_the_clips(monkeypatch):
    monkeypatch.setattr(vlog, "VIDEO_SCORE", 5.0)  # videos would win every part of the timeline
    rows = []
    for i in range(6):
        rows.append(row(100 + i, T0 + timedelta(hours=2 * i), kind="video"))
        rows.append(row(200 + i, T0 + timedelta(hours=2 * i, minutes=1)))
    chosen = vlog.select(rows, 6).chosen
    assert sum(r["media_type"] == "video" for r in chosen) == 2


# --- rendering ---------------------------------------------------------------


def probe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout)


def make_media(folder):
    sharp = Image.effect_noise((600, 400), 80).convert("RGB")
    sharp.save(folder / "a.jpg")
    portrait = Image.new("RGB", (300, 500), "teal")
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways
    portrait.save(folder / "b.HEIC", exif=exif)
    make_video(folder / "c.mov")  # no audio track
    return [
        row(1, T0, path=str(folder / "a.jpg")),
        row(2, T0 + timedelta(hours=1), path=str(folder / "b.HEIC")),
        row(3, T0 + timedelta(hours=2), kind="video", path=str(folder / "c.mov"), duration=2.0),
    ]


@needs_ffmpeg
def test_render_with_title_and_music(tmp_path):
    clips = make_media(tmp_path)
    music = tmp_path / "song.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", str(music)], check=True)
    output = tmp_path / "out" / "vlog.mp4"

    duration = vlog.render(clips, output, title="濟州島", subtitle="2026.12.29 – 01.05", music=music,
                           seconds_per_photo=1.0, max_clip_seconds=1.0, size=(270, 480))

    info = probe(output)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"]) == (270, 480)
    assert any(s["codec_type"] == "audio" for s in info["streams"])
    expected = vlog.TITLE_SECONDS + 1.0 + 1.0 + 1.0
    assert duration == pytest.approx(expected)
    assert float(info["format"]["duration"]) == pytest.approx(expected, abs=0.3)  # music looped, then cut


def test_title_card_draws_chinese(tmp_path):
    vlog.title_card("濟州島跨年", "2026.12.29", (540, 960), tmp_path / "t.png")
    with Image.open(tmp_path / "t.png") as card:
        assert card.size == (540, 960)
        # Some pixels in the middle are text, not background.
        middle = card.crop((0, 380, 540, 580)).convert("L")
        assert middle.getextrema()[1] > 200


# --- jobs --------------------------------------------------------------------


@pytest.fixture
def conn():
    connection = connect()
    for table in ("photos", "trips", "vlogs"):
        connection.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")
    yield connection
    connection.rollback()
    connection.close()


def add_trip(conn, name="2026-12 濟州島"):
    return conn.execute(
        "INSERT INTO trips (name, started_at, ended_at) VALUES (%s, %s, %s) RETURNING id",
        (name, T0, T0 + timedelta(days=7)),
    ).fetchone()[0]


@needs_ffmpeg
def test_make_picks_renders_and_records(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(vlog.settings, "vlog_dir", tmp_path / "vlogs")
    monkeypatch.setattr(vlog, "SIZES", {"vertical": (270, 480), "horizontal": (480, 270)})
    trip = add_trip(conn)
    for clip in make_media(tmp_path):
        conn.execute(
            "INSERT INTO photos (file_path, taken_at, media_type, trip_id, duration_seconds) VALUES (%s, %s, %s, %s, %s)",
            (clip["file_path"], clip["taken_at"], clip["media_type"], trip, clip["duration_seconds"]),
        )

    job = vlog.make(conn, trip, orientation="vertical", max_clips=10)

    assert job["status"] == "done", job["error"]
    assert len(job["photo_ids"]) == 3 and job["duration_seconds"] > 0
    assert job["output_path"].endswith(f"{conn.info.dbname}-{job['id']}.mp4")
    assert (tmp_path / "vlogs").is_dir() and probe(job["output_path"])["format"]["duration"]


def test_a_trip_without_photos_fails_with_a_reason(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(vlog.settings, "vlog_dir", tmp_path)
    job = vlog.make(conn, add_trip(conn))
    assert (job["status"], job["error"]) == ("failed", "this trip has no usable photos")


def test_music_must_come_from_the_music_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(vlog.settings, "music_dir", tmp_path / "music")
    (tmp_path / "music").mkdir()
    (tmp_path / "music" / "song.mp3").write_bytes(b"id3")
    (tmp_path / "secret.mp3").write_bytes(b"id3")
    assert vlog.music_path("song.mp3") == (tmp_path / "music" / "song.mp3").resolve()
    assert vlog.list_music() == ["song.mp3"]
    for bad in ("../secret.mp3", "/etc/passwd", "missing.mp3"):
        with pytest.raises(vlog.VlogError):
            vlog.music_path(bad)
