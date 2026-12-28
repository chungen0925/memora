"""Ask Claude for tags and a one-line description of each thumbnail.

Only the EXIF-free thumbnails from ingestion are sent, never the originals.

Usage: uv run python -m app.vision --limit 5
       uv run python -m app.vision --batch     # Message Batches API: half the price, done within an hour
"""

import argparse
import base64
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import anthropic
import psycopg
from anthropic import transform_schema
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from anthropic.types.messages.batch_create_params import Request
import pydantic
from pydantic import BaseModel, Field

from app.config import settings
from app.db import connect
from app.ingest import THUMB_DIR

PROMPT = """\
這是一張個人相簿裡的照片。請用繁體中文回答，讓之後可以用自然語言搜尋到它。

tags：5 到 12 個短標籤，涵蓋場景（例如海邊、夜市、寺廟）、主體（人物、食物、建築）、\
人數（一個人、兩個人、一群人）、活動（吃飯、散步、拍照）、時段或光線（白天、夜晚、夕陽），\
以及明顯的食物種類或物品。每個標籤 2 到 6 個字。
description：一句話描述畫面，30 字以內。

只描述看得到的內容。不要猜測人物是誰，也不要猜國家或城市，除非畫面裡的文字或地標能明確看出來。
「夜市」「夜景」「夜晚」只用在天色明顯是晚上的照片；白天的攤位請用「祭典攤位」「市集」「小吃攤」。"""


class PhotoLabel(BaseModel):
    tags: list[str] = Field(description="5-12 short Traditional Chinese tags")
    description: str = Field(description="One Traditional Chinese sentence")


@dataclass
class LabelResult:
    photo_id: int
    label: PhotoLabel | None = None
    error: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class Report:
    results: list[LabelResult] = field(default_factory=list)

    @property
    def input_tokens(self) -> int:
        return sum(r.input_tokens for r in self.results)

    @property
    def output_tokens(self) -> int:
        return sum(r.output_tokens for r in self.results)


def _content(thumb: Path) -> list[dict]:
    image = base64.standard_b64encode(thumb.read_bytes()).decode("ascii")
    return [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": image}},
        {"type": "text", "text": PROMPT},
    ]


def _save(conn: psycopg.Connection, photo_id: int, label: PhotoLabel) -> None:
    conn.execute(
        # A new description makes the old vector stale.
        "UPDATE photos SET ai_tags = %s, ai_description = %s, embedding = NULL WHERE id = %s",
        (" ".join(t.strip() for t in label.tags), label.description.strip(), photo_id),
    )
    conn.commit()


def label_image(client: anthropic.Anthropic, thumb: Path, photo_id: int) -> LabelResult:
    result = LabelResult(photo_id)
    try:
        response = client.messages.parse(
            model=settings.vision_model,
            max_tokens=4000,
            output_config={"effort": "low"},
            output_format=PhotoLabel,
            messages=[{"role": "user", "content": _content(thumb)}],
        )
    except pydantic.ValidationError as error:  # reply cut off mid-JSON
        result.error = f"invalid output: {error.error_count()} errors"
        return result
    result.input_tokens = response.usage.input_tokens
    result.output_tokens = response.usage.output_tokens
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        result.error = f"no usable output: {response.stop_reason}"
    else:
        result.label = response.parsed_output
    return result


def label_pending(
    conn: psycopg.Connection,
    client: anthropic.Anthropic,
    limit: int | None = None,
    thumb_dir: Path = THUMB_DIR,
) -> Report:
    pending = conn.execute(
        "SELECT id FROM photos WHERE ai_description IS NULL ORDER BY id LIMIT %s", (limit,)
    ).fetchall()
    report = Report()
    for (photo_id,) in pending:
        thumb = thumb_dir / f"{photo_id}.jpg"
        if not thumb.exists():
            report.results.append(LabelResult(photo_id, error="thumbnail missing"))
            continue
        result = label_image(client, thumb, photo_id)
        report.results.append(result)
        if result.label:
            _save(conn, photo_id, result.label)
    return report


def label_pending_batch(
    conn: psycopg.Connection,
    client: anthropic.Anthropic,
    limit: int | None = None,
    thumb_dir: Path = THUMB_DIR,
    poll_seconds: float = 30,
    sleep: Callable[[float], None] = time.sleep,
) -> Report:
    """Label every pending photo in one Message Batch: half the token price.

    Worth it when importing hundreds of photos; most batches finish within
    minutes and always within 24 hours. Same prompt and output as label_image.
    """
    pending = conn.execute(
        "SELECT id FROM photos WHERE ai_description IS NULL ORDER BY id LIMIT %s", (limit,)
    ).fetchall()
    report = Report()
    requests = []
    for (photo_id,) in pending:
        thumb = thumb_dir / f"{photo_id}.jpg"
        if not thumb.exists():
            report.results.append(LabelResult(photo_id, error="thumbnail missing"))
            continue
        requests.append(Request(
            custom_id=f"photo-{photo_id}",
            params=MessageCreateParamsNonStreaming(
                model=settings.vision_model,
                max_tokens=4000,
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": transform_schema(PhotoLabel)}},
                messages=[{"role": "user", "content": _content(thumb)}],
            ),
        ))
    if not requests:
        return report

    batch = client.messages.batches.create(requests=requests)
    while batch.processing_status != "ended":
        sleep(poll_seconds)
        batch = client.messages.batches.retrieve(batch.id)

    for item in client.messages.batches.results(batch.id):
        result = LabelResult(int(item.custom_id.removeprefix("photo-")))
        report.results.append(result)
        if item.result.type != "succeeded":
            result.error = f"batch request {item.result.type}"
            continue
        message = item.result.message
        result.input_tokens, result.output_tokens = message.usage.input_tokens, message.usage.output_tokens
        text = "".join(b.text for b in message.content if b.type == "text")
        if message.stop_reason != "end_turn":
            result.error = f"no usable output: {message.stop_reason}"
            continue
        try:
            result.label = PhotoLabel.model_validate_json(text)
        except pydantic.ValidationError as error:
            result.error = f"invalid output: {error.error_count()} errors"
            continue
        _save(conn, result.photo_id, result.label)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, help="label at most this many photos")
    parser.add_argument("--batch", action="store_true", help="use the Message Batches API (half price, slower)")
    args = parser.parse_args()
    client = anthropic.Anthropic()
    try:
        with connect() as conn:
            if args.batch:
                print("Batch submitted; waiting for it to finish (usually minutes)...")
                report = label_pending_batch(conn, client, args.limit)
            else:
                report = label_pending(conn, client, args.limit)
    except anthropic.AuthenticationError:
        raise SystemExit("Claude API sign-in failed: run `ant auth login`, then try again.")
    except anthropic.APIConnectionError:
        raise SystemExit("Could not reach the Claude API: check the network and try again.")
    for r in report.results:
        if r.label:
            print(f"#{r.photo_id}  {' '.join(r.label.tags)}\n      {r.label.description}")
        else:
            print(f"#{r.photo_id}  FAILED: {r.error}")
    done = sum(1 for r in report.results if r.label)
    print(f"\nlabelled {done}/{len(report.results)} with {settings.vision_model}; "
          f"tokens in {report.input_tokens}, out {report.output_tokens}")


if __name__ == "__main__":
    main()
