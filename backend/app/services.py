"""What the API does, between the HTTP layer and the database."""

from pathlib import Path

import anthropic
import psycopg

from app import embedding, repository, vision
from app.config import settings
from app.ingest import ingest_folder
from app.schemas import ChatResponse, IngestResponse, PhotoOut


class FolderNotAllowed(ValueError):
    pass


def chat(conn: psycopg.Connection, question: str) -> ChatResponse:
    # Placeholder until the LangGraph agent is connected: newest photos.
    photos = repository.latest_photos(conn, limit=6)
    return ChatResponse(
        answer=f"（假資料）你問的是「{question}」，先列出最新的 {len(photos)} 張照片。",
        photos=[PhotoOut(**p) for p in photos],
    )


def resolve_photo_folder(folder: str) -> Path:
    """Only folders inside the configured photo root can be ingested."""
    root = settings.photo_root.resolve()
    path = (root / folder).resolve()
    if not path.is_relative_to(root) or not path.is_dir():
        raise FolderNotAllowed(f"folder must be an existing folder inside {root}")
    return path


def ingest(conn: psycopg.Connection, client: anthropic.Anthropic, folder: str) -> IngestResponse:
    path = resolve_photo_folder(folder)
    conn.autocommit = True  # each photo commits on its own
    report = ingest_folder(conn, path)
    labels = vision.label_pending(conn, client)
    embedded = embedding.embed_pending(conn)
    return IngestResponse(
        added=report.added,
        skipped=report.skipped,
        failed=[p.name for p, _ in report.failed],
        labelled=sum(1 for r in labels.results if r.label),
        label_failed=sum(1 for r in labels.results if not r.label),
        embedded=embedded,
    )
