"""What the API does, between the HTTP layer and the database."""

from pathlib import Path

import anthropic
import psycopg

from app import embedding, repository, vision
from app.agent import build_graph
from app.claude import ClaudeLlm
from app.config import settings
from app.ingest import ingest_folder
from app.schemas import ChatResponse, IngestResponse, PhotoOut


class FolderNotAllowed(ValueError):
    pass


def _photo_out(photo: dict) -> PhotoOut:
    path = Path(photo["file_path"])
    root = settings.photo_root.resolve()
    shown = path.relative_to(root) if path.is_relative_to(root) else Path(path.name)
    return PhotoOut(**{**photo, "file_path": str(shown)})


def chat(conn: psycopg.Connection, client: anthropic.Anthropic, question: str) -> ChatResponse:
    graph = build_graph(conn, ClaudeLlm(client), embedding.embed_query)
    state = graph.invoke({"question": question})
    photos = repository.get_photos(conn, state["photo_ids"])
    plan = state["plan"]
    return ChatResponse(
        answer=state["answer"],
        photos=[_photo_out(p) for p in photos],
        route=plan.route,
        relaxed=state["attempts"] > 0,
        plan=plan.model_dump(),
    )


def resolve_photo_folder(folder: str) -> Path:
    """Only folders inside the configured photo root can be ingested."""
    root = settings.photo_root.resolve()
    path = (root / folder).resolve()
    if not path.is_relative_to(root) or not path.is_dir():
        raise FolderNotAllowed(f"folder must be an existing folder inside {root.name}/")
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
