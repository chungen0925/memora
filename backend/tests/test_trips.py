"""Trip detection and editing. Needs the database running."""

from datetime import datetime, timedelta

import pytest

from app import trips
from app.db import connect
from app.trips import Point, cluster, find_home, trip_name

TAIPEI = (25.04, 121.56, "Taipei", "TW")
JEJU = (33.50, 126.53, "Jeju-si, Jeju-do", "KR")
SEOGWIPO = (33.25, 126.56, "Seogwipo, Jeju-do", "KR")
TOKYO = (35.68, 139.69, "Tokyo", "JP")
OSAKA = (34.69, 135.50, "Osaka-shi, Osaka", "JP")


def at(day: str, hour: int = 12) -> datetime:
    return datetime.fromisoformat(day) + timedelta(hours=hour)


class Library:
    def __init__(self):
        self.points: list[Point] = []

    def add(self, when: datetime, place=None) -> Point:
        lat, lon, name, cc = place or (None, None, None, None)
        point = Point(len(self.points) + 1, when, lat, lon, name, cc)
        self.points.append(point)
        return point

    def everyday(self, first: str, days: int):
        for d in range(days):
            self.add(at(first) + timedelta(days=d), TAIPEI)


def jeju_trip(lib: Library):
    """12/29 to 1/5, both ends of the island, a screenshot on New Year's Eve."""
    for d in range(8):
        day = at("2026-12-29") + timedelta(days=d)
        lib.add(day.replace(hour=10), JEJU)
        lib.add(day.replace(hour=16), SEOGWIPO if d % 2 else JEJU)
    lib.add(at("2026-12-31", 23))  # screenshot, no GPS


def test_jeju_new_year_is_one_trip_with_the_right_name():
    lib = Library()
    lib.everyday("2026-11-01", 58)  # Taipei until 12/28
    jeju_trip(lib)
    lib.everyday("2027-01-06", 10)

    home = find_home(lib.points)
    found = cluster(lib.points, home)

    assert len(found) == 1
    trip = found[0]
    assert min(p.taken_at for p in trip).date().isoformat() == "2026-12-29"
    assert max(p.taken_at for p in trip).date().isoformat() == "2027-01-05"
    assert len(trip) == 17  # 16 photos + the screenshot
    assert trip_name(trip) == ("2026-12 濟州島", "Jeju-do", "KR")


def test_moving_between_cities_stays_one_trip():
    lib = Library()
    lib.everyday("2026-09-01", 30)
    for d in range(3):
        lib.add(at("2026-10-01") + timedelta(days=d), TOKYO)
    for d in range(3):
        lib.add(at("2026-10-04") + timedelta(days=d), OSAKA)
    found = cluster(lib.points, find_home(lib.points))
    assert len(found) == 1 and trip_name(found[0])[0] == "2026-10 東京、大阪"


def test_a_long_gap_or_coming_home_starts_a_new_trip():
    lib = Library()
    lib.everyday("2026-01-01", 40)
    for d in range(3):  # Tokyo, then 3 days without photos, then Tokyo again
        lib.add(at("2026-03-01") + timedelta(days=d), TOKYO)
    for d in range(3):
        lib.add(at("2026-03-06") + timedelta(days=d), TOKYO)
    for d in range(3):  # Osaka, a photo at home, Osaka again the next day
        lib.add(at("2026-04-01", 9 + d), OSAKA)
    lib.add(at("2026-04-01", 20), TAIPEI)
    for d in range(3):
        lib.add(at("2026-04-02", 9 + d), OSAKA)
    assert len(cluster(lib.points, find_home(lib.points))) == 4


def test_too_few_photos_is_not_a_trip():
    lib = Library()
    lib.everyday("2026-01-01", 10)
    lib.add(at("2026-02-01"), TOKYO)
    lib.add(at("2026-02-02"), TOKYO)
    assert cluster(lib.points, find_home(lib.points)) == []


