"""LangGraph agent that turns a question into a photo search and an answer.

classify -> query_sql | query_vector -> combine -> answer
                 ^                         |
                 +---- nothing found, relax once

- metadata: time / place / camera only -> SQL.
- semantic: what is in the picture -> vector search.
- mixed: SQL conditions filter first, then vector similarity ranks what is left.
  (Filtering first means a strict place or date never loses photos to a top-k cut.)
- Vector scores alone cannot tell "related" from "nearest of nothing related",
  so combine asks Claude which candidates really match.
"""

from collections.abc import Callable
from datetime import date
from typing import Literal, Protocol, TypedDict

import numpy as np
import psycopg
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from app import repository

MAX_RELAX = 1
VECTOR_TOP_K = 20


class SearchPlan(BaseModel):
    route: Literal["metadata", "semantic", "mixed"]
    date_from: str | None = Field(None, description="YYYY-MM-DD, inclusive")
    date_to: str | None = Field(None, description="YYYY-MM-DD, inclusive")
    country_code: str | None = Field(None, description="ISO 3166-1 alpha-2, e.g. JP")
    place: str | None = Field(None, description="City or prefecture in English, e.g. Kyoto")
    semantic_query: str | None = Field(None, description="What is in the picture, Traditional Chinese")
    note: str = Field(description="One short Traditional Chinese sentence: how this plan reads the question")

    def filters(self) -> repository.Filters:
        return repository.Filters(
            date_from=_parse_date(self.date_from),
            date_to=_parse_date(self.date_to),
            country_code=(self.country_code or "").upper()[:2] or None,
            place=self.place or None,
        )


class Judgement(BaseModel):
    matching_ids: list[int]


class Llm(Protocol):
    def plan(self, question: str, today: date, previous: SearchPlan | None) -> SearchPlan: ...
    def judge(self, query: str, candidates: list[dict]) -> list[int]: ...
    def answer(self, question: str, plan: SearchPlan, relaxed: bool, photos: list[dict]) -> str: ...


class State(TypedDict, total=False):
    question: str
    plan: SearchPlan
    attempts: int
    candidates: list[dict]
    photo_ids: list[int]
    answer: str


def _parse_date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def build_graph(
    conn: psycopg.Connection,
    llm: Llm,
    embed_query: Callable[[str], np.ndarray],
    today: Callable[[], date] = date.today,
):
    def classify(state: State) -> State:
        attempts = state.get("attempts", -1) + 1
        previous = state.get("plan") if attempts else None
        return {"plan": llm.plan(state["question"], today(), previous), "attempts": attempts}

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
        return {"answer": llm.answer(state["question"], state["plan"], relaxed, photos)}

    def pick_search(state: State) -> str:
        return "query_sql" if state["plan"].route == "metadata" else "query_vector"

    def found_or_relax(state: State) -> str:
        if not state["photo_ids"] and state["attempts"] < MAX_RELAX:
            return "classify"
        return "answer"

    graph = StateGraph(State)
    graph.add_node("classify", classify)
    graph.add_node("query_sql", query_sql)
    graph.add_node("query_vector", query_vector)
    graph.add_node("combine", combine)
    graph.add_node("answer", answer)
    graph.add_edge(START, "classify")
    graph.add_conditional_edges("classify", pick_search, ["query_sql", "query_vector"])
    graph.add_edge("query_sql", "combine")
    graph.add_edge("query_vector", "combine")
    graph.add_conditional_edges("combine", found_or_relax, ["classify", "answer"])
    graph.add_edge("answer", END)
    return graph.compile()
