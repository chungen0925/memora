"""What the API does, between the HTTP layer and the database."""

import io
from pathlib import Path

import anthropic
import psycopg

from PIL import Image

from app import cleanup, embedding, faces, ocr, repository, trash, trips, vision, vlog
from app.agent import build_graph
from app.claude import ClaudeLlm
from app.config import settings
from app.ingest import THUMB_DIR, ingest_folder
from app.schemas import (
    TripDetail,
    TripOut,
    TripsResponse,
    VlogOut,
    VlogsResponse,
    ChatResponse,
    CleanupGroup,
    CleanupPhoto,
    CleanupResponse,
    CleanupSummary,
    FaceGroup,
    IngestResponse,
    TrashItem,
    TrashResponse,
    PeopleResponse,
    Person,
    PhotoOut,
    PhotoTextResponse,
    TextLineOut,
)

FACE_CROP_SIZE = 160


class FolderNotAllowed(ValueError):
    pass


def _photo_out(photo: dict) -> PhotoOut:
    path = Path(photo["file_path"])
    root = settings.photo_root.resolve()
    shown = path.relative_to(root) if path.is_relative_to(root) else Path(path.name)
    return PhotoOut(**{**photo, "file_path": str(shown)})


def chat(
    conn: psycopg.Connection,
    client: anthropic.Anthropic,
    question: str,
    history: list[dict] | None = None,
) -> ChatResponse:
    def start_vlog(trip_id: int, orientation: str) -> dict:
        return vlog_out(vlog.get_vlog(conn, vlog.start(conn, trip_id, orientation=orientation))).model_dump(mode="json")

    graph = build_graph(conn, ClaudeLlm(client), embedding.embed_query, make_vlog=start_vlog)
    state = graph.invoke({"question": question, "history": history or []})
    photos = repository.get_photos(conn, state["photo_ids"])
    plan = state["plan"]
    return ChatResponse(
        answer=state["answer"],
        photos=[_photo_out(p) for p in photos],
        route=plan.route,
        relaxed=state["attempts"] > 0,
        plan=plan.model_dump(),
        vlog=state.get("vlog"),
        trip=TripOut(**state["trip"]) if state.get("trip") else None,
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
    texts = ocr.scan_pending(conn, ocr.default_reader())  # before embedding: the text goes into the vector
    embedded = embedding.embed_pending(conn)
    scan = faces.scan_pending(conn)
    cleanup.measure_pending(conn)
    trips.detect(conn)
    return IngestResponse(
        added=report.added,
        skipped=report.skipped,
        duplicates=report.duplicates,
        moved=report.moved,
        failed=[p.name for p, _ in report.failed],
        labelled=sum(1 for r in labels.results if r.label),
        label_failed=sum(1 for r in labels.results if not r.label),
        embedded=embedded,
        faces_found=scan.faces,
        text_found=texts.with_text,
    )


def people(conn: psycopg.Connection) -> PeopleResponse:
    return PeopleResponse(
        people=[Person(**row) for row in repository.list_people(conn)],
        unnamed=[FaceGroup(**row) for row in repository.list_unnamed_groups(conn)],
    )


def name_faces(conn: psycopg.Connection, face_ids: list[int], name: str) -> PeopleResponse:
    conn.autocommit = True
    faces.name_faces(conn, face_ids, name)
    return people(conn)


def unname_faces(conn: psycopg.Connection, face_ids: list[int]) -> PeopleResponse:
    conn.autocommit = True
    faces.unname_faces(conn, face_ids)
    return people(conn)


def face_crop(conn: psycopg.Connection, face_id: int) -> bytes | None:
    """A square JPEG of the face with some margin, cut from the thumbnail."""
    face = repository.get_face(conn, face_id)
    thumb = THUMB_DIR / f"{face['photo_id']}.jpg" if face else None
    if thumb is None or not thumb.is_file():
        return None
    with Image.open(thumb) as image:
        width, height = image.size
        cx = (face["box_x"] + face["box_w"] / 2) * width
        cy = (face["box_y"] + face["box_h"] / 2) * height
        half = max(face["box_w"] * width, face["box_h"] * height) * 0.8
        crop = image.convert("RGB").crop((int(cx - half), int(cy - half), int(cx + half), int(cy + half)))
    crop = crop.resize((FACE_CROP_SIZE, FACE_CROP_SIZE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    crop.save(out, "JPEG", quality=88)
    return out.getvalue()



def _shown_path(file_path: str) -> str:
    return _photo_out({"id": 0, "file_path": file_path, "taken_at": None, "place_name": None}).file_path


def cleanup_suggestions(conn: psycopg.Connection) -> CleanupResponse:
    """Groups of duplicate or similar photos with a suggestion and the user's decision."""
    decided = cleanup.decisions(conn)
    groups, summary = [], CleanupSummary(groups=0, suggested=0, suggested_bytes=0, approved=0, approved_bytes=0, unreviewed=0)
    for group in cleanup.suggestions(conn):
        photos = []
        for p in sorted(group.photos, key=lambda p: (p["id"] not in group.keep_ids, p["id"])):
            suggestion = "keep" if p["id"] in group.keep_ids else "remove"
            decision = decided.get(p["id"])
            size = p["file_bytes"] or 0
            if decision == "remove":
                summary.approved += 1
                summary.approved_bytes += size
            elif decision is None and suggestion == "remove":
                summary.suggested += 1
                summary.suggested_bytes += size
            reason = group.reasons.get(p["id"], {})
            photos.append(
                CleanupPhoto(
                    id=p["id"],
                    file_path=_shown_path(p["file_path"]),
                    taken_at=p["taken_at"],
                    width=p["width"],
                    height=p["height"],
                    file_bytes=p["file_bytes"],
                    suggestion=suggestion,
                    reason_zh=reason.get("zh", ""),
                    reason_en=reason.get("en", ""),
                    decision=decision,
                )
            )
        groups.append(CleanupGroup(key=group.key, kind=group.kind, reviewed=group.reviewed, photos=photos))
        summary.unreviewed += not group.reviewed
    summary.groups = len(groups)
    summary.trashed = conn.execute("SELECT count(*) FROM photos WHERE trashed_at IS NOT NULL").fetchone()[0]
    return CleanupResponse(summary=summary, groups=groups)


def cleanup_review(conn: psycopg.Connection, client: anthropic.Anthropic) -> CleanupResponse:
    conn.autocommit = True
    cleanup.review_pending(conn, client)
    return cleanup_suggestions(conn)


def cleanup_decide(conn: psycopg.Connection, photo_ids: list[int], decision: str | None) -> CleanupResponse:
    conn.autocommit = True
    cleanup.decide(conn, photo_ids, decision)
    return cleanup_suggestions(conn)


def cleanup_list(conn: psycopg.Connection) -> str:
    """The approved cleanup list as text: one photo path per line. Deletes nothing."""
    paths = [_shown_path(p) for p in cleanup.approved_paths(conn)]
    header = f"# Memora cleanup list: {len(paths)} photos approved for removal (nothing has been deleted)\n"
    return header + "".join(f"{path}\n" for path in paths)



def _trash_response(conn: psycopg.Connection, report: trash.MoveReport | None = None) -> TrashResponse:
    items = [TrashItem(**{**row, "file_path": _shown_path(row["file_path"])}) for row in trash.list_trash(conn)]
    return TrashResponse(
        items=items,
        retention_days=trash.RETENTION_DAYS,
        moved=report.moved if report else [],
        skipped=[f"#{i}: {why}" for i, why in report.skipped] if report else [],
    )


def trash_list(conn: psycopg.Connection) -> TrashResponse:
    return _trash_response(conn)


def trash_move(conn: psycopg.Connection, photo_ids: list[int]) -> TrashResponse:
    """Move approved photos to the trash folder. Never touches unapproved ones."""
    return _trash_response(conn, trash.move_to_trash(conn, photo_ids))


def trash_restore(conn: psycopg.Connection, photo_ids: list[int]) -> TrashResponse:
    return _trash_response(conn, trash.restore(conn, photo_ids))


def photo_text(conn: psycopg.Connection, photo_id: int) -> PhotoTextResponse | None:
    if repository.get_photo(conn, photo_id) is None:
        return None
    engine, lines = repository.text_lines(conn, photo_id)
    return PhotoTextResponse(engine=engine, lines=[TextLineOut(**line) for line in lines])


# --- trips ---------------------------------------------------------------------


def list_trips(conn: psycopg.Connection) -> TripsResponse:
    return TripsResponse(trips=[TripOut(**t) for t in trips.list_trips(conn)])


def trip_detail(conn: psycopg.Connection, trip_id: int) -> TripDetail | None:
    trip = trips.get_trip(conn, trip_id)
    if trip is None:
        return None
    photos = repository.get_photos(conn, trips.trip_photo_ids(conn, trip_id))
    return TripDetail(trip=TripOut(**trip), photos=[_photo_out(p) for p in photos])


def detect_trips(conn: psycopg.Connection) -> TripsResponse:
    conn.autocommit = True
    trips.detect(conn)
    return list_trips(conn)


# --- vlogs ---------------------------------------------------------------------


def vlog_out(row: dict) -> VlogOut:
    done = row["status"] == "done" and row["output_path"] and Path(row["output_path"]).is_file()
    return VlogOut(
        **{k: row[k] for k in ("id", "trip_id", "status", "orientation", "title", "music", "duration_seconds",
                              "error", "created_at", "finished_at")},
        clip_count=len(row["photo_ids"] or []),
        video_url=f"/api/vlogs/{row['id']}/video" if done else None,
    )


def trip_vlogs(conn: psycopg.Connection, trip_id: int) -> VlogsResponse:
    return VlogsResponse(vlogs=[vlog_out(r) for r in vlog.trip_vlogs(conn, trip_id)], music=vlog.list_music())


def start_vlog(conn: psycopg.Connection, trip_id: int, **options) -> VlogOut:
    vlog_id = vlog.start(conn, trip_id, **options)
    return vlog_out(vlog.get_vlog(conn, vlog_id))
