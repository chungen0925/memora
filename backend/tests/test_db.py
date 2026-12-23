"""Needs the database running: docker compose up -d --wait"""

import numpy as np
import psycopg
import pytest

from app.db import connect


@pytest.fixture
def conn():
    connection = connect()
    yield connection
    connection.rollback()  # tests never leave rows behind
    connection.close()


def insert(conn, path, country, vector):
    conn.execute(
        "INSERT INTO photos (file_path, country_code, embedding) VALUES (%s, %s, %s)",
        (path, country, vector),
    )


def test_filter_then_rank_by_similarity(conn):
    a, b = np.zeros(384), np.zeros(384)
    a[0], b[1] = 1, 1
    insert(conn, "test://far", "JP", b)
    insert(conn, "test://near", "JP", a)
    insert(conn, "test://other-country", "TW", a)

    rows = conn.execute(
        "SELECT file_path FROM photos"
        " WHERE country_code = %s AND file_path LIKE 'test://%%'"
        " ORDER BY embedding <=> %s",
        ("JP", a),
    ).fetchall()

    assert [r[0] for r in rows] == ["test://near", "test://far"]


def test_file_path_is_unique(conn):
    insert(conn, "test://dup", "JP", np.ones(384))
    with pytest.raises(psycopg.errors.UniqueViolation):
        insert(conn, "test://dup", "JP", np.ones(384))
