"""Memora as an A2A agent: other agents can ask it for photos over the A2A protocol.

The agent card is served at /.well-known/agent-card.json and the JSON-RPC
endpoint at /a2a. Two skills:

- search_photos: the same agent as the web chat (app/agent.py). Follow-ups work
  within one A2A context: send the next message with the same context_id.
- cleanup_suggestions: duplicate and similar photos Memora suggests removing.
  The task stops in input-required until the user answers. The calling agent
  only relays the user's answer; even "approve" only puts the photos on the
  cleanup list. Nothing is moved or deleted here: moving to the trash happens
  only in Memora's own cleanup page, behind its confirmation dialog.
"""

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from a2a.helpers import new_data_part, new_task, new_text_part
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import add_a2a_routes_to_fastapi, create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types.a2a_pb2 import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    Message,
    Task,
    TaskState,
)
from a2a.utils import TransportProtocol
from fastapi import FastAPI

RPC_PATH = "/a2a"
HISTORY_TURNS = 4  # earlier turns of a context passed to the planner, as in the web chat
CLEANUP_ARTIFACT = "cleanup-suggestions"

CLEANUP_WORDS = re.compile(r"清理|清掉|刪除|删除|重複|重复|相似|整理相簿|cleanup|clean up|duplicate|tidy", re.I)
APPROVE_WORDS = re.compile(r"^\s*(同意|好|可以|確定|确定|approve|approved|yes|ok)\s*[。.!！]?\s*$", re.I)
DECLINE_WORDS = re.compile(r"^\s*(不同意|不要|不用|取消|拒絕|拒绝|decline|no|cancel)\s*[。.!！]?\s*$", re.I)


def build_card(base_url: str) -> AgentCard:
    return AgentCard(
        name="Memora",
        description=(
            "Personal photo library agent. Finds photos by time, place, people, text written in the photo "
            "and content, in Chinese or English, and suggests duplicates to clean up. It never deletes photos: "
            "the user approves every cleanup in Memora itself."
        ),
        version="1.0.0",
        supported_interfaces=[
            AgentInterface(
                url=base_url.rstrip("/") + RPC_PATH,
                protocol_binding=TransportProtocol.JSONRPC,
                protocol_version="1.0",
            )
        ],
        capabilities=AgentCapabilities(streaming=False),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain", "application/json"],
        skills=[
            AgentSkill(
                id="search_photos",
                name="Search photos",
                description=(
                    "Answers a question about the user's photos and returns the matching photos as JSON "
                    "(id, path, time, place, description, people, text in the photo, thumbnail URL). "
                    "Send follow-ups with the same context_id to narrow the last search."
                ),
                tags=["photos", "search", "faces", "ocr"],
                examples=["去年在大阪拍的照片", "photos with Alice at the beach", "寫著江爸豆花的招牌", "只要晚上的"],
            ),
            AgentSkill(
                id="cleanup_suggestions",
                name="Cleanup suggestions",
                description=(
                    "Lists duplicate and similar photos Memora suggests removing, then waits (input-required) "
                    "for the user's answer: 同意/approve puts them on the cleanup list, 不要/decline changes "
                    "nothing. Photos are never moved or deleted through this agent."
                ),
                tags=["photos", "cleanup", "human-in-the-loop"],
                examples=["幫我整理重複的照片", "suggest duplicate photos to clean up"],
            ),
        ],
    )


@dataclass
class Backend:
    """What the agent needs from Memora; tests pass fakes."""

    search: Callable[[str, list[dict]], dict]  # question, history -> {"answer", "plan", "photos"}
    suggest: Callable[[], list[dict]]  # photos suggested for removal and not decided yet
    approve: Callable[[list[int]], int]  # put on the cleanup list; returns how many


def wants_cleanup(text: str) -> bool:
    return bool(CLEANUP_WORDS.search(text))


def consent(text: str) -> bool | None:
    """True for a clear yes, False for a clear no, None when unclear."""
    if DECLINE_WORDS.match(text):
        return False
    if APPROVE_WORDS.match(text):
        return True
    return None


def _suggested_ids(task: Task) -> list[int]:
    for artifact in task.artifacts:
        if artifact.name != CLEANUP_ARTIFACT:
            continue
        for part in artifact.parts:
            if part.HasField("data"):
                ids = part.data.struct_value.fields["photo_ids"].list_value.values
                return [int(v.number_value) for v in ids]  # protobuf numbers come back as floats
    return []


