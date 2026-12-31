"""Read the text in photos: signs, menus, tickets, screenshots.

Two engines, same output (lines of text), chosen by settings:
- Azure AI Document Intelligence, prebuilt-read, when AZURE_DOCINTEL_ENDPOINT
  and AZURE_DOCINTEL_KEY are set. Reads the original photo (scaled to 2048 px,
  re-encoded without EXIF so no GPS leaves the computer) and returns each line
  with its polygon and a confidence per word.
- Claude, otherwise. Reads the EXIF-free 1024 px thumbnail and returns only
  the text: no positions, no confidence.

Usage: uv run python -m app.ocr                 # photos not scanned yet
       uv run python -m app.ocr --engine claude --rescan
"""

import argparse
import base64
import io
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import anthropic
import psycopg
from pydantic import BaseModel, Field

from app.config import settings
from app.db import connect
from app.faces import open_upright
from app.ingest import THUMB_DIR

AZURE_SIZE = 2048  # long side sent to Azure; small text needs more pixels than the thumbnail
CLAUDE_PROMPT = """\
請把這張照片裡看得清楚的文字逐行抄下來：招牌、菜單、票券、看板、螢幕、文件上的字都算。

- 照原文抄，不要翻譯，不要改寫（日文就是日文，英文保留大小寫）。
- 一行文字一個項目，由上到下、由左到右。
- 糊到看不清楚、只能用猜的字不要寫。
- 照片裡沒有文字就回傳空清單。"""


@dataclass
class TextLine:
    content: str
    polygon: list[float] | None = None  # fractions of the image: x1,y1,x2,y2,...
    confidence: float | None = None


class Reader(Protocol):
    engine: str

    def read(self, photo_id: int, file_path: str) -> list[TextLine]: ...


class AzureReader:
    """Azure AI Document Intelligence, prebuilt-read model."""

    engine = "azure-document-intelligence"

    def __init__(self, client=None, image_loader=None):
        if client is None:
            from azure.ai.documentintelligence import DocumentIntelligenceClient
            from azure.core.credentials import AzureKeyCredential

            client = DocumentIntelligenceClient(
                endpoint=settings.azure_docintel_endpoint,
                credential=AzureKeyCredential(settings.azure_docintel_key.get_secret_value()),
            )
        self.client = client
        self.image_loader = image_loader or _jpeg_without_exif

    def read(self, photo_id: int, file_path: str) -> list[TextLine]:
        from azure.ai.documentintelligence.models import AnalyzeDocumentRequest

        poller = self.client.begin_analyze_document(
            "prebuilt-read", AnalyzeDocumentRequest(bytes_source=self.image_loader(Path(file_path)))
        )
        return lines_from_result(poller.result())


def lines_from_result(result) -> list[TextLine]:
    """Document Intelligence result -> lines with fractional polygons and confidence."""
    lines = []
    for page in result.pages or []:
        width, height = page.width or 1, page.height or 1
        words = page.words or []
        for line in page.lines or []:
            ranges = [(s.offset, s.offset + s.length) for s in line.spans]
            confidences = [
                w.confidence for w in words
                if any(start <= w.span.offset < end for start, end in ranges)
            ]
            polygon = None
            if line.polygon:
                polygon = [
                    round(v / (width if i % 2 == 0 else height), 4) for i, v in enumerate(line.polygon)
                ]
            content = line.content.strip()
            if content:
                lines.append(TextLine(content, polygon, min(confidences) if confidences else None))
    return lines


def _jpeg_without_exif(path: Path) -> bytes:
    buffer = io.BytesIO()
    open_upright(path, AZURE_SIZE).save(buffer, "JPEG", quality=90)  # no exif= argument: none written
    return buffer.getvalue()


class PhotoText(BaseModel):
    lines: list[str] = Field(description="Each line of legible text, verbatim, top to bottom")


class ClaudeReader:
    engine = "claude"

    def __init__(self, client: anthropic.Anthropic, thumb_dir: Path = THUMB_DIR):
        self.client = client
        self.thumb_dir = thumb_dir

    def read(self, photo_id: int, file_path: str) -> list[TextLine]:
        image = base64.standard_b64encode((self.thumb_dir / f"{photo_id}.jpg").read_bytes()).decode("ascii")
        response = self.client.messages.parse(
            model=settings.vision_model,
            max_tokens=2000,
            output_config={"effort": "low"},
            output_format=PhotoText,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": image}},
                    {"type": "text", "text": CLAUDE_PROMPT},
                ],
            }],
        )
        if response.stop_reason != "end_turn" or response.parsed_output is None:
            raise ValueError(f"no usable output: {response.stop_reason}")
        return [TextLine(t.strip()) for t in response.parsed_output.lines if t.strip()]


def default_reader(engine: str | None = None) -> Reader:
    engine = engine or ("azure" if settings.azure_docintel_endpoint else "claude")
    if engine == "azure":
        if not (settings.azure_docintel_endpoint and settings.azure_docintel_key):
            raise SystemExit("Set AZURE_DOCINTEL_ENDPOINT and AZURE_DOCINTEL_KEY in .env to use Azure.")
        return AzureReader()
    return ClaudeReader(anthropic.Anthropic())


def save(conn: psycopg.Connection, photo_id: int, lines: list[TextLine], engine: str) -> None:
    with conn.transaction():
        conn.execute("DELETE FROM photo_text_lines WHERE photo_id = %s", (photo_id,))
        for number, line in enumerate(lines):
            conn.execute(
                "INSERT INTO photo_text_lines (photo_id, line_no, content, polygon, confidence)"
                " VALUES (%s, %s, %s, %s, %s)",
                (photo_id, number, line.content, line.polygon, line.confidence),
            )
        conn.execute(
            # The text goes into the search vector too, so the old vector is stale.
            "UPDATE photos SET text_scanned = TRUE, ocr_text = %s, ocr_engine = %s, embedding = NULL"
            " WHERE id = %s",
            ("\n".join(l.content for l in lines) or None, engine, photo_id),
        )


@dataclass
class Report:
    scanned: int = 0
    with_text: int = 0
    failed: list[tuple[int, str]] = field(default_factory=list)


def scan_pending(
    conn: psycopg.Connection, reader: Reader, limit: int | None = None, rescan: bool = False
) -> Report:
    where = "trashed_at IS NULL AND media_type <> 'video'" + ("" if rescan else " AND NOT text_scanned")
    rows = conn.execute(
        f"SELECT id, file_path FROM photos WHERE {where} ORDER BY id LIMIT %s", (limit,)
    ).fetchall()
    report = Report()
    for photo_id, file_path in rows:
        try:
            lines = reader.read(photo_id, file_path)
        except Exception as error:  # one bad photo or API hiccup must not stop the rest
            report.failed.append((photo_id, f"{type(error).__name__}: {error}"[:200]))
            continue
        save(conn, photo_id, lines, reader.engine)
        report.scanned += 1
        report.with_text += bool(lines)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Read the text in photos.")
    parser.add_argument("--engine", choices=["azure", "claude"], help="default: azure when configured")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--rescan", action="store_true", help="read every photo again")
    args = parser.parse_args()
    reader = default_reader(args.engine)
    with connect() as conn:
        report = scan_pending(conn, reader, args.limit, args.rescan)
    print(f"{reader.engine}: scanned {report.scanned}, {report.with_text} with text, {len(report.failed)} failed")
    for photo_id, error in report.failed:
        print(f"  #{photo_id}: {error}")
    print("Run `python -m app.embedding` so search sees the text.")


if __name__ == "__main__":
    main()
