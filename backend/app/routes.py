"""HTTP layer: validate input, call a service, shape the response."""

from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path

import anthropic
import psycopg
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse, Response

from app import repository, services, tagging, trips, vlog
from app.config import settings
from app.db import connect
from app.ingest import THUMB_DIR
from app.schemas import (
    ChatRequest,
    ChatResponse,
    CleanupDecision,
    CleanupResponse,
    FaceIdsRequest,
    IngestRequest,
    IngestResponse,
    NameFacesRequest,
    PeopleResponse,
    PhotoIdsRequest,
    PhotoTextResponse,
    TaggingProgress,
    TripDetail,
    TripMerge,
    TripRename,
    TripSplit,
    TripsResponse,
    VlogOut,
    VlogRequest,
    VlogsResponse,
    TrashRequest,
    TrashResponse,
)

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
        history = [turn.model_dump() for turn in body.history]
        return services.chat(conn, claude, body.question.strip(), history)
    except anthropic.AuthenticationError:
        raise HTTPException(503, "Claude API 登入失效，請在終端機執行 ant auth login / Claude API sign-in expired: run ant auth login")
    except anthropic.RateLimitError:
        raise HTTPException(503, "Claude API 暫時忙碌，請稍後再試 / Claude API is busy, please try again")
    except (anthropic.APIConnectionError, anthropic.APIStatusError, RuntimeError):
        raise HTTPException(502, "Claude API 暫時無法回應，請稍後再試 / Claude API is not responding, please try again")


@router.get("/tagging", response_model=TaggingProgress)
def tagging_progress(conn: psycopg.Connection = Depends(get_conn)) -> TaggingProgress:
    return TaggingProgress(**tagging.progress(conn))


