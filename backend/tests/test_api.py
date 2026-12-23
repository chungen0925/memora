"""HTTP layer tests against the real database; no Claude calls."""

import pytest
from fastapi.testclient import TestClient

from app import services
from app.main import app
from app.routes import get_claude

client = TestClient(app)


def any_photo_id():
    from app.db import connect

    with connect() as conn:
        row = conn.execute("SELECT id FROM photos ORDER BY id LIMIT 1").fetchone()
    if row is None:
        pytest.skip("no photos ingested yet")
    return row[0]


def test_thumbnail_is_served():
    response = client.get(f"/api/photos/{any_photo_id()}/thumb")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.content[:3] == b"\xff\xd8\xff"


def test_unknown_thumbnail_is_404():
    assert client.get("/api/photos/999999/thumb").status_code == 404


@pytest.mark.parametrize("body", [{}, {"question": ""}, {"question": "x" * 501}])
def test_chat_rejects_bad_questions(body):
    assert client.post("/api/chat", json=body).status_code == 422


@pytest.mark.parametrize("folder", ["../backend", "/etc", "../../..", "does-not-exist"])
def test_ingest_only_reads_inside_photo_root(folder):
    app.dependency_overrides[get_claude] = lambda: None
    try:
        response = client.post("/api/ingest", json={"folder": folder})
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 400


def test_folder_inside_root_is_allowed(tmp_path, monkeypatch):
    monkeypatch.setattr(services.settings, "photo_root", tmp_path)
    (tmp_path / "trip").mkdir()
    assert services.resolve_photo_folder("trip") == (tmp_path / "trip").resolve()
    with pytest.raises(services.FolderNotAllowed):
        services.resolve_photo_folder("trip/../..")
