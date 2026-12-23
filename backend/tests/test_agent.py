"""Graph routing and SQL with a fake Claude and fake vectors. No API calls."""

from datetime import date, datetime

import numpy as np
import pytest

from app.agent import SearchPlan, build_graph
from app.db import connect
from app.repository import Filters, search_metadata

DIM = 384


def unit(axis: int) -> np.ndarray:
    v = np.zeros(DIM)
    v[axis] = 1
    return v


BEACH, FOOD, STREET = unit(0), unit(1), unit(2)
PHOTOS = [
    # path, taken_at, country, place, description, vector
    ("kyoto-food", datetime(2023, 11, 3), "JP", "Kyoto", "京都的拉麵", FOOD),
    ("tokyo-street", datetime(2025, 7, 13), "JP", "Tokyo", "澀谷十字路口", STREET),
    ("tokyo-food", datetime(2025, 6, 1), "JP", "Tokyo", "東京的壽司", FOOD),
    ("hawaii-beach", datetime(2020, 12, 31), "US", "Honolulu, Hawaii", "海邊夕陽", BEACH),
    ("taipei-food", datetime(2025, 8, 31, 23, 59), "TW", "Taipei", "夜市小吃", FOOD),
    ("no-gps", datetime(2025, 7, 1), None, None, "沒有 GPS 的海邊", BEACH),
]


@pytest.fixture
def conn():
    connection = connect()
    connection.execute("CREATE TEMP TABLE photos (LIKE public.photos INCLUDING ALL)")
    for path, taken, cc, place, desc, vec in PHOTOS:
        connection.execute(
            "INSERT INTO photos (file_path, taken_at, country_code, place_name, ai_description, ai_tags, embedding)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (path, taken, cc, place, desc, desc, vec),
        )
    yield connection
    connection.rollback()
    connection.close()


def paths(conn, ids):
    rows = conn.execute("SELECT id, file_path FROM photos WHERE id = ANY(%s)", (ids,)).fetchall()
    by_id = dict(rows)
    return [by_id[i] for i in ids]


class FakeLlm:
    """Returns the queued plans in order; judges by a keyword in the description."""

    def __init__(self, *plans: SearchPlan, keyword: str = ""):
        self.plans = list(plans)
        self.keyword = keyword
        self.calls = []

    def plan(self, question, today, previous):
        self.calls.append(("plan", previous is not None))
        return self.plans.pop(0)

    def judge(self, query, candidates):
        self.calls.append(("judge", len(candidates)))
        return [c["id"] for c in candidates if self.keyword in c["description"]]

    def answer(self, question, plan, relaxed, photos):
        self.calls.append(("answer", relaxed))
        return f"{len(photos)} photos"


def fake_embed(text):
    return {"海邊": BEACH, "食物": FOOD}.get(text, STREET)


def run(conn, llm, question="q"):
    graph = build_graph(conn, llm, fake_embed, today=lambda: date(2026, 12, 24))
    return graph.invoke({"question": question})


def test_metadata_route_uses_sql_only_and_includes_whole_last_day(conn):
    llm = FakeLlm(SearchPlan(route="metadata", date_from="2025-06-01", date_to="2025-08-31", note=""))
    state = run(conn, llm)
    assert set(paths(conn, state["photo_ids"])) == {"tokyo-street", "tokyo-food", "taipei-food", "no-gps"}
    assert [c[0] for c in llm.calls] == ["plan", "answer"]  # no judge for SQL results


def test_semantic_route_ignores_filters_and_lets_claude_judge(conn):
    llm = FakeLlm(SearchPlan(route="semantic", semantic_query="海邊", country_code="JP", note=""), keyword="海邊")
    state = run(conn, llm)
    assert set(paths(conn, state["photo_ids"])) == {"hawaii-beach", "no-gps"}
    assert ("judge", len(PHOTOS)) in llm.calls


def test_mixed_route_filters_before_ranking(conn):
    llm = FakeLlm(SearchPlan(route="mixed", country_code="JP", semantic_query="食物", note=""), keyword="")
    state = run(conn, llm)
    # Only Japanese photos reach the judge, nearest (food) first.
    found = paths(conn, state["photo_ids"])
    assert set(found[:2]) == {"kyoto-food", "tokyo-food"}
    assert set(found) == {"kyoto-food", "tokyo-food", "tokyo-street"}


def test_empty_result_relaxes_once(conn):
    strict = SearchPlan(route="metadata", place="Kyoto", date_from="2025-01-01", date_to="2025-12-31", note="")
    relaxed = SearchPlan(route="metadata", place="Kyoto", note="不限年份")
    llm = FakeLlm(strict, relaxed)
    state = run(conn, llm)
    assert paths(conn, state["photo_ids"]) == ["kyoto-food"]
    assert state["attempts"] == 1
    assert llm.calls == [("plan", False), ("plan", True), ("answer", True)]


def test_relaxes_at_most_once(conn):
    nothing = SearchPlan(route="metadata", country_code="FR", note="")
    llm = FakeLlm(nothing, nothing)
    state = run(conn, llm)
    assert state["photo_ids"] == [] and state["attempts"] == 1
    assert [c[0] for c in llm.calls] == ["plan", "plan", "answer"]


def test_place_filter_treats_wildcards_as_text(conn):
    assert search_metadata(conn, Filters(place="%")) == []
    assert len(search_metadata(conn, Filters(place="hawaii"))) == 1


def test_bad_dates_from_claude_are_ignored():
    plan = SearchPlan(route="metadata", date_from="summer", date_to="2025-02-30", country_code="jpn", note="")
    assert plan.filters() == Filters(country_code="JP")
