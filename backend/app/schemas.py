"""Request and response bodies of the HTTP API."""

from datetime import datetime

from typing import Literal

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)


class PhotoOut(BaseModel):
    id: int
    file_path: str
    taken_at: datetime | None
    place_name: str | None
    country_code: str | None = None
    description: str | None = None
    people: list[str] = []  # names given to faces in this photo


class ChatResponse(BaseModel):
    answer: str
    photos: list[PhotoOut]
    route: str  # metadata | semantic | mixed
    relaxed: bool  # True when the first plan found nothing and was widened once
    plan: dict  # the search conditions Claude chose, for the UI and debugging


class IngestRequest(BaseModel):
    folder: str = Field(description="Folder inside the project's photos/ folder")


class IngestResponse(BaseModel):
    added: int
    skipped: int
    failed: list[str]
    labelled: int
    label_failed: int
    embedded: int
    faces_found: int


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


class CleanupResponse(BaseModel):
    summary: CleanupSummary
    groups: list[CleanupGroup]


class CleanupDecision(BaseModel):
    photo_ids: list[int] = Field(min_length=1, max_length=500)
    decision: Literal["remove", "keep"] | None  # None takes the decision back
