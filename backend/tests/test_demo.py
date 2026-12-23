"""Acceptance tests: the four demo questions from the spec, end to end.

They call the real Claude API (a few cents in total) and need the photo
library ingested, so they only run on request:

    uv run pytest -m demo
"""

from datetime import datetime

import anthropic
import pytest

from app import services
from app.db import connect

pytestmark = pytest.mark.demo


@pytest.fixture(scope="module")
def claude():
    return anthropic.Anthropic()


@pytest.fixture
def conn():
    with connect() as connection:
        yield connection


def countries(conn, photos):
    rows = conn.execute(
        "SELECT id, country_code FROM photos WHERE id = ANY(%s)", ([p.id for p in photos],)
    ).fetchall()
    return dict(rows)


def tags(conn, photos):
    rows = conn.execute(
        "SELECT id, coalesce(ai_tags, '') || ' ' || coalesce(ai_description, '') FROM photos WHERE id = ANY(%s)",
        ([p.id for p in photos],),
    ).fetchall()
    return dict(rows)


def test_1_metadata_time_range(conn, claude):
    result = services.chat(conn, claude, "2025 年夏天拍的照片")
    assert result.route == "metadata"
    assert result.photos, result.answer
    for photo in result.photos:
        assert datetime(2025, 6, 1) <= photo.taken_at < datetime(2025, 9, 1)


def test_2_semantic_sunset_beach(conn, claude):
    result = services.chat(conn, claude, "有夕陽的海邊照")
    assert result.route == "semantic"
    assert result.photos, result.answer
    for text in tags(conn, result.photos).values():
        assert any(word in text for word in ("夕陽", "日落", "黃昏")), text


def test_3_mixed_place_and_content(conn, claude):
    result = services.chat(conn, claude, "在日本拍的食物照片")
    assert result.route == "mixed"
    assert len(result.photos) >= 2, result.answer
    assert set(countries(conn, result.photos).values()) == {"JP"}
    for text in tags(conn, result.photos).values():
        assert any(word in text for word in ("食", "吃", "餐", "攤", "麵", "漢堡", "壽司", "小吃")), text


def test_4_relaxes_when_nothing_matches(conn, claude):
    result = services.chat(conn, claude, "2025 年在京都拍的照片")
    assert result.relaxed
    assert result.photos, result.answer
    assert all("Kyoto" in (p.place_name or "") for p in result.photos)
    assert any(word in result.answer for word in ("放寬", "找不到", "沒有找到"))
