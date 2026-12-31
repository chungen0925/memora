"""LangGraph agent that turns a question into a photo search and an answer.

classify -> query_sql | query_vector -> combine -> answer
   |             ^                         |
   |             +---- nothing found, relax once
   +-> make_vlog: "幫我剪濟州島的 Vlog" finds the trip and starts a vlog (app.vlog)

- metadata: time / place / camera / who is in it -> SQL.
- semantic: what is in the picture -> vector search.
- mixed: SQL conditions filter first, then vector similarity ranks what is left.
  (Filtering first means a strict place or date never loses photos to a top-k cut.)
- Vector scores alone cannot tell "related" from "nearest of nothing related",
  so combine asks Claude which candidates really match.
- Questions can be Chinese or English. The photo descriptions are Chinese, so
  the plan's semantic_query is always Chinese; the answer follows the question.
- People are names the user gave to faces (see app.faces). Relaxing never drops
  a person, and a name nobody gave yet is not worth relaxing for.
- vlog: the planner fills `trip` (and `place` in English); the trip is found
  by name, region or country (app.trips), the most recent if several match.
  Rendering is handed to `make_vlog`, so the web chat can run it in the
  background while the command line and A2A wait for the video.
- Follow-ups: the earlier turns (question + plan) go to the planner, which
  edits the last plan for "only the Tokyo ones" or starts fresh for a new topic.
"""

from collections.abc import Callable
from datetime import date
from typing import Literal, Protocol, TypedDict

import numpy as np
import psycopg
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from app import repository, trips

MAX_RELAX = 1
VECTOR_TOP_K = 20


class SearchPlan(BaseModel):
    route: Literal["metadata", "semantic", "mixed", "vlog"]
    date_from: str | None = Field(None, description="YYYY-MM-DD, inclusive")
    date_to: str | None = Field(None, description="YYYY-MM-DD, inclusive")
    country_code: str | None = Field(None, description="ISO 3166-1 alpha-2, e.g. JP")
    place: str | None = Field(None, description="City or prefecture in English, e.g. Kyoto")
    people: list[str] = Field(
        default_factory=list, description="Named people who must all be in the photo"
    )
    text: list[str] = Field(
        default_factory=list, description="Words written in the photo (sign, menu, ticket), as printed"
    )
    semantic_query: str | None = Field(None, description="What is in the picture, Traditional Chinese")
    trip: str | None = Field(None, description="vlog route: the trip's place or month as the user said it")
    orientation: Literal["vertical", "horizontal"] | None = Field(None, description="vlog route: vertical unless asked")
    note: str = Field(description="One short sentence in the question's language: how this plan reads it")

    def filters(self) -> repository.Filters:
        return repository.Filters(
            date_from=_parse_date(self.date_from),
            date_to=_parse_date(self.date_to),
            country_code=(self.country_code or "").upper()[:2] or None,
            place=self.place or None,
            people=tuple(dict.fromkeys(n.strip() for n in self.people if n.strip())),
            text=tuple(dict.fromkeys(t.strip() for t in self.text if t.strip())),
        )


class Judgement(BaseModel):
    matching_ids: list[int]


class Llm(Protocol):
    def plan(
        self,
        question: str,
        today: date,
        previous: SearchPlan | None,
        people: list[str],
        history: list[dict],
    ) -> SearchPlan: ...
    def judge(self, query: str, candidates: list[dict]) -> list[int]: ...
    def answer(
        self, question: str, plan: SearchPlan, relaxed: bool, photos: list[dict], people: list[str]
    ) -> str: ...


class State(TypedDict, total=False):
    question: str
    history: list[dict]  # earlier turns: {"question": ..., "plan": {...}}
    people: list[str]  # every name the user has given to a face
    plan: SearchPlan
    attempts: int
    candidates: list[dict]
    photo_ids: list[int]
    answer: str
    trip: dict | None  # vlog route: the trip used
    vlog: dict | None  # vlog route: what make_vlog returned


