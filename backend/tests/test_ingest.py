"""Needs the database running: docker compose up -d --wait"""

from datetime import datetime

import pytest
from PIL import Image

from app.db import connect
from app.ingest import ingest_folder


@pytest.fixture
def conn():
    connection = connect()
    yield connection
    connection.rollback()
    connection.close()


def make_photo(path, *, lat=None, lon=None, taken="2025:07:15 18:30:00", orientation=1):
    image = Image.new("RGB", (400, 200), "orange")
    exif = Image.Exif()
    exif[0x010F], exif[0x0110], exif[0x0112] = "Apple", "iPhone 15", orientation
    exif.get_ifd(0x8769)[0x9003] = taken
    if lat:
        gps = exif.get_ifd(0x8825)
        gps[1], gps[2], gps[3], gps[4] = lat[0], lat[1], lon[0], lon[1]
    image.save(path, exif=exif)


def rows(conn, folder):
    return conn.execute(
        "SELECT id, taken_at, latitude, longitude, country_code, place_name, camera"
        " FROM photos WHERE file_path LIKE %s ORDER BY file_path",
        (f"{folder.resolve()}/%",),
    ).fetchall()


@pytest.mark.parametrize("name", ["tokyo.jpg", "tokyo.HEIC"])
def test_reads_metadata_and_makes_thumbnail(conn, tmp_path, name):
    photos, thumbs = tmp_path / "photos", tmp_path / "thumbs"
    photos.mkdir()
    make_photo(photos / name, lat=("N", (35.0, 39.0, 36.0)), lon=("E", (139.0, 42.0, 0.0)))

    assert ingest_folder(conn, photos, thumbs).added == 1

    photo_id, taken_at, lat, lon, country, place, camera = rows(conn, photos)[0]
    assert taken_at == datetime(2025, 7, 15, 18, 30)
    assert (lat, lon) == (pytest.approx(35.66), pytest.approx(139.7))
    assert country == "JP" and "Tokyo" in place
    assert camera == "Apple iPhone 15"
    with Image.open(thumbs / f"{photo_id}.jpg") as thumb:
        assert thumb.format == "JPEG"
        assert not thumb.getexif()


def test_south_and_west_are_negative(conn, tmp_path):
    make_photo(tmp_path / "rio.jpg", lat=("S", (22.0, 54.0, 0.0)), lon=("W", (43.0, 12.0, 0.0)))
    ingest_folder(conn, tmp_path, tmp_path / "thumbs")
    _, _, lat, lon, country, _, _ = rows(conn, tmp_path)[0]
    assert lat < 0 and lon < 0 and country == "BR"


def test_photo_without_exif_is_kept(conn, tmp_path):
    Image.new("RGB", (50, 50)).save(tmp_path / "screenshot.png")
    assert ingest_folder(conn, tmp_path, tmp_path / "thumbs").added == 1
    assert rows(conn, tmp_path)[0][1:] == (None,) * 6


def test_rotated_photo_gets_upright_thumbnail(conn, tmp_path):
    make_photo(tmp_path / "portrait.jpg", orientation=6, taken="0000:00:00 00:00:00")
    ingest_folder(conn, tmp_path, tmp_path / "thumbs")
    photo_id, taken_at, *_ = rows(conn, tmp_path)[0]
    assert taken_at is None
    with Image.open(tmp_path / "thumbs" / f"{photo_id}.jpg") as thumb:
        assert thumb.height > thumb.width


def test_second_run_skips_and_bad_file_does_not_stop_the_rest(conn, tmp_path):
    photos, thumbs = tmp_path / "photos", tmp_path / "thumbs"
    photos.mkdir()
    (photos / "a_broken.jpg").write_bytes(b"not an image")
    whole = tmp_path / "whole.jpg"
    make_photo(whole)
    (photos / "b_truncated.jpg").write_bytes(whole.read_bytes()[:-200])
    make_photo(photos / "c_good.jpg")

    first = ingest_folder(conn, photos, thumbs)
    assert (first.added, len(first.failed)) == (1, 2)
    assert len(rows(conn, photos)) == 1

    second = ingest_folder(conn, photos, thumbs)
    assert (second.added, second.skipped) == (0, 1)


