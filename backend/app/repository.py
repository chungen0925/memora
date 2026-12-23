"""All SQL the API runs. Every value is a bound parameter: no string building."""

import psycopg
from psycopg.rows import dict_row

PHOTO_COLUMNS = "id, file_path, taken_at, place_name, ai_description AS description"


def get_photo(conn: psycopg.Connection, photo_id: int) -> dict | None:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(f"SELECT {PHOTO_COLUMNS} FROM photos WHERE id = %s", (photo_id,)).fetchone()


def get_photos(conn: psycopg.Connection, photo_ids: list[int]) -> list[dict]:
    """Photos in the order of photo_ids."""
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            f"SELECT {PHOTO_COLUMNS} FROM photos WHERE id = ANY(%s)", (photo_ids,)
        ).fetchall()
    by_id = {row["id"]: row for row in rows}
    return [by_id[i] for i in photo_ids if i in by_id]


def latest_photos(conn: psycopg.Connection, limit: int) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            f"SELECT {PHOTO_COLUMNS} FROM photos ORDER BY taken_at DESC NULLS LAST LIMIT %s", (limit,)
        ).fetchall()
