"""Ask Claude for tags and a one-line description of each thumbnail.

Only the EXIF-free thumbnails from ingestion are sent, never the originals.

Usage: uv run python -m app.vision --limit 5
"""

import argparse
import base64
from dataclasses import dataclass, field
from pathlib import Path

import anthropic
import psycopg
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


def label_image(client: anthropic.Anthropic, thumb: Path, photo_id: int) -> LabelResult:
    image = base64.standard_b64encode(thumb.read_bytes()).decode("ascii")
    result = LabelResult(photo_id)
    try:
        response = client.messages.parse(
            model=settings.vision_model,
            max_tokens=4000,
            output_config={"effort": "low"},
            output_format=PhotoLabel,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": image}},
                    {"type": "text", "text": PROMPT},
                ],
            }],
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
            conn.execute(
                # A new description makes the old vector stale.
                "UPDATE photos SET ai_tags = %s, ai_description = %s, embedding = NULL WHERE id = %s",
                (" ".join(t.strip() for t in result.label.tags), result.label.description.strip(), photo_id),
            )
            conn.commit()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, help="label at most this many photos")
    args = parser.parse_args()
    client = anthropic.Anthropic()
    try:
        with connect() as conn:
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