def _parse_date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _is_chinese(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def find_trip(conn: psycopg.Connection, plan: SearchPlan, question: str) -> list[dict]:
    for words in (plan.trip, plan.place):
        if words and (found := trips.find_trips(conn, words)):
            return found
    return trips.match_text(conn, question)


def vlog_answer(question: str, trip: dict | None, job: dict | None, matches: int, wanted: str | None) -> str:
    zh = _is_chinese(question)
    if trip is None:
        what = wanted or ("這趟" if zh else "that")
        return (f"找不到符合「{what}」的出遊。到「出遊」頁看看有哪些，或按「重新偵測」。" if zh
                else f"No trip matches \"{what}\". See the Trips page, or press Detect again there.")
    if job is None:
        return "這裡不能剪 Vlog。" if zh else "Vlogs cannot be made here."
    name, status = trip["name"], job["status"]
    vertical = job.get("orientation", "vertical") == "vertical"
    if status == "done":
        clips, seconds = job.get("clip_count", 0), round(job.get("duration_seconds") or 0)
        text = (f"剪好了：「{name}」{'直式' if vertical else '橫式'} Vlog，{clips} 段、{seconds} 秒。" if zh
                else f"Done: a {'vertical' if vertical else 'horizontal'} vlog of {name}, {clips} clips, {seconds} s.")
    elif status == "failed":
        text = f"「{name}」的 Vlog 剪輯失敗：{job.get('error')}" if zh else f"The vlog of {name} failed: {job.get('error')}"
    else:
        text = (f"開始剪「{name}」的{'直式' if vertical else '橫式'} Vlog：自動挑清楚、不重複的照片，剪好就能在下面播放。" if zh
                else f"Making a {'vertical' if vertical else 'horizontal'} vlog of {name} from its sharpest, "
                     "non-duplicate photos; it plays below when ready.")
    if matches > 1:
        text += f"（有 {matches} 趟符合，用的是最近的一趟。）" if zh else f" ({matches} trips match; this is the most recent.)"
    return text


def build_graph(
    conn: psycopg.Connection,
    llm: Llm,
    embed_query: Callable[[str], np.ndarray],
    today: Callable[[], date] = date.today,
    make_vlog: Callable[[int, str], dict] | None = None,
):
    def classify(state: State) -> State:
        attempts = state.get("attempts", -1) + 1
        previous = state.get("plan") if attempts else None
        people = state["people"] if "people" in state else repository.person_names(conn)
        plan = llm.plan(state["question"], today(), previous, people, state.get("history", []))
        if previous is not None:
            plan.people = previous.people  # who is in the photo is never relaxed
        return {"plan": plan, "attempts": attempts, "people": people}

    def query_sql(state: State) -> State:
        return {"candidates": repository.search_metadata(conn, state["plan"].filters())}

    def query_vector(state: State) -> State:
        plan = state["plan"]
        filters = plan.filters() if plan.route == "mixed" else repository.Filters()
        vector = embed_query(plan.semantic_query or state["question"])
        return {"candidates": repository.search_semantic(conn, vector, filters, VECTOR_TOP_K)}

    def combine(state: State) -> State:
        plan, candidates = state["plan"], state["candidates"]
        if plan.route == "metadata" or not candidates:
            return {"photo_ids": [c["id"] for c in candidates]}
        wanted = set(llm.judge(plan.semantic_query or state["question"], candidates))
        return {"photo_ids": [c["id"] for c in candidates if c["id"] in wanted]}

    def answer(state: State) -> State:
        photos = repository.get_photos(conn, state["photo_ids"])
        relaxed = state["attempts"] > 0
        return {
            "answer": llm.answer(state["question"], state["plan"], relaxed, photos, state["people"])
        }

    def make_vlog_node(state: State) -> State:
        plan, question = state["plan"], state["question"]
        found = find_trip(conn, plan, question)
        trip = found[0] if found else None
        job = make_vlog(trip["id"], plan.orientation or "vertical") if trip and make_vlog else None
        photo_ids = trips.trip_photo_ids(conn, trip["id"])[:20] if trip else []
        return {
            "trip": trip,
            "vlog": job,
            "photo_ids": photo_ids,
            "answer": vlog_answer(question, trip, job, len(found), plan.trip or plan.place),
        }

    def pick_search(state: State) -> str:
        route = state["plan"].route
        return {"metadata": "query_sql", "vlog": "make_vlog"}.get(route, "query_vector")

    def found_or_relax(state: State) -> str:
        known = {name.lower() for name in state["people"]}
        unknown = any(name.lower() not in known for name in state["plan"].people)
        if not state["photo_ids"] and state["attempts"] < MAX_RELAX and not unknown:
            return "classify"
        return "answer"

    graph = StateGraph(State)
    graph.add_node("classify", classify)
    graph.add_node("query_sql", query_sql)
    graph.add_node("query_vector", query_vector)
    graph.add_node("combine", combine)
    graph.add_node("answer", answer)
    graph.add_node("make_vlog", make_vlog_node)
    graph.add_edge(START, "classify")
    graph.add_conditional_edges("classify", pick_search, ["query_sql", "query_vector", "make_vlog"])
    graph.add_edge("make_vlog", END)
    graph.add_edge("query_sql", "combine")
    graph.add_edge("query_vector", "combine")
    graph.add_conditional_edges("combine", found_or_relax, ["classify", "answer"])
    graph.add_edge("answer", END)
    return graph.compile()
