"""Ask Claude for tags and a one-line description of each thumbnail.

Only the EXIF-free thumbnails from ingestion are sent, never the originals.

Usage: uv run python -m app.vision --limit 5
       uv run python -m app.vision --batch     # Message Batches API: half the price, done within an hour
For thousands of photos use app.tagging: a budget, retries, progress.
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


def cost_usd(input_tokens: int, output_tokens: int, batch: bool = False) -> float:
    cost = (input_tokens * settings.vision_input_usd_per_mtok + output_tokens * settings.vision_output_usd_per_mtok) / 1e6
    return cost / 2 if batch else cost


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
    batch: bool = False          # Message Batches: half the token price
    stopped: str | None = None   # why the run ended early, e.g. the budget

    @property
    def cost_usd(self) -> float:
        return cost_usd(self.input_tokens, self.output_tokens, self.batch)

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


def save_label(conn: psycopg.Connection, photo_id: int, label: PhotoLabel) -> None:
    conn.execute(
        # A new description makes the old vector stale.
        "UPDATE photos SET ai_tags = %s, ai_description = %s, embedding = NULL,"
        " tag_status = 'tagged', tag_error = NULL, tag_batch_id = NULL WHERE id = %s",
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
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
        raise  # every photo would fail the same way: stop the run
    except anthropic.APIStatusError as error:  # this photo failed; the next may not
        result.error = f"API error {error.status_code}"
        return result
    result.input_tokens = response.usage.input_tokens
    result.output_tokens = response.usage.output_tokens
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        result.error = f"no usable output: {response.stop_reason}"
    else:
        result.label = response.parsed_output
    return result


def batch_request(thumb: Path, photo_id: int) -> Request:
    return Request(
        custom_id=f"photo-{photo_id}",
        params=MessageCreateParamsNonStreaming(
            model=settings.vision_model,
            max_tokens=4000,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": transform_schema(PhotoLabel)}},
            messages=[{"role": "user", "content": _content(thumb)}],
        ),
    )


def batch_result(item) -> LabelResult:
    """One entry of client.messages.batches.results() as a LabelResult."""
    result = LabelResult(int(item.custom_id.removeprefix("photo-")))
    if item.result.type != "succeeded":
        result.error = f"batch request {item.result.type}"
        return result
    message = item.result.message
    result.input_tokens, result.output_tokens = message.usage.input_tokens, message.usage.output_tokens
    text = "".join(b.text for b in message.content if b.type == "text")
    if message.stop_reason != "end_turn":
        result.error = f"no usable output: {message.stop_reason}"
        return result
    try:
        result.label = PhotoLabel.model_validate_json(text)
    except pydantic.ValidationError as error:
        result.error = f"invalid output: {error.error_count()} errors"
    return result


def label_pending(conn: psycopg.Connection, client: anthropic.Anthropic, limit: int | None = None,
                  thumb_dir: Path = THUMB_DIR, budget_usd: float | None = None) -> Report:
    """Label pending photos one request at a time (see app.tagging)."""
    from app import tagging

    return tagging.run(conn, client, limit=limit, thumb_dir=thumb_dir, budget_usd=budget_usd)


def label_pending_batch(conn: psycopg.Connection, client: anthropic.Anthropic, limit: int | None = None,
                        thumb_dir: Path = THUMB_DIR, poll_seconds: float = 30,
                        sleep: Callable[[float], None] = time.sleep, budget_usd: float | None = None) -> Report:
    """Label pending photos in one Message Batch at half the price (see app.tagging)."""
    from app import tagging

    return tagging.run_batch(conn, client, limit=limit, thumb_dir=thumb_dir, budget_usd=budget_usd,
                             poll_seconds=poll_seconds, sleep=sleep)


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
          f"tokens in {report.input_tokens}, out {report.output_tokens}, about US${report.cost_usd:.4f}")


if __name__ == "__main__":
    main()
