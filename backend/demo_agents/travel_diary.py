"""A small travel-diary agent that gets its photos from Memora over A2A.

It is a separate agent: it knows nothing about Memora's database, only its URL.
It reads Memora's agent card, asks for the highlights of a trip and a vlog of
it (skill trip_highlights), and asks Claude to write a short diary from the
photos Memora picked, ending with the vlog's link. When Memora finds no such
trip, it falls back to a photo search, with an optional follow-up in the same
A2A context. With --cleanup it shows the other direction of the protocol:
Memora stops in input-required, and this agent relays the user's own answer.

Run (with the backend on port 8010):
    uv run python -m demo_agents.travel_diary 濟州島
    uv run python -m demo_agents.travel_diary 濟州島 --no-vlog       # photos only, faster
    uv run python -m demo_agents.travel_diary 大阪 --then 只要晚上的   # used when there is no such trip
    uv run python -m demo_agents.travel_diary --cleanup
"""

import argparse
import asyncio
from collections.abc import Callable

import anthropic
import httpx
from a2a.client import ClientConfig, create_client
from a2a.helpers import get_data_parts, get_message_text, new_text_message
from a2a.types.a2a_pb2 import Role, SendMessageRequest, Task, TaskState

from app.config import settings

DIARY_PROMPT = """你是旅遊日記助手。根據下面這些照片的資料（時間、地點、畫面描述、照片上的字），
用第一人稱寫一篇 150 字以內的繁體中文旅遊日記。只能寫資料裡有的事，不要編造沒出現的地點、食物或人。
照片很少時就寫短一點。最後不要加標題或總結句。

旅程：{trip}
照片：
{photos}"""


class MemoraClient:
    """Talks to Memora over A2A. One conversation (context) per instance."""

    def __init__(self, http: httpx.AsyncClient, base_url: str):
        self.http = http
        self.base_url = base_url
        self.context_id: str | None = None
        self._client = None

    async def connect(self) -> None:
        """Reads Memora's agent card and picks the transport it offers."""
        self._client = await create_client(self.base_url, ClientConfig(httpx_client=self.http, streaming=False))

    async def send(self, text: str, task_id: str | None = None) -> Task:
        if self._client is None:
            await self.connect()
        message = new_text_message(text, context_id=self.context_id, task_id=task_id, role=Role.ROLE_USER)
        async for event in self._client.send_message(SendMessageRequest(message=message)):
            task = event.task
            self.context_id = task.context_id
            return task
        raise RuntimeError("Memora sent no reply")


def highlights_of(task: Task) -> tuple[str, dict | None]:
    """The answer text and {"trip", "photos", "vlog"} from a trip_highlights task."""
    for artifact in task.artifacts:
        if artifact.name == "trip-highlights":
            data = get_data_parts(artifact.parts)
            return get_message_text(artifact), (data[0] if data else None)
    return get_message_text(task.status.message), None


def photos_of(task: Task) -> tuple[str, list[dict]]:
    """The answer text and the photo list from a search task."""
    for artifact in task.artifacts:
        if artifact.name == "photos":
            data = get_data_parts(artifact.parts)
            return get_message_text(artifact), (data[0]["photos"] if data else [])
    return get_message_text(task.status.message), []


def _photo_line(p: dict) -> str:
    parts = [p.get("taken_at") or "時間不明", p.get("place_name") or "地點不明", p.get("description") or ""]
    if p.get("ocr_text"):
        parts.append(f"照片上的字：{p['ocr_text'][:80]}")
    return "- " + "，".join(x for x in parts if x)


def write_diary(client: anthropic.Anthropic, trip: str, photos: list[dict]) -> str:
    response = client.messages.create(
        model=settings.agent_model,
        max_tokens=2000,
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": DIARY_PROMPT.format(trip=trip, photos="\n".join(map(_photo_line, photos)))}],
    )
    if response.stop_reason != "end_turn":
        raise RuntimeError(f"Claude gave no usable diary: {response.stop_reason}")
    return "".join(b.text for b in response.content if b.type == "text").strip()


async def trip_diary(
    memora: MemoraClient,
    trip: str,
    then: str | None,
    writer: Callable[[str, list[dict]], str],
    say: Callable[[str], None] = print,
    with_vlog: bool = True,
) -> str:
    task = await memora.send(f"{trip}的精選照片" + ("和 Vlog" if with_vlog else ""))
    answer, highlights = highlights_of(task)
    vlog = None
    if highlights:
        photos, vlog = highlights["photos"], highlights.get("vlog")
        say(f"Memora：{answer}")
    else:  # Memora knows no such trip: search the photos instead
        answer, photos = photos_of(task)
        say(f"Memora：{answer}（{len(photos)} 張）")
        if then:
            task = await memora.send(then)  # same context: Memora narrows the last search
            answer, photos = photos_of(task)
            say(f"Memora：{answer}（{len(photos)} 張）")
    if not photos:
        return "Memora 沒有找到這趟旅程的照片，所以沒有日記可寫。"
    diary = await asyncio.to_thread(writer, trip, photos)
    listing = "\n".join(f"- {p['file_path']}" for p in photos)
    video = f"\n\nVlog：{vlog['video_url']}" if vlog and vlog.get("video_url") else ""
    return f"{diary}{video}\n\n使用的照片：\n{listing}"


async def relay_cleanup(memora: MemoraClient, ask_user: Callable[[str], str], say: Callable[[str], None] = print) -> Task:
    """Ask Memora for cleanup suggestions and pass the user's own answers back until it is done."""
    task = await memora.send("幫我整理重複的照片")
    while task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED:
        for data in (get_data_parts(a.parts) for a in task.artifacts):
            for item in data:
                for p in item.get("photos", []):
                    say(f"  #{int(p['id'])} {p['file_path']}  {p.get('reason_zh', '')}")
        reply = ask_user(get_message_text(task.status.message))
        task = await memora.send(reply, task_id=task.id)
    say(f"Memora：{get_message_text(task.status.message)}")
    return task


async def main() -> None:
    parser = argparse.ArgumentParser(description="Travel diary agent that asks Memora for photos over A2A")
    parser.add_argument("trip", nargs="?", help="where the trip was, e.g. 大阪")
    parser.add_argument("--then", help="when Memora has no such trip: a follow-up for the photo search, e.g. 只要晚上的")
    parser.add_argument("--no-vlog", action="store_true", help="ask only for the photos, not a vlog")
    parser.add_argument("--cleanup", action="store_true", help="ask Memora for cleanup suggestions instead")
    parser.add_argument("--memora", default=settings.public_url, help="Memora's base URL")
    args = parser.parse_args()
    if not args.trip and not args.cleanup:
        parser.error("give a trip or --cleanup")

    async with httpx.AsyncClient(timeout=600) as http:  # making a vlog takes minutes
        memora = MemoraClient(http, args.memora)
        card = (await http.get(f"{args.memora}/.well-known/agent-card.json")).json()
        await memora.connect()
        print(f"找到 agent：{card['name']}，技能：{', '.join(s['id'] for s in card['skills'])}\n")
        if args.cleanup:
            await relay_cleanup(memora, lambda question: input(f"\n{question}\n你的回答 > "))
            return
        claude = anthropic.Anthropic()
        diary = await trip_diary(memora, args.trip, args.then, lambda trip, photos: write_diary(claude, trip, photos),
                                 with_vlog=not args.no_vlog)
        print(f"\n—— {args.trip} 旅遊日記 ——\n{diary}")


if __name__ == "__main__":
    asyncio.run(main())
