"""Request and response bodies of the HTTP API."""

from datetime import datetime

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