@router.get("/photos/{photo_id}/thumb")
def thumbnail(photo_id: int, conn: psycopg.Connection = Depends(get_conn)) -> FileResponse:
    thumb = THUMB_DIR / f"{photo_id}.jpg"
    if repository.get_photo(conn, photo_id) is None or not thumb.is_file():
        raise HTTPException(404, "photo not found")
    return FileResponse(thumb, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@router.get("/photos/{photo_id}/text", response_model=PhotoTextResponse)
def photo_text(photo_id: int, conn: psycopg.Connection = Depends(get_conn)) -> PhotoTextResponse:
    """The text read from the photo, with positions when the engine gives them."""
    result = services.photo_text(conn, photo_id)
    if result is None:
        raise HTTPException(404, "photo not found")
    return result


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


@router.get("/people", response_model=PeopleResponse)
def people(conn: psycopg.Connection = Depends(get_conn)) -> PeopleResponse:
    return services.people(conn)


@router.post("/people/name", response_model=PeopleResponse)
def name_faces(body: NameFacesRequest, conn: psycopg.Connection = Depends(get_conn)) -> PeopleResponse:
    return services.name_faces(conn, body.face_ids, body.name)


@router.post("/people/unname", response_model=PeopleResponse)
def unname_faces(body: FaceIdsRequest, conn: psycopg.Connection = Depends(get_conn)) -> PeopleResponse:
    return services.unname_faces(conn, body.face_ids)


@router.get("/faces/{face_id}/crop")
def face_crop(face_id: int, conn: psycopg.Connection = Depends(get_conn)) -> Response:
    crop = services.face_crop(conn, face_id)
    if crop is None:
        raise HTTPException(404, "face not found")
    return Response(crop, media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


@router.get("/cleanup", response_model=CleanupResponse)
def cleanup_suggestions(conn: psycopg.Connection = Depends(get_conn)) -> CleanupResponse:
    return services.cleanup_suggestions(conn)


@router.post("/cleanup/review", response_model=CleanupResponse)
def cleanup_review(
    conn: psycopg.Connection = Depends(get_conn),
    claude: anthropic.Anthropic = Depends(get_claude),
) -> CleanupResponse:
    try:
        return services.cleanup_review(conn, claude)
    except anthropic.AuthenticationError:
        raise HTTPException(503, "Claude API 登入失效，請在終端機執行 ant auth login / Claude API sign-in expired: run ant auth login")
    except (anthropic.APIConnectionError, anthropic.APIStatusError):
        raise HTTPException(502, "Claude API 暫時無法回應，請稍後再試 / Claude API is not responding, please try again")


@router.post("/cleanup/decide", response_model=CleanupResponse)
def cleanup_decide(body: CleanupDecision, conn: psycopg.Connection = Depends(get_conn)) -> CleanupResponse:
    return services.cleanup_decide(conn, body.photo_ids, body.decision)


@router.get("/cleanup/list.txt", response_class=PlainTextResponse)
def cleanup_list(conn: psycopg.Connection = Depends(get_conn)) -> PlainTextResponse:
    return PlainTextResponse(
        services.cleanup_list(conn),
        headers={"Content-Disposition": 'attachment; filename="memora-cleanup-list.txt"'},
    )


@router.get("/trash", response_model=TrashResponse)
def trash_list(conn: psycopg.Connection = Depends(get_conn)) -> TrashResponse:
    return services.trash_list(conn)


@router.post("/trash", response_model=TrashResponse)
def trash_move(body: TrashRequest, conn: psycopg.Connection = Depends(get_conn)) -> TrashResponse:
    return services.trash_move(conn, body.photo_ids)


@router.post("/trash/restore", response_model=TrashResponse)
def trash_restore(body: PhotoIdsRequest, conn: psycopg.Connection = Depends(get_conn)) -> TrashResponse:
    return services.trash_restore(conn, body.photo_ids)


@router.get("/trips", response_model=TripsResponse)
def list_trips(conn: psycopg.Connection = Depends(get_conn)) -> TripsResponse:
    return services.list_trips(conn)


@router.post("/trips/detect", response_model=TripsResponse)
def detect_trips(conn: psycopg.Connection = Depends(get_conn)) -> TripsResponse:
    return services.detect_trips(conn)


@router.get("/trips/{trip_id}", response_model=TripDetail)
def trip_detail(trip_id: int, conn: psycopg.Connection = Depends(get_conn)) -> TripDetail:
    detail = services.trip_detail(conn, trip_id)
    if detail is None:
        raise HTTPException(404, "trip not found")
    return detail


def _trip_edit(conn: psycopg.Connection, action) -> TripDetail:
    conn.autocommit = True
    try:
        trip_id = action()
    except trips.TripError as error:
        raise HTTPException(422, str(error))
    return services.trip_detail(conn, trip_id)


@router.patch("/trips/{trip_id}", response_model=TripDetail)
def rename_trip(trip_id: int, body: TripRename, conn: psycopg.Connection = Depends(get_conn)) -> TripDetail:
    return _trip_edit(conn, lambda: trips.rename(conn, trip_id, body.name) or trip_id)


@router.post("/trips/merge", response_model=TripDetail)
def merge_trips(body: TripMerge, conn: psycopg.Connection = Depends(get_conn)) -> TripDetail:
    return _trip_edit(conn, lambda: trips.merge(conn, body.trip_ids))


@router.post("/trips/{trip_id}/split", response_model=TripDetail)
def split_trip(trip_id: int, body: TripSplit, conn: psycopg.Connection = Depends(get_conn)) -> TripDetail:
    """Returns the new, later trip."""
    return _trip_edit(conn, lambda: trips.split(conn, trip_id, body.at.replace(tzinfo=None)))


@router.get("/trips/{trip_id}/vlogs", response_model=VlogsResponse)
def trip_vlogs(trip_id: int, conn: psycopg.Connection = Depends(get_conn)) -> VlogsResponse:
    return services.trip_vlogs(conn, trip_id)


@router.post("/trips/{trip_id}/vlogs", response_model=VlogOut, status_code=202)
def start_vlog(trip_id: int, body: VlogRequest, conn: psycopg.Connection = Depends(get_conn)) -> VlogOut:
    """Starts rendering in the background; poll GET /api/vlogs/{id}."""
    try:
        return services.start_vlog(conn, trip_id, **body.model_dump())
    except vlog.VlogError as error:
        raise HTTPException(422, str(error))


@router.get("/vlogs/{vlog_id}", response_model=VlogOut)
def get_vlog(vlog_id: int, conn: psycopg.Connection = Depends(get_conn)) -> VlogOut:
    row = vlog.get_vlog(conn, vlog_id)
    if row is None:
        raise HTTPException(404, "vlog not found")
    return services.vlog_out(row)


@router.get("/vlogs/{vlog_id}/video")
def vlog_video(vlog_id: int, conn: psycopg.Connection = Depends(get_conn)) -> FileResponse:
    row = vlog.get_vlog(conn, vlog_id)
    if row is None or row["status"] != "done" or not row["output_path"]:
        raise HTTPException(404, "video not ready")
    path = Path(row["output_path"])
    if not path.is_file() or not path.resolve().is_relative_to(settings.vlog_dir.resolve()):
        raise HTTPException(404, "video not found")
    return FileResponse(path, media_type="video/mp4", filename=f"vlog-{vlog_id}.mp4")
