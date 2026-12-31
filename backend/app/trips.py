"""Find trips in the photo library: the base for vlogs and travel diaries.

How a trip is found:
1. Home is where photos were taken on the most different days (a ~25 km
   grid cell), or HOME_LATITUDE / HOME_LONGITUDE in .env.
2. A photo with GPS more than AWAY_KM from home is "away". Away photos in
   time order belong to one trip until a gap longer than MAX_GAP, or until a
   photo taken at home (you came back). Moving between cities, even far
   apart, stays one trip: Tokyo then Osaka is one trip, not two.
3. Photos without GPS (screenshots, some videos) taken during a trip join it.
4. A trip needs at least MIN_PHOTOS away photos.
5. The name is the month and the main region(s): "2026-12 濟州島".

Detection can run again at any time. Trips the user renamed, merged or
split are locked: they stay as they are and only gain new photos that fall
inside their dates.

Usage: uv run python -m app.trips          # detect and list
"""

import argparse
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import psycopg
from psycopg.rows import dict_row

from app.config import settings
from app.db import connect

MAX_GAP = timedelta(hours=48)
AWAY_KM = 50
MIN_PHOTOS = 3
HOME_CELL_DEGREES = 0.25

# Regions (admin1 from reverse geocoding) and countries as Taiwanese travellers
# call them. Anything else keeps its English name.
REGION_ZH = {
    "Jeju-do": "濟州島", "Seoul": "首爾", "Busan": "釜山", "Gyeonggi-do": "京畿道", "Incheon": "仁川",
    "Gangwon-do": "江原道", "Tokyo": "東京", "Osaka": "大阪", "Kyoto": "京都", "Hyogo": "兵庫",
    "Nara": "奈良", "Hokkaido": "北海道", "Okinawa": "沖繩", "Fukuoka": "福岡", "Aichi": "名古屋",
    "Kanagawa": "神奈川", "Chiba": "千葉", "Hiroshima": "廣島", "Ishikawa": "石川", "Nagano": "長野",
    "Shizuoka": "靜岡", "Kagoshima": "鹿兒島", "Kumamoto": "熊本", "Oita": "大分", "Miyagi": "仙台",
    "Bangkok": "曼谷", "Chiang Mai": "清邁", "Phuket": "普吉島", "Hong Kong": "香港", "Macau": "澳門",
    "Singapore": "新加坡", "Hanoi": "河內", "Da Nang": "峴港", "Ho Chi Minh": "胡志明市",
    "Bali": "峇里島", "Taipei": "台北", "New Taipei": "新北", "Taichung": "台中", "Tainan": "台南",
    "Kaohsiung": "高雄", "Hualien": "花蓮", "Taitung": "台東", "Yilan": "宜蘭", "Pingtung": "屏東",
    "Nantou": "南投", "Penghu": "澎湖", "Kinmen": "金門",
}
COUNTRY_ZH = {
    "JP": "日本", "KR": "韓國", "TW": "台灣", "TH": "泰國", "VN": "越南", "SG": "新加坡", "MY": "馬來西亞",
    "HK": "香港", "MO": "澳門", "CN": "中國", "US": "美國", "GB": "英國", "FR": "法國", "IT": "義大利",
    "DE": "德國", "ES": "西班牙", "AU": "澳洲", "NZ": "紐西蘭", "ID": "印尼", "PH": "菲律賓", "CA": "加拿大",
}


@dataclass(frozen=True)
class Point:
    id: int
    taken_at: datetime
    latitude: float | None = None
    longitude: float | None = None
    place_name: str | None = None
    country_code: str | None = None

    @property
    def has_gps(self) -> bool:
        return self.latitude is not None and self.longitude is not None

    @property
    def region(self) -> str | None:
        # "Jeju-si, Jeju-do" -> "Jeju-do"; "Kyoto" -> "Kyoto"
        return self.place_name.split(", ")[-1] if self.place_name else None


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


def find_home(points: list[Point]) -> tuple[float, float] | None:
    """Centre of the grid cell with photos on the most different days."""
    days, members = defaultdict(set), defaultdict(list)
    for p in points:
        if p.has_gps:
            cell = (round(p.latitude / HOME_CELL_DEGREES), round(p.longitude / HOME_CELL_DEGREES))
            days[cell].add(p.taken_at.date())
            members[cell].append(p)
    if not days:
        return None
    best = max(days, key=lambda c: (len(days[c]), len(members[c])))
    inside = members[best]
    return sum(p.latitude for p in inside) / len(inside), sum(p.longitude for p in inside) / len(inside)


def cluster(points: list[Point], home: tuple[float, float]) -> list[list[Point]]:
    """Group points (any order) into trips; see the module docstring."""
    trips: list[list[Point]] = []
    current: list[Point] | None = None
    waiting: list[Point] = []  # no-GPS photos after the last away photo: kept only if the trip goes on
    last_away: datetime | None = None
    away_count = 0

    def close() -> None:
        nonlocal current, waiting, away_count
        if current is not None and away_count >= MIN_PHOTOS:
            trips.append(current)
        current, waiting, away_count = None, [], 0

    for p in sorted(points, key=lambda p: (p.taken_at, p.id)):
        if not p.has_gps:
            if current is not None and p.taken_at - last_away <= MAX_GAP:
                waiting.append(p)
            continue
        if distance_km(p.latitude, p.longitude, *home) <= AWAY_KM:
            close()  # back home
            continue
        if current is None or p.taken_at - last_away > MAX_GAP:
            close()
            current = []
        current.extend(waiting)
        waiting = []
        current.append(p)
        last_away = p.taken_at
        away_count += 1
    close()
    return trips


