"""Request and response bodies of the HTTP API."""

from datetime import datetime

from typing import Literal

from pydantic import BaseModel, Field


class PastTurn(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    plan: dict | None = None  # the search conditions used for that question


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    # Earlier turns of this conversation, oldest first, so a follow-up such as
    # "only the ones from Tokyo" can build on the last search.
    history: list[PastTurn] = Field(default_factory=list, max_length=6)


class PhotoOut(BaseModel):
    id: int
    file_path: str
    taken_at: datetime | None
    place_name: str | None
    country_code: str | None = None
    media_type: str = "photo"  # photo | screenshot | video | live_photo
    description: str | None = None
    people: list[str] = []  # names given to faces in this photo
    ocr_text: str | None = None  # text read from the photo (signs, menus, tickets)


class ChatResponse(BaseModel):
    answer: str
    photos: list[PhotoOut]
    vlog: "VlogOut | None" = None  # route "vlog": the job started for the trip
    trip: "TripOut | None" = None
    route: str  # metadata | semantic | mixed
    relaxed: bool  # True when the first plan found nothing and was widened once
    plan: dict  # the search conditions Claude chose, for the UI and debugging


class IngestRequest(BaseModel):
    folder: str = Field(description="Folder inside the project's photos/ folder")


class TextLineOut(BaseModel):
    content: str
    polygon: list[float] | None = None  # fractions of the image: x1,y1,x2,y2,...
    confidence: float | None = None


class PhotoTextResponse(BaseModel):
    engine: str | None  # None: not read yet
    lines: list[TextLineOut]


class IngestResponse(BaseModel):
    added: int
    skipped: int
    duplicates: int = 0  # same content already stored
    moved: int = 0  # known photo found at a new path
    failed: list[str]
    labelled: int
    label_failed: int
    embedded: int
    faces_found: int
    text_found: int = 0  # photos with readable text


class TripOut(BaseModel):
    id: int
    name: str
    started_at: datetime
    ended_at: datetime
    region: str | None
    country_code: str | None
    locked: bool  # renamed, merged or split by the user
    photo_count: int
    cover_id: int | None


class TripDetail(BaseModel):
    trip: TripOut
    photos: list[PhotoOut]


class TripsResponse(BaseModel):
    trips: list[TripOut]


class TripRename(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class TripMerge(BaseModel):
    trip_ids: list[int] = Field(min_length=2, max_length=20)


class TripSplit(BaseModel):
    at: datetime  # photos from this time on become a new trip


class VlogRequest(BaseModel):
    orientation: Literal["vertical", "horizontal"] = "vertical"
    title: str | None = Field(default=None, max_length=40)
    music: str | None = Field(default=None, max_length=200)  # a file name from GET /api/music
    max_clips: int = Field(default=40, ge=5, le=120)


class VlogOut(BaseModel):
    id: int
    trip_id: int | None
    status: Literal["queued", "running", "done", "failed"]
    orientation: str
    title: str | None
    music: str | None
    clip_count: int
    duration_seconds: float | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    video_url: str | None


class VlogsResponse(BaseModel):
    vlogs: list[VlogOut]
    music: list[str]  # files in the music folder


class TaggingProgress(BaseModel):
    pending: int
    queued: int
    tagged: int
    failed: int
    skipped: int  # screenshots and videos, not labelled on purpose
    spent_usd: float


class Person(BaseModel):
    id: int
    name: str
    photo_count: int
    face_id: int  # the clearest face, for the picture
    face_ids: list[int]


class FaceGroup(BaseModel):
    id: int
    face_ids: list[int]  # clearest first
    photo_count: int


class PeopleResponse(BaseModel):
    people: list[Person]
    unnamed: list[FaceGroup]


class NameFacesRequest(BaseModel):
    face_ids: list[int] = Field(min_length=1, max_length=500)
    name: str = Field(min_length=1, max_length=50, pattern=r"\S")


class FaceIdsRequest(BaseModel):
    face_ids: list[int] = Field(min_length=1, max_length=500)


class CleanupPhoto(BaseModel):
    id: int
    file_path: str
    taken_at: datetime | None
    width: int | None
    height: int | None
    file_bytes: int | None
    suggestion: str  # keep | remove
    reason_zh: str
    reason_en: str
    decision: str | None  # remove (approved for the list) | keep | None (not decided)


class CleanupGroup(BaseModel):
    key: str
    kind: str  # duplicate | similar
    reviewed: bool  # True when Claude made the suggestion, False for the local pick
    photos: list[CleanupPhoto]


class CleanupSummary(BaseModel):
    groups: int
    suggested: int  # photos suggested for cleanup and not decided yet
    suggested_bytes: int
    approved: int  # photos the user approved for the cleanup list
    approved_bytes: int
    unreviewed: int  # groups Claude has not looked at
    trashed: int = 0  # photos in the trash folder, restorable


class CleanupResponse(BaseModel):
    summary: CleanupSummary
    groups: list[CleanupGroup]


class CleanupDecision(BaseModel):
    photo_ids: list[int] = Field(min_length=1, max_length=500)
    decision: Literal["remove", "keep"] | None  # None takes the decision back


class PhotoIdsRequest(BaseModel):
    photo_ids: list[int] = Field(min_length=1, max_length=500)


class TrashRequest(BaseModel):
    photo_ids: list[int] = Field(min_length=1, max_length=500)
    confirm: Literal[True]  # the UI sends this only after the user confirms


class TrashItem(BaseModel):
    id: int
    file_path: str
    trashed_at: datetime
    days_left: int
    file_bytes: int | None


class TrashResponse(BaseModel):
    items: list[TrashItem]
    retention_days: int
    moved: list[int] = []
    skipped: list[str] = []  # "#12: reason"


ChatResponse.model_rebuild()
