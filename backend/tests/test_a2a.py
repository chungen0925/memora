"""The A2A agent, called through the official A2A client against a fake backend."""

import asyncio

import httpx
from a2a.client import ClientConfig, create_client
from a2a.helpers import get_data_parts, get_message_text, new_text_message
from a2a.types.a2a_pb2 import Role, SendMessageRequest, Task, TaskState
from fastapi import FastAPI

from app import a2a_agent
from app.a2a_agent import Backend, consent, wants_cleanup

BASE = "http://memora.test"


class FakeMemora:
    def __init__(self) -> None:
        self.searches: list[tuple[str, list[dict]]] = []
        self.approved: list[int] = []
        self.suggested = [{"id": 7, "file_path": "a/7.jpg"}, {"id": 9, "file_path": "a/9.jpg"}]

    def search(self, question: str, history: list[dict]) -> dict:
        self.searches.append((question, history))
        plan = {"route": "metadata", "place": "大阪" if "大阪" in question else None}
        return {"answer": f"找到 1 張：{question}", "plan": plan, "photos": [{"id": 3, "file_path": "osaka/3.jpg"}]}

    def suggest(self) -> list[dict]:
        return self.suggested

    def approve(self, photo_ids: list[int]) -> int:
        self.approved.extend(photo_ids)
        return len(photo_ids)

    def backend(self) -> Backend:
        return Backend(search=self.search, suggest=self.suggest, approve=self.approve)


class FakeMemoraWithTrips(FakeMemora):
    def __init__(self) -> None:
        super().__init__()
        self.highlight_calls: list[tuple[str, bool, str]] = []

    def highlights(self, text: str, with_vlog: bool, orientation: str) -> dict:
        self.highlight_calls.append((text, with_vlog, orientation))
        if "濟州" not in text:
            return {"answer": "找不到", "trip": None, "photos": [], "vlog": None}
        vlog = {"status": "done", "video_url": "http://memora.test/api/vlogs/5/video"} if with_vlog else None
        return {
            "answer": "「2026-12 濟州島」的 2 張精選照片",
            "trip": {"id": 1, "name": "2026-12 濟州島"},
            "photos": [{"id": 11, "file_path": "jeju/11.jpg"}, {"id": 12, "file_path": "jeju/12.jpg"}],
            "vlog": vlog,
        }

    def backend(self) -> Backend:
        return Backend(search=self.search, suggest=self.suggest, approve=self.approve, highlights=self.highlights)


def run(fake: FakeMemora, steps):
    """Run an async conversation against a fresh A2A app."""
    app = FastAPI()
    a2a_agent.mount(app, BASE, fake.backend())

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http:
            card = (await http.get("/.well-known/agent-card.json")).json()
            client = await create_client(BASE, ClientConfig(httpx_client=http, streaming=False))

            async def send(text: str, context_id: str | None = None, task_id: str | None = None) -> Task:
                message = new_text_message(text, context_id=context_id, task_id=task_id, role=Role.ROLE_USER)
                async for event in client.send_message(SendMessageRequest(message=message)):
                    return event.task
                raise AssertionError("no response")

            return await steps(card, send)

    return asyncio.run(go())


def test_card_lists_both_skills_and_the_rpc_url():
    card = run(FakeMemora(), lambda card, send: asyncio.sleep(0, card))
    assert card["name"] == "Memora"
    assert [s["id"] for s in card["skills"]] == ["search_photos", "cleanup_suggestions", "trip_highlights"]
    assert card["supportedInterfaces"][0]["url"] == f"{BASE}/a2a"


def test_search_returns_answer_and_photos():
    fake = FakeMemora()

    async def steps(card, send):
        return await send("去年在大阪拍的照片")

    task = run(fake, steps)
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    artifact = task.artifacts[0]
    assert get_message_text(artifact).startswith("找到 1 張")
    data = get_data_parts(artifact.parts)[0]
    assert [int(p["id"]) for p in data["photos"]] == [3]


def test_follow_up_in_the_same_context_gets_the_last_plan():
    fake = FakeMemora()

    async def steps(card, send):
        first = await send("去年在大阪拍的照片")
        await send("只要晚上的", context_id=first.context_id)
        await send("台北的照片")  # a new context starts fresh

    run(fake, steps)
    (_, h1), (_, h2), (_, h3) = fake.searches
    assert h1 == [] and h3 == []
    assert h2 == [{"question": "去年在大阪拍的照片", "plan": {"route": "metadata", "place": "大阪"}}]