def _zh_region(region: str) -> str:
    return REGION_ZH.get(region, region)


def trip_name(points: list[Point]) -> tuple[str, str | None, str | None]:
    """(name, main region, main country) for these photos."""
    start = min(p.taken_at for p in points)
    regions = Counter(p.region for p in points if p.region)
    countries = Counter(p.country_code for p in points if p.country_code)
    country = countries.most_common(1)[0][0] if countries else None
    if not regions:
        return f"{start:%Y-%m} 出遊", None, country
    total = sum(regions.values())
    main = [r for r, n in regions.most_common() if n / total >= 0.2]
    if len(main) > 2 and len(countries) == 1 and country in COUNTRY_ZH:
        place = COUNTRY_ZH[country]  # many regions of one country: name the country
    else:
        place = "、".join(_zh_region(r) for r in main[:2])
    return f"{start:%Y-%m} {place}", regions.most_common(1)[0][0], country


# --- database ------------------------------------------------------------------


@dataclass
class DetectReport:
    created: list[int] = field(default_factory=list)
    joined_locked: int = 0  # new photos added to trips the user edited
    home: tuple[float, float] | None = None


def _points(conn: psycopg.Connection, where: str = "TRUE", params: tuple = ()) -> list[Point]:
    rows = conn.execute(
        "SELECT id, taken_at, latitude, longitude, place_name, country_code FROM photos"
        f" WHERE taken_at IS NOT NULL AND trashed_at IS NULL AND {where} ORDER BY taken_at, id",
        params,
    ).fetchall()
    return [Point(*row) for row in rows]


def configured_home() -> tuple[float, float] | None:
    if settings.home_latitude is not None and settings.home_longitude is not None:
        return settings.home_latitude, settings.home_longitude
    return None


def _insert_trip(conn: psycopg.Connection, points: list[Point], locked: bool, name: str | None = None) -> int:
    auto_name, region, country = trip_name(points)
    trip_id = conn.execute(
        "INSERT INTO trips (name, started_at, ended_at, region, country_code, locked)"
        " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (name or auto_name, min(p.taken_at for p in points), max(p.taken_at for p in points), region, country, locked),
    ).fetchone()[0]
    conn.execute("UPDATE photos SET trip_id = %s WHERE id = ANY(%s)", (trip_id, [p.id for p in points]))
    return trip_id


def detect(conn: psycopg.Connection, home: tuple[float, float] | None = None) -> DetectReport:
    report = DetectReport()
    with conn.transaction():
        conn.execute("UPDATE photos SET trip_id = NULL WHERE trip_id IN (SELECT id FROM trips WHERE NOT locked)")
        conn.execute("DELETE FROM trips WHERE NOT locked")
        report.joined_locked = conn.execute(
            "UPDATE photos p SET trip_id = t.id FROM trips t"
            " WHERE t.locked AND p.trip_id IS NULL AND p.trashed_at IS NULL"
            " AND p.taken_at BETWEEN t.started_at AND t.ended_at"
        ).rowcount
        report.home = home or configured_home() or find_home(_points(conn))
        if report.home is None:
            return report  # no GPS anywhere: nothing to measure "away" from
        for points in cluster(_points(conn, "trip_id IS NULL"), report.home):
            report.created.append(_insert_trip(conn, points, locked=False))
    return report


class TripError(ValueError):
    pass


def _refresh_dates(conn: psycopg.Connection, trip_id: int) -> None:
    conn.execute(
        "UPDATE trips t SET started_at = s.first, ended_at = s.last FROM"
        " (SELECT min(taken_at) AS first, max(taken_at) AS last FROM photos WHERE trip_id = %s) s"
        " WHERE t.id = %s AND s.first IS NOT NULL",
        (trip_id, trip_id),
    )


def rename(conn: psycopg.Connection, trip_id: int, name: str) -> None:
    name = name.strip()
    if not 1 <= len(name) <= 80:
        raise TripError("name must be 1-80 characters")
    with conn.transaction():
        if conn.execute("UPDATE trips SET name = %s, locked = TRUE WHERE id = %s", (name, trip_id)).rowcount == 0:
            raise TripError("no such trip")


def merge(conn: psycopg.Connection, trip_ids: list[int]) -> int:
    """Join trips into the earliest one; it keeps its name and is locked."""
    with conn.transaction():
        rows = conn.execute(
            "SELECT id FROM trips WHERE id = ANY(%s) ORDER BY started_at, id", (trip_ids,)
        ).fetchall()
        if len(rows) != len(set(trip_ids)) or len(rows) < 2:
            raise TripError("give two or more existing trips")
        keep, others = rows[0][0], [r[0] for r in rows[1:]]
        conn.execute("UPDATE photos SET trip_id = %s WHERE trip_id = ANY(%s)", (keep, others))
        conn.execute("DELETE FROM trips WHERE id = ANY(%s)", (others,))
        conn.execute("UPDATE trips SET locked = TRUE WHERE id = %s", (keep,))
        _refresh_dates(conn, keep)
    return keep


