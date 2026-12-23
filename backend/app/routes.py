"""HTTP layer: validate input, call a service, shape the response."""

from collections.abc import Iterator
from functools import lru_cache

import anthropic
import psycopg
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from app import repository, services
from app.db import connect
from app.ingest import THUMB_DIR
from app.schemas import ChatRequest, ChatResponse, IngestRequest, IngestResponse

router = APIRouter()


def get_conn() -> Iterator[psycopg.Connection]:
    with connect() as conn:
        yield conn


@lru_cache(maxsize=1)
def get_claude() -> anthropic.Anthropic:
    return anthropic.Anthropic()


@router.post("/chat", response_model=ChatResponse)
def chat(
    body: ChatRequest,
    conn: psycopg.Connection = Depends(get_conn),
    claude: anthropic.Anthropic = Depends(get_claude),
) -> ChatResponse:
    try:
        return services.chat(conn, claude, body.question.strip())
    except anthropic.AuthenticationError:
        raise HTTPException(503, "Claude API 登入失效，請在終端機執行 ant auth login")
    except anthropic.RateLimitError:
        raise HTTPException(503, "Claude API 暫時忙碌，請稍後再試")
    except (anthropic.APIConnectionError, anthropic.APIStatusError, RuntimeError):
        raise HTTPException(502, "Claude API 暫時無法回應，請稍後再試")


@router.get("/photos/{photo_id}/thumb")
def thumbnail(photo_id: int, conn: psycopg.Connection = Depends(get_conn)) -> FileResponse:
    thumb = THUMB_DIR / f"{photo_id}.jpg"
    if repository.get_photo(conn, photo_id) is None or not thumb.is_file():
        raise HTTPException(404, "photo not found")
    return FileResponse(thumb, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@router.post("/ingest", response_model=IngestResponse)
def ingest(
    body: IngestRequest,
    conn: psycopg.Connection = Depends(get_conn),
    claude: anthropic.Anthropic = Depends(get_claude),
) -> IngestResponse:
    try:
        return services.ingest(conn, claude, body.folder)
    except services.FolderNotAllowed as error:
        raise HTTPException(400, str(error))