def test_home_is_where_most_days_are_not_most_photos():
    lib = Library()
    lib.everyday("2026-01-01", 20)
    for h in range(50):  # one busy day abroad
        lib.add(at("2026-03-01") + timedelta(minutes=h), TOKYO)
    lat, lon = find_home(lib.points)
    assert trips.distance_km(lat, lon, 25.04, 121.56) < 1


# --- database ------------------------------------------------------------------


@pytest.fixture
def conn():
    connection = connect()
    for table in ("photos", "trips"):
        connection.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")
    yield connection
    connection.rollback()
    connection.close()


def store(conn, lib: Library) -> dict[int, int]:
    """Insert the library; returns point id -> photo id."""
    ids = {}
    for p in lib.points:
        ids[p.id] = conn.execute(
            "INSERT INTO photos (file_path, taken_at, latitude, longitude, place_name, country_code)"
            " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (f"test://{p.id}", p.taken_at, p.latitude, p.longitude, p.place_name, p.country_code),
        ).fetchone()[0]
    return ids


def jeju_library(conn):
    lib = Library()
    lib.everyday("2026-11-01", 58)
    jeju_trip(lib)
    lib.everyday("2027-01-06", 10)
    store(conn, lib)


def test_detect_stores_trips_and_can_run_again(conn):
    jeju_library(conn)
    first = trips.detect(conn)
    second = trips.detect(conn)

    assert len(first.created) == len(second.created) == 1
    (trip,) = trips.list_trips(conn)
    assert (trip["name"], trip["photo_count"], trip["locked"]) == ("2026-12 濟州島", 17, False)
    assert trip["started_at"] == datetime(2026, 12, 29, 10) and trip["cover_id"] is not None
    assert trips.find_trips(conn, "濟州島") == [trip] == trips.find_trips(conn, "jeju 2026-12")
    assert trips.find_trips(conn, "大阪") == []


def test_renamed_trip_survives_detection_and_gains_new_photos(conn):
    jeju_library(conn)
    trips.detect(conn)
    (trip,) = trips.list_trips(conn)
    trips.rename(conn, trip["id"], "濟州跨年")
    conn.execute(
        "INSERT INTO photos (file_path, taken_at) VALUES ('test://late-import', %s)", (at("2027-01-02"),)
    )

    report = trips.detect(conn)

    assert report.created == [] and report.joined_locked == 1
    (after,) = trips.list_trips(conn)
    assert (after["id"], after["name"], after["locked"], after["photo_count"]) == (trip["id"], "濟州跨年", True, 18)


def test_split_and_merge(conn):
    jeju_library(conn)
    trips.detect(conn)
    (trip,) = trips.list_trips(conn)

    later = trips.split(conn, trip["id"], datetime(2027, 1, 1))
    by_id = {t["id"]: t for t in trips.list_trips(conn)}
    assert by_id[trip["id"]]["ended_at"] < datetime(2027, 1, 1) <= by_id[later]["started_at"]
    assert by_id[later]["name"] == "2027-01 濟州島" and by_id[later]["locked"]
    with pytest.raises(trips.TripError):
        trips.split(conn, later, datetime(2030, 1, 1))  # nothing after: one side empty

    kept = trips.merge(conn, [later, trip["id"]])
    (merged,) = trips.list_trips(conn)
    assert kept == trip["id"] and merged["photo_count"] == 17 and merged["locked"]
    assert merged["ended_at"].date().isoformat() == "2027-01-05"


def test_home_from_settings_wins(conn, monkeypatch):
    jeju_library(conn)
    monkeypatch.setattr(trips.settings, "home_latitude", JEJU[0])
    monkeypatch.setattr(trips.settings, "home_longitude", JEJU[1])
    report = trips.detect(conn)
    # Seen from Jeju, the Taipei months are the trips now.
    assert {t["region"] for t in trips.list_trips(conn)} == {"Taipei"}
    assert report.home == (JEJU[0], JEJU[1])
