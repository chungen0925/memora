"""Runs the real local model (downloaded once, then offline). Needs the database."""

import numpy as np
import pytest

from app.db import connect
from app.embedding import DIMENSIONS, embed_passages, embed_pending, embed_query

BEACH = "兩個人坐在沙灘上看海邊的夕陽。"
RAMEN = "一碗拉麵放在木頭吧台上，旁邊有筷子。"
MARKET = "晚上的夜市擠滿人，攤位在賣雞排和珍珠奶茶。"


@pytest.fixture
def conn():
    connection = connect()
    connection.execute("CREATE TEMP TABLE photos (LIKE public.photos INCLUDING ALL)")
    yield connection
    connection.rollback()
    connection.close()


def test_vectors_are_normalized_and_the_right_size():
    vectors = embed_passages([BEACH, RAMEN])
    assert vectors.shape == (2, DIMENSIONS)
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-4)


@pytest.mark.parametrize(
    "question, expected",
    [("有夕陽的海邊照", BEACH), ("吃麵的照片", RAMEN), ("台灣夜市小吃", MARKET)],
)
def test_question_is_closest_to_matching_description(question, expected):
    passages = [BEACH, RAMEN, MARKET]
    scores = embed_passages(passages) @ embed_query(question)
    assert passages[int(np.argmax(scores))] == expected


def test_embeds_only_labelled_photos_without_vectors(conn):
    conn.execute(
        "INSERT INTO photos (file_path, ai_description, ai_tags) VALUES"
        " ('test://beach', %s, '海邊 夕陽'), ('test://ramen', %s, '拉麵'), ('test://new', NULL, NULL)",
        (BEACH, RAMEN),
    )
    assert embed_pending(conn) == 2
    assert embed_pending(conn) == 0

    nearest = conn.execute(
        "SELECT file_path FROM photos WHERE embedding IS NOT NULL ORDER BY embedding <=> %s LIMIT 1",
        (embed_query("夕陽下的沙灘"),),
    ).fetchone()[0]
    assert nearest == "test://beach"