# --- large imports: duplicates, moves, media types (006_ingest.sql) ----------

import shutil
import subprocess

from app import cleanup, faces, ocr

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def make_video(path, *, taken="2026-12-30T14:03:22+0900", location="+33.4996+126.5312+012.345/"):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=2",
         "-metadata", f"com.apple.quicktime.creationdate={taken}",
         "-metadata", f"com.apple.quicktime.location.ISO6709={location}",
         "-movflags", "use_metadata_tags", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )


def media_rows(conn, folder):
    return conn.execute(
        "SELECT file_path, media_type, live_video_path, content_hash, file_bytes FROM photos"
        " WHERE file_path LIKE %s ORDER BY file_path",
        (f"{folder.resolve()}/%",),
    ).fetchall()


def test_same_photo_under_two_names_is_stored_once(conn, tmp_path):
    make_photo(tmp_path / "IMG_0001.jpg")
    shutil.copy(tmp_path / "IMG_0001.jpg", tmp_path / "IMG_0001 copy.jpg")

    report = ingest_folder(conn, tmp_path, tmp_path / ".thumbs")

    assert (report.added, report.duplicates) == (1, 1)
    (path, kind, _, digest, size), = media_rows(conn, tmp_path)
    assert kind == "photo" and len(digest) == 64 and size == (tmp_path / "IMG_0001.jpg").stat().st_size


def test_a_moved_photo_keeps_its_row_and_labels(conn, tmp_path):
    (tmp_path / "inbox").mkdir()
    make_photo(tmp_path / "inbox" / "a.jpg")
    ingest_folder(conn, tmp_path, tmp_path / ".thumbs")
    photo_id = rows(conn, tmp_path)[0][0]
    conn.execute("UPDATE photos SET ai_tags = 'beach' WHERE id = %s", (photo_id,))

    (tmp_path / "2025" / "2025-07").mkdir(parents=True)
    (tmp_path / "inbox" / "a.jpg").rename(tmp_path / "2025" / "2025-07" / "a.jpg")
    report = ingest_folder(conn, tmp_path, tmp_path / ".thumbs")

    assert (report.added, report.moved) == (0, 1)
    assert conn.execute("SELECT id, file_path, ai_tags FROM photos WHERE id = %s", (photo_id,)).fetchone() == (
        photo_id, str((tmp_path / "2025" / "2025-07" / "a.jpg").resolve()), "beach",
    )


def test_interrupted_run_only_adds_what_is_new(conn, tmp_path):
    make_photo(tmp_path / "a.jpg", taken="2025:07:15 10:00:00")
    make_photo(tmp_path / "b.jpg", taken="2025:07:15 11:00:00")
    ingest_folder(conn, tmp_path, tmp_path / ".thumbs")
    make_photo(tmp_path / "c.jpg", taken="2025:07:15 12:00:00")

    report = ingest_folder(conn, tmp_path, tmp_path / ".thumbs")
    assert (report.added, report.skipped, report.duplicates) == (1, 2, 0)


def test_trashed_or_purged_photos_do_not_come_back(conn, tmp_path):
    make_photo(tmp_path / "trashed.jpg", taken="2025:01:01 10:00:00")
    make_photo(tmp_path / "purged.jpg", taken="2025:01:01 11:00:00")
    ingest_folder(conn, tmp_path, tmp_path / ".thumbs")
    trashed = conn.execute("SELECT id FROM photos WHERE file_path = %s", (str(tmp_path.resolve() / "trashed.jpg"),)).fetchone()[0]
    conn.execute("UPDATE photos SET trashed_at = now() WHERE id = %s", (trashed,))
    conn.execute(
        "INSERT INTO purged_hashes SELECT content_hash FROM photos WHERE file_path = %s",
        (str(tmp_path.resolve() / "purged.jpg"),),
    )
    conn.execute("DELETE FROM photos WHERE file_path = %s", (str(tmp_path.resolve() / "purged.jpg"),))
    # The trashed file left its place; the next export brings both back under new names.
    (tmp_path / "trashed.jpg").rename(tmp_path / "again-1.jpg")
    (tmp_path / "purged.jpg").rename(tmp_path / "again-2.jpg")

    report = ingest_folder(conn, tmp_path, tmp_path / ".thumbs")

    assert (report.added, report.moved, report.duplicates) == (0, 0, 2)
    assert conn.execute("SELECT file_path FROM photos WHERE id = %s", (trashed,)).fetchone()[0].endswith("trashed.jpg")


