"""All SQL the API runs. Every value is a bound parameter: no string building
with user input. Only fixed SQL fragments from this file are joined together."""

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import psycopg
from psycopg.rows import dict_row

PEOPLE_IN_PHOTO = (
    "ARRAY(SELECT DISTINCT p.name FROM faces f JOIN persons p ON p.id = f.person_id"
    " WHERE f.photo_id = photos.id ORDER BY p.name) AS people"
)
PHOTO_COLUMNS = (
    "id, file_path, taken_at, place_name, country_code, media_type, ai_description AS description, ocr_text, "
    + PEOPLE_IN_PHOTO
)
CANDIDATE_COLUMNS = "id, ai_description AS description, ai_tags AS tags, ocr_text, " + PEOPLE_IN_PHOTO


@dataclass(frozen=True)
class Filters:
    date_from: date | None = None
    date_to: date | None = None  # inclusive
    country_code: str | None = None
    place: str | None = None
    people: tuple[str, ...] = ()  # every one of them must be in the photo
    text: tuple[str, ...] = ()  # words that must appear in the photo (signs, menus...)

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
        for name in self.people:
            clauses.append(
                "EXISTS (SELECT 1 FROM faces f JOIN persons p ON p.id = f.person_id"
                " WHERE f.photo_id = photos.id AND lower(p.name) = lower(%s))"
            )
            params.append(name)
        for words in self.text:
            # Same normalisation as the generated ocr_norm column: lower case, no spaces.
            needle = "".join(words.lower().split())
            clauses.append("ocr_norm LIKE %s ESCAPE '\\'")
            escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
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
        f"SELECT {CANDIDATE_COLUMNS} FROM photos WHERE trashed_at IS NULL AND {where}"
        " ORDER BY taken_at DESC NULLS LAST LIMIT %s",
        [*params, limit],
    )


def search_semantic(
    conn: psycopg.Connection, vector: np.ndarray, filters: Filters, limit: int
) -> list[dict]:
    """Apply the filters first, then rank what is left by cosine distance."""
    clauses, params = filters.where()
    where = " AND ".join(["embedding IS NOT NULL", "trashed_at IS NULL", *clauses])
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


def person_names(conn: psycopg.Connection) -> list[str]:
    return [row[0] for row in conn.execute("SELECT name FROM persons ORDER BY name")]


def list_people(conn: psycopg.Connection) -> list[dict]:
    """Named people, each with the clearest face to show."""
    return _query(
        conn,
        """
        SELECT p.id, p.name, count(*) AS face_count, count(DISTINCT f.photo_id) AS photo_count,
               (array_agg(f.id ORDER BY f.score DESC))[1] AS face_id,
               array_agg(f.id ORDER BY f.score DESC) AS face_ids
        FROM persons p JOIN faces f ON f.person_id = p.id
        JOIN photos ph ON ph.id = f.photo_id AND ph.trashed_at IS NULL
        GROUP BY p.id ORDER BY photo_count DESC, p.name
        """,
        (),
    )


def list_unnamed_groups(conn: psycopg.Connection) -> list[dict]:
    """Groups of look-alike faces that have no name yet, biggest first."""
    return _query(
        conn,
        """
        SELECT cluster AS id, array_agg(id ORDER BY score DESC) AS face_ids,
               count(DISTINCT photo_id) AS photo_count
        FROM faces WHERE person_id IS NULL AND cluster IS NOT NULL
          AND photo_id IN (SELECT id FROM photos WHERE trashed_at IS NULL)
        GROUP BY cluster ORDER BY photo_count DESC, cluster
        """,
        (),
    )


def get_face(conn: psycopg.Connection, face_id: int) -> dict | None:
    rows = _query(
        conn,
        "SELECT id, photo_id, box_x, box_y, box_w, box_h FROM faces WHERE id = %s",
        (face_id,),
    )
    return rows[0] if rows else None


def text_lines(conn: psycopg.Connection, photo_id: int) -> tuple[str | None, list[dict]]:
    """The engine that read the photo and its lines of text, in reading order."""
    engine = conn.execute("SELECT ocr_engine FROM photos WHERE id = %s", (photo_id,)).fetchone()
    lines = _query(
        conn,
        "SELECT content, polygon, confidence FROM photo_text_lines WHERE photo_id = %s ORDER BY line_no",
        (photo_id,),
    )
    return (engine[0] if engine else None), lines
