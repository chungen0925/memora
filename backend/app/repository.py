"""All SQL the API runs. Every value is a bound parameter: no string building
with user input. Only fixed SQL fragments from this file are joined together."""

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import psycopg
from psycopg.rows import dict_row

PHOTO_COLUMNS = "id, file_path, taken_at, place_name, country_code, ai_description AS description"
CANDIDATE_COLUMNS = "id, ai_description AS description, ai_tags AS tags"


@dataclass(frozen=True)
class Filters:
    date_from: date | None = None
    date_to: date | None = None  # inclusive
    country_code: str | None = None
    place: str | None = None

    def where(self) -> tuple[list[str], list]:
        clauses, params = [], []
        if self.date_from:
            clauses.append("taken_at >= %s")
            params.append(self.date_from)
        if self.date_to:
            clauses.append("taken_at < %s")
            params.append(self.date_to + timedelta(days=1))
        if self.country_code:
            clauses.append("country_code = %s")
            params.append(self.country_code)
        if self.place:
            clauses.append("place_name ILIKE %s ESCAPE '\\'")
            escaped = self.place.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.append(f"%{escaped}%")
        return clauses, params


def _query(conn: psycopg.Connection, sql: str, params) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(sql, params).fetchall()


def search_metadata(conn: psycopg.Connection, filters: Filters, limit: int = 50) -> list[dict]:
    clauses, params = filters.where()
    where = " AND ".join(clauses) or "TRUE"
    return _query(
        conn,
        f"SELECT {CANDIDATE_COLUMNS} FROM photos WHERE {where}"
        " ORDER BY taken_at DESC NULLS LAST LIMIT %s",
        [*params, limit],
    )


def search_semantic(
    conn: psycopg.Connection, vector: np.ndarray, filters: Filters, limit: int
) -> list[dict]:
    """Apply the filters first, then rank what is left by cosine distance."""
    clauses, params = filters.where()
    where = " AND ".join(["embedding IS NOT NULL", *clauses])
    return _query(
        conn,
        f"SELECT {CANDIDATE_COLUMNS} FROM photos WHERE {where}"
        " ORDER BY embedding <=> %s LIMIT %s",
        [*params, vector, limit],
    )


def get_photo(conn: psycopg.Connection, photo_id: int) -> dict | None:
    rows = _query(conn, f"SELECT {PHOTO_COLUMNS} FROM photos WHERE id = %s", (photo_id,))
    return rows[0] if rows else None


def get_photos(conn: psycopg.Connection, photo_ids: list[int]) -> list[dict]:
    """Photos in the order of photo_ids."""
    rows = _query(conn, f"SELECT {PHOTO_COLUMNS} FROM photos WHERE id = ANY(%s)", (photo_ids,))
    by_id = {row["id"]: row for row in rows}
    return [by_id[i] for i in photo_ids if i in by_id]