@dataclass
class MemoraExecutor(AgentExecutor):
    backend: Backend
    histories: dict[str, list[dict]] = field(default_factory=dict)  # context_id -> past turns

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        text = context.get_user_input().strip()
        task = context.current_task
        if task is None:
            task = new_task(context.task_id, context.context_id, TaskState.TASK_STATE_SUBMITTED, history=[context.message])
            await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)

        if task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED:
            await self._answer_cleanup(updater, task, text)
        elif not text:
            await updater.reject(self._say(updater, "請用文字描述要找的照片 / Please describe the photos in text."))
        elif wants_cleanup(text):
            await self._suggest_cleanup(updater)
        else:
            await self._search(updater, task.context_id, text)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task
        if task is not None:
            await TaskUpdater(event_queue, task.id, task.context_id).cancel()

    @staticmethod
    def _say(updater: TaskUpdater, text: str) -> Message:
        return updater.new_agent_message([new_text_part(text)])

    async def _search(self, updater: TaskUpdater, context_id: str, question: str) -> None:
        await updater.start_work()
        history = self.histories.get(context_id, [])[-HISTORY_TURNS:]
        result = await asyncio.to_thread(self.backend.search, question, history)
        self.histories[context_id] = [*history, {"question": question, "plan": result["plan"]}]
        await updater.add_artifact(
            [new_text_part(result["answer"]), new_data_part({"photos": result["photos"], "plan": result["plan"]})],
            name="photos",
        )
        await updater.complete()

    async def _suggest_cleanup(self, updater: TaskUpdater) -> None:
        await updater.start_work()
        photos = await asyncio.to_thread(self.backend.suggest)
        if not photos:
            await updater.complete(self._say(updater, "目前沒有建議清理的照片 / No photos to clean up right now."))
            return
        await updater.add_artifact(
            [new_data_part({"photo_ids": [p["id"] for p in photos], "photos": photos})],
            name=CLEANUP_ARTIFACT,
        )
        await updater.requires_input(
            self._say(
                updater,
                f"Memora 建議清理 {len(photos)} 張重複或相似的照片。請問使用者是否同意？回覆「同意」或「不要」。"
                "同意只會把它們放進清理清單，不會刪除；要移到垃圾桶，使用者還要在 Memora 裡確認。\n"
                f"Memora suggests cleaning up {len(photos)} duplicate or similar photos. Ask the user: reply "
                "'approve' or 'decline'. Approving only adds them to the cleanup list; nothing is deleted.",
            )
        )

    async def _answer_cleanup(self, updater: TaskUpdater, task: Task, text: str) -> None:
        answer = consent(text)
        if answer is None:
            await updater.requires_input(
                self._say(updater, "請明確回覆「同意」或「不要」/ Please reply 'approve' or 'decline'.")
            )
            return
        if not answer:
            await updater.complete(self._say(updater, "好，沒有任何變更 / OK, nothing was changed."))
            return
        count = await asyncio.to_thread(self.backend.approve, _suggested_ids(task))
        await updater.complete(
            self._say(
                updater,
                f"已把 {count} 張照片放進清理清單，還沒有刪除任何檔案；請使用者在 Memora 的清理頁確認後才會移到垃圾桶。\n"
                f"Added {count} photos to the cleanup list. Nothing was deleted: the user moves them to the "
                "trash in Memora's cleanup page.",
            )
        )


def memora_backend() -> Backend:
    """The real backend: each call opens its own database connection."""
    from app import cleanup, services
    from app.db import connect
    from app.routes import get_claude

    def search(question: str, history: list[dict]) -> dict:
        with connect() as conn:
            reply = services.chat(conn, get_claude(), question, history)
        return {
            "answer": reply.answer,
            "plan": reply.plan,
            "photos": [
                {**p.model_dump(mode="json"), "thumbnail_url": f"/api/photos/{p.id}/thumb"} for p in reply.photos
            ],
        }

    def suggest() -> list[dict]:
        with connect() as conn:
            groups = services.cleanup_suggestions(conn).groups
        return [
            {"id": p.id, "file_path": p.file_path, "reason_zh": p.reason_zh, "reason_en": p.reason_en, "group": g.key}
            for g in groups
            for p in g.photos
            if p.suggestion == "remove" and p.decision is None
        ]

    def approve(photo_ids: list[int]) -> int:
        if not photo_ids:
            return 0
        with connect() as conn:
            conn.autocommit = True
            cleanup.decide(conn, photo_ids, "remove")
        return len(photo_ids)

    return Backend(search=search, suggest=suggest, approve=approve)


def mount(app: FastAPI, base_url: str, backend: Backend | None = None) -> None:
    card = build_card(base_url)
    handler = DefaultRequestHandler(
        agent_executor=MemoraExecutor(backend or memora_backend()),
        task_store=InMemoryTaskStore(),
        agent_card=card,
    )
    add_a2a_routes_to_fastapi(
        app,
        agent_card_routes=create_agent_card_routes(card),
        jsonrpc_routes=create_jsonrpc_routes(handler, rpc_url=RPC_PATH),
    )