def split(conn: psycopg.Connection, trip_id: int, at: datetime) -> int:
    """Photos taken at or after `at` become a new trip. Both are locked."""
    with conn.transaction():
        if conn.execute("SELECT 1 FROM trips WHERE id = %s", (trip_id,)).fetchone() is None:
            raise TripError("no such trip")
        later = _points(conn, "trip_id = %s AND taken_at >= %s", (trip_id, at))
        earlier = conn.execute(
            "SELECT count(*) FROM photos WHERE trip_id = %s AND (taken_at < %s OR taken_at IS NULL)", (trip_id, at)
        ).fetchone()[0]
        if not later or not earlier:
            raise TripError("both parts need at least one photo")
        new_id = _insert_trip(conn, later, locked=True)
        conn.execute("UPDATE trips SET locked = TRUE WHERE id = %s", (trip_id,))
        _refresh_dates(conn, trip_id)
    return new_id


def list_trips(conn: psycopg.Connection) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT t.id, t.name, t.started_at, t.ended_at, t.region, t.country_code, t.locked,"
            " count(p.id) AS photo_count,"
            # Cover: the sharpest still, else any photo.
            " (SELECT c.id FROM photos c WHERE c.trip_id = t.id AND c.trashed_at IS NULL"
            "   ORDER BY (c.media_type IN ('photo', 'live_photo')) DESC, c.sharpness DESC NULLS LAST, c.taken_at"
            "   LIMIT 1) AS cover_id"
            " FROM trips t LEFT JOIN photos p ON p.trip_id = t.id AND p.trashed_at IS NULL"
            " GROUP BY t.id ORDER BY t.started_at DESC"
        ).fetchall()


def get_trip(conn: psycopg.Connection, trip_id: int) -> dict | None:
    return next((t for t in list_trips(conn) if t["id"] == trip_id), None)


def trip_photo_ids(conn: psycopg.Connection, trip_id: int) -> list[int]:
    rows = conn.execute(
        "SELECT id FROM photos WHERE trip_id = %s AND trashed_at IS NULL ORDER BY taken_at NULLS LAST, id", (trip_id,)
    )
    return [r[0] for r in rows]


def find_trips(conn: psycopg.Connection, query: str) -> list[dict]:
    """Trips whose name, region or country matches the words of a query
    such as "濟州島", "Jeju", "2026-12" or "日本"."""
    words = [w for w in query.replace("的", " ").split() if w]
    found = []
    for trip in list_trips(conn):
        haystack = " ".join(
            filter(None, [trip["name"], trip["region"], trip["country_code"],
                          REGION_ZH.get(trip["region"] or ""), COUNTRY_ZH.get(trip["country_code"] or "")])
        ).lower()
        if all(w.lower() in haystack for w in words):
            found.append(trip)
    return found


MONTH = re.compile(r"(20\d{2})\s*(?:-|/|年)\s*(\d{1,2})")


def _place_keys(trip: dict) -> set[str]:
    keys = {trip["region"], REGION_ZH.get(trip["region"] or ""), COUNTRY_ZH.get(trip["country_code"] or "")}
    # The name's places, as the user may have renamed it: "2026-12 濟州島、首爾" -> 濟州島, 首爾
    keys |= set(re.split(r"[、,\s]+", MONTH.sub(" ", trip["name"])))
    return {k.lower() for k in keys if k and len(k) >= 2}


def match_text(conn: psycopg.Connection, text: str) -> list[dict]:
    """Trips a sentence talks about: "幫我剪濟州島的 Vlog", "best photos from Osaka 2026-10".
    A place of the trip must appear in the text; a month in the text must match too.
    Most recent first."""
    lowered = text.lower()
    month = MONTH.search(text)
    found = []
    for trip in list_trips(conn):
        if not any(key in lowered for key in _place_keys(trip)):
            continue
        if month and (trip["started_at"].year, trip["started_at"].month) != (int(month[1]), int(month[2])) \
                and (trip["ended_at"].year, trip["ended_at"].month) != (int(month[1]), int(month[2])):
            continue
        found.append(trip)
    return found


def main() -> None:
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    with connect() as conn:
        report = detect(conn)
        if report.home is None:
            print("No photos with GPS: cannot tell home from away.")
            return
        print(f"home ≈ {report.home[0]:.3f}, {report.home[1]:.3f}; new trips {len(report.created)},"
              f" photos added to edited trips {report.joined_locked}")
        for t in list_trips(conn):
            lock = " (edited)" if t["locked"] else ""
            print(f"#{t['id']}  {t['name']}{lock}  {t['started_at']:%m/%d}–{t['ended_at']:%m/%d}  {t['photo_count']} photos")


if __name__ == "__main__":
    main()
