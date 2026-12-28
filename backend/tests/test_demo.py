"""Acceptance tests: the four demo questions from the spec, end to end,
each asked in Chinese and in English. The answer must be in the question's language.

They call the real Claude API (a few cents in total) and need the photo
library ingested, so they only run on request:

    uv run pytest -m demo
"""

import re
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


def in_language(answer: str, lang: str) -> bool:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", answer))
    latin = len(re.findall(r"[A-Za-z]", answer))
    return cjk > latin if lang == "zh" else latin > 4 * cjk


def ask(conn, claude, question: str, lang: str):
    result = services.chat(conn, claude, question)
    assert in_language(result.answer, lang), result.answer
    return result


@pytest.mark.parametrize("lang, question", [("zh", "2025 年夏天拍的照片"), ("en", "Photos from summer 2025")])
def test_1_metadata_time_range(conn, claude, lang, question):
    result = ask(conn, claude, question, lang)
    assert result.route == "metadata"
    assert result.photos, result.answer
    for photo in result.photos:
        assert datetime(2025, 6, 1) <= photo.taken_at < datetime(2025, 9, 1)


@pytest.mark.parametrize("lang, question", [("zh", "有夕陽的海邊照"), ("en", "Beach at sunset")])
def test_2_semantic_sunset_beach(conn, claude, lang, question):
    result = ask(conn, claude, question, lang)
    assert result.route == "semantic"
    assert result.photos, result.answer
    for text in tags(conn, result.photos).values():
        assert any(word in text for word in ("夕陽", "日落", "黃昏")), text


@pytest.mark.parametrize("lang, question", [("zh", "在日本拍的食物照片"), ("en", "Food photos taken in Japan")])
def test_3_mixed_place_and_content(conn, claude, lang, question):
    result = ask(conn, claude, question, lang)
    assert result.route == "mixed"
    assert len(result.photos) >= 2, result.answer
    assert set(countries(conn, result.photos).values()) == {"JP"}
    for text in tags(conn, result.photos).values():
        assert any(word in text for word in ("食", "吃", "餐", "攤", "麵", "漢堡", "壽司", "小吃")), text


@pytest.mark.parametrize(
    "lang, question, words",
    [
        ("zh", "2025 年在京都拍的照片", ("放寬", "找不到", "沒有找到")),
        ("en", "Photos taken in Kyoto in 2025", ("relax", "couldn't", "could not", "no photos", "broaden", "expand", "any year")),
    ],
)
def test_4_relaxes_when_nothing_matches(conn, claude, lang, question, words):
    result = ask(conn, claude, question, lang)
    assert result.relaxed
    assert result.photos, result.answer
    assert all("Kyoto" in (p.place_name or "") for p in result.photos)
    assert any(word in result.answer.lower() for word in words), result.answer
