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
    description: str | None = None


class ChatResponse(BaseModel):
    answer: str
    photos: list[PhotoOut]


class IngestRequest(BaseModel):
    folder: str = Field(description="Folder inside the project's photos/ folder")


class IngestResponse(BaseModel):
    added: int
    skipped: int
    failed: list[str]
    labelled: int
    label_failed: int
    embedded: int