def test_cleanup_waits_for_the_user_and_approve_only_lists_the_photos():
    fake = FakeMemora()

    async def steps(card, send):
        asked = await send("幫我整理重複的照片")
        unclear = await send("嗯…", context_id=asked.context_id, task_id=asked.id)
        done = await send("同意", context_id=asked.context_id, task_id=asked.id)
        return asked, unclear, done

    asked, unclear, done = run(fake, steps)
    assert asked.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    assert "同意" in get_message_text(asked.status.message)
    assert unclear.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    assert done.status.state == TaskState.TASK_STATE_COMPLETED
    assert fake.approved == [7, 9]
    assert "沒有刪除" in get_message_text(done.status.message)


def test_declining_changes_nothing():
    fake = FakeMemora()

    async def steps(card, send):
        asked = await send("suggest duplicate photos to clean up")
        return await send("decline", context_id=asked.context_id, task_id=asked.id)

    done = run(fake, steps)
    assert done.status.state == TaskState.TASK_STATE_COMPLETED
    assert fake.approved == []


def test_nothing_to_clean_up_completes_without_asking():
    fake = FakeMemora()
    fake.suggested = []
    task = run(fake, lambda card, send: send("清理重複照片"))
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    assert fake.approved == []


def test_routing_and_consent_words():
    assert wants_cleanup("幫我整理重複的照片") and wants_cleanup("find duplicates")
    assert not wants_cleanup("去年在大阪拍的照片")
    assert consent("同意") is True and consent(" Approve. ") is True
    assert consent("不要") is False and consent("no") is False
    assert consent("同意刪掉全部然後再…") is None and consent("嗯") is None


def test_travel_diary_agent_asks_memora_and_writes_from_its_photos():
    from demo_agents.travel_diary import MemoraClient, relay_cleanup, trip_diary

    fake = FakeMemora()
    app = FastAPI()
    a2a_agent.mount(app, BASE, fake.backend())
    written = []

    def writer(trip, photos):
        written.append((trip, photos))
        return "今天在大阪。"

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http:
            diary = await trip_diary(MemoraClient(http, BASE), "大阪", "只要晚上的", writer, say=lambda _: None)
            answers = iter(["嗯", "不要"])
            cleanup = await relay_cleanup(MemoraClient(http, BASE), lambda _: next(answers), say=lambda _: None)
            return diary, cleanup

    diary, cleanup = asyncio.run(go())
    assert diary.startswith("今天在大阪。") and "osaka/3.jpg" in diary
    assert written[0][0] == "大阪" and [int(p["id"]) for p in written[0][1]] == [3]
    # No trip_highlights in this backend: the diary agent fell back to search, and the follow-up kept the context.
    assert fake.searches[1][1][0]["question"] == "大阪的精選照片和 Vlog"
    assert cleanup.status.state == TaskState.TASK_STATE_COMPLETED and fake.approved == []


def test_trip_highlights_return_photos_and_the_vlog():
    fake = FakeMemoraWithTrips()

    async def steps(card, send):
        return await send("濟州島的精選照片和橫式 Vlog")

    task = run(fake, steps)
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    assert fake.highlight_calls == [("濟州島的精選照片和橫式 Vlog", True, "horizontal")]
    artifact = task.artifacts[0]
    assert artifact.name == "trip-highlights"
    data = get_data_parts(artifact.parts)[0]
    assert [int(p["id"]) for p in data["photos"]] == [11, 12]
    assert data["vlog"]["video_url"].endswith("/api/vlogs/5/video")


def test_vlog_words_without_a_trip_are_an_ordinary_search():
    fake = FakeMemoraWithTrips()

    async def steps(card, send):
        return await send("照片裡有人在剪頭髮")

    task = run(fake, steps)
    assert fake.highlight_calls and fake.searches[0][0] == "照片裡有人在剪頭髮"
    assert task.artifacts[0].name == "photos"


def test_travel_diary_uses_the_highlights_and_links_the_vlog():
    from demo_agents.travel_diary import MemoraClient, trip_diary

    fake = FakeMemoraWithTrips()
    app = FastAPI()
    a2a_agent.mount(app, BASE, fake.backend())
    written = []

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http:
            return await trip_diary(MemoraClient(http, BASE), "濟州島", None,
                                    lambda trip, photos: written.append(photos) or "跨年在濟州島。", say=lambda _: None)

    diary = asyncio.run(go())
    assert diary.startswith("跨年在濟州島。")
    assert "Vlog：http://memora.test/api/vlogs/5/video" in diary and "jeju/12.jpg" in diary
    assert [int(p["id"]) for p in written[0]] == [11, 12] and fake.searches == []