def test_png_is_a_screenshot(conn, tmp_path):
    Image.new("RGB", (60, 120), "white").save(tmp_path / "IMG_0002.PNG")
    ingest_folder(conn, tmp_path, tmp_path / ".thumbs")
    assert media_rows(conn, tmp_path)[0][1] == "screenshot"


@needs_ffmpeg
def test_live_photo_is_one_row_with_its_video(conn, tmp_path):
    make_photo(tmp_path / "IMG_0003.HEIC")
    make_video(tmp_path / "IMG_0003.MOV")

    report = ingest_folder(conn, tmp_path, tmp_path / ".thumbs")

    assert report.added == 1
    (path, kind, live_video, _, _), = media_rows(conn, tmp_path)
    assert path.endswith("IMG_0003.HEIC") and kind == "live_photo"
    assert live_video == str((tmp_path / "IMG_0003.MOV").resolve())
    assert ingest_folder(conn, tmp_path, tmp_path / ".thumbs").skipped == 1


@needs_ffmpeg
def test_video_gets_metadata_and_a_poster_thumbnail(conn, tmp_path):
    make_video(tmp_path / "IMG_0004.MOV")

    assert ingest_folder(conn, tmp_path, tmp_path / ".thumbs").added == 1

    photo_id, taken_at, lat, lon, country, *_ = rows(conn, tmp_path)[0]
    assert taken_at == datetime(2026, 12, 30, 14, 3, 22)  # local time, like EXIF
    assert (lat, lon, country) == (pytest.approx(33.4996), pytest.approx(126.5312), "KR")
    kind, width, height, duration = conn.execute(
        "SELECT media_type, width, height, duration_seconds FROM photos WHERE id = %s", (photo_id,)
    ).fetchone()
    assert (kind, width, height) == ("video", 320, 240) and duration == pytest.approx(2.0)
    with Image.open(tmp_path / ".thumbs" / f"{photo_id}.jpg") as thumb:
        assert thumb.size == (320, 240) and not thumb.getexif()


@needs_ffmpeg
def test_scanners_that_open_originals_skip_videos(tmp_path):
    connection = connect()
    try:
        connection.execute("CREATE TEMP TABLE photos (LIKE public.photos INCLUDING ALL)")
        make_video(tmp_path / "clip.mov")
        ingest_folder(connection, tmp_path, tmp_path / ".thumbs")

        class Reader:
            calls = []

            def read(self, photo_id, file_path):
                self.calls.append(file_path)
                return []

        assert ocr.scan_pending(connection, Reader()).failed == [] and Reader.calls == []
        assert faces.scan_pending(connection).failed == []
        assert cleanup.measure_pending(connection, tmp_path / ".thumbs") == 0
    finally:
        connection.rollback()
        connection.close()


def test_thumbnail_folder_of_another_database_is_refused(conn, tmp_path):
    from app.ingest import WrongThumbDir

    thumbs = tmp_path / ".thumbs"
    thumbs.mkdir()
    (thumbs / ".database").write_text("some_other_db\n")
    make_photo(tmp_path / "a.jpg")
    with pytest.raises(WrongThumbDir):
        ingest_folder(conn, tmp_path, thumbs)
    assert rows(conn, tmp_path) == []


def test_new_thumbnail_folder_is_claimed_by_this_database(conn, tmp_path):
    ingest_folder(conn, tmp_path, tmp_path / ".thumbs")
    assert (tmp_path / ".thumbs" / ".database").read_text().strip() == conn.info.dbname
