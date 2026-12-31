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
    for table in ("photos", "persons", "faces"):
        connection.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")
    for path, taken, cc, place, desc, vec in PHOTOS:
        connection.execute(
            "INSERT INTO photos (file_path, taken_at, country_code, place_name, ai_description, ai_tags, embedding)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (path, taken, cc, place, desc, desc, vec),
        )
    mom = connection.execute("INSERT INTO persons (name) VALUES ('媽媽') RETURNING id").fetchone()[0]
    for path in ("kyoto-food", "hawaii-beach"):
        connection.execute(
            "INSERT INTO faces (photo_id, box_x, box_y, box_w, box_h, score, embedding, person_id)"
            " SELECT id, 0, 0, 0.1, 0.1, 0.9, %s, %s FROM photos WHERE file_path = %s",
            (np.ones(128), mom, path),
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

    def plan(self, question, today, previous, people, history):
        self.calls.append(("plan", previous is not None))
        self.people = people
        self.history = history
        return self.plans.pop(0)

    def judge(self, query, candidates):
        self.calls.append(("judge", len(candidates)))
        return [c["id"] for c in candidates if self.keyword in c["description"]]

    def answer(self, question, plan, relaxed, photos, people):
        self.calls.append(("answer", relaxed))
        return f"{len(photos)} photos"


def fake_embed(text):
    return {"海邊": BEACH, "食物": FOOD}.get(text, STREET)


def run(conn, llm, question="q", history=None):
    graph = build_graph(conn, llm, fake_embed, today=lambda: date(2026, 12, 24))
    return graph.invoke({"question": question, "history": history or []})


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


def test_person_filter_finds_photos_with_that_face(conn):
    llm = FakeLlm(SearchPlan(route="metadata", people=["媽媽"], note=""))
    state = run(conn, llm)
    assert set(paths(conn, state["photo_ids"])) == {"kyoto-food", "hawaii-beach"}
    assert llm.people == ["媽媽"]  # Claude is told which names exist


def test_person_name_matches_case_insensitively_and_combines_with_place(conn):
    llm = FakeLlm(SearchPlan(route="metadata", people=["媽媽"], country_code="JP", note=""))
    assert paths(conn, run(conn, llm)["photo_ids"]) == ["kyoto-food"]


def test_relaxing_keeps_the_person(conn):
    strict = SearchPlan(route="metadata", people=["媽媽"], date_from="2025-01-01", date_to="2025-12-31", note="")
    dropped = SearchPlan(route="metadata", note="不限年份")  # Claude forgot the person
    state = run(conn, FakeLlm(strict, dropped))
    assert state["attempts"] == 1
    assert state["plan"].people == ["媽媽"]
    assert set(paths(conn, state["photo_ids"])) == {"kyoto-food", "hawaii-beach"}


def test_unknown_person_is_not_relaxed(conn):
    llm = FakeLlm(SearchPlan(route="metadata", people=["Grandpa"], note=""))
    state = run(conn, llm)
    assert state["photo_ids"] == [] and state["attempts"] == 0
    assert [c[0] for c in llm.calls] == ["plan", "answer"]


def test_photos_carry_the_names_of_people_in_them(conn):
    from app.repository import get_photos

    ids = [row[0] for row in conn.execute("SELECT id FROM photos ORDER BY file_path")]
    people = {p["file_path"]: p["people"] for p in get_photos(conn, ids)}
    assert people["kyoto-food"] == ["媽媽"] and people["tokyo-food"] == []


def test_follow_up_passes_earlier_turns_to_the_planner(conn):
    history = [{"question": "在日本拍的食物照片", "plan": {"route": "mixed", "country_code": "JP"}}]
    llm = FakeLlm(SearchPlan(route="mixed", country_code="JP", place="Tokyo", semantic_query="食物", note=""))
    state = run(conn, llm, question="只要東京的", history=history)
    assert llm.history == history
    assert set(paths(conn, state["photo_ids"])) == {"tokyo-food", "tokyo-street"}


def test_history_prompt_lists_earlier_conditions_without_notes():
    from app.claude import _plan_fields

    plan = {"route": "mixed", "country_code": "JP", "place": None, "people": [], "note": "free text", "semantic_query": "食物"}
    assert _plan_fields(plan) == {"route": "mixed", "country_code": "JP", "semantic_query": "食物"}
    assert _plan_fields(None) == {}


def test_text_condition_finds_the_photo_with_those_words(conn):
    conn.execute("UPDATE photos SET ocr_text = 'LOTTERIA' WHERE file_path = 'tokyo-food'")
    llm = FakeLlm(SearchPlan(route="metadata", text=["Lotteria"], note=""))
    state = run(conn, llm)
    assert paths(conn, state["photo_ids"]) == ["tokyo-food"]


# --- vlog route ----------------------------------------------------------------


@pytest.fixture
def trip_conn(conn):
    conn.execute("CREATE TEMP TABLE trips (LIKE public.trips INCLUDING ALL)")
    for name, region, cc, start in (("2026-12 濟州島", "Jeju-do", "KR", datetime(2026, 12, 29)),
                                    ("2025-12 濟州島", "Jeju-do", "KR", datetime(2025, 12, 20)),
                                    ("2025-07 東京", "Tokyo", "JP", datetime(2025, 7, 13))):
        trip = conn.execute(
            "INSERT INTO trips (name, started_at, ended_at, region, country_code) VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (name, start, start, region, cc),
        ).fetchone()[0]
        if region == "Tokyo":
            conn.execute("UPDATE photos SET trip_id = %s WHERE place_name = 'Tokyo'", (trip,))
    return conn


def run_vlog(conn, plan, question):
    started = []

    def make_vlog(trip_id, orientation):
        started.append((trip_id, orientation))
        return {"id": 1, "status": "queued", "orientation": orientation}

    graph = build_graph(conn, FakeLlm(plan), fake_embed, today=lambda: date(2026, 12, 24), make_vlog=make_vlog)
    return graph.invoke({"question": question, "history": []}), started


def test_vlog_route_finds_the_trip_and_starts_the_video(trip_conn):
    plan = SearchPlan(route="vlog", trip="東京", place="Tokyo", orientation="horizontal", note="")
    state, started = run_vlog(trip_conn, plan, "幫我剪東京的 Vlog，橫式")
    assert state["trip"]["name"] == "2025-07 東京" and started == [(state["trip"]["id"], "horizontal")]
    assert sorted(paths(trip_conn, state["photo_ids"])) == ["tokyo-food", "tokyo-street"]
    assert state["answer"].startswith("開始剪「2025-07 東京」的橫式 Vlog")


def test_vlog_route_uses_the_most_recent_matching_trip(trip_conn):
    state, started = run_vlog(trip_conn, SearchPlan(route="vlog", trip="濟州島", note=""), "make a vlog of Jeju")
    assert state["trip"]["name"] == "2026-12 濟州島" and started[0][1] == "vertical"
    assert "2 trips match" in state["answer"]


def test_vlog_route_without_a_matching_trip_says_so(trip_conn):
    state, started = run_vlog(trip_conn, SearchPlan(route="vlog", trip="冰島", place="Iceland", note=""), "剪冰島的 Vlog")
    assert started == [] and state["trip"] is None and "找不到符合「冰島」的出遊" in state["answer"]


def test_trip_found_from_the_sentence_when_the_plan_misses_it(trip_conn):
    from app import trips

    assert [t["name"] for t in trips.match_text(trip_conn, "幫我剪 2025年12月 濟州島的影片")] == ["2025-12 濟州島"]
    assert [t["name"] for t in trips.match_text(trip_conn, "best photos of tokyo")] == ["2025-07 東京"]
    assert trips.match_text(trip_conn, "照片裡有人在剪頭髮") == []
