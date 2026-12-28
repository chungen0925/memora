"""What the API does, between the HTTP layer and the database."""

import io
from pathlib import Path

import anthropic
import psycopg

from PIL import Image

from app import embedding, faces, repository, vision
from app.agent import build_graph
from app.claude import ClaudeLlm
from app.config import settings
from app.ingest import THUMB_DIR, ingest_folder
from app.schemas import ChatResponse, FaceGroup, IngestResponse, PeopleResponse, Person, PhotoOut

FACE_CROP_SIZE = 160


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
    scan = faces.scan_pending(conn)
    return IngestResponse(
        added=report.added,
        skipped=report.skipped,
        failed=[p.name for p, _ in report.failed],
        labelled=sum(1 for r in labels.results if r.label),
        label_failed=sum(1 for r in labels.results if not r.label),
        embedded=embedded,
        faces_found=scan.faces,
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
