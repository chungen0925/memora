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
