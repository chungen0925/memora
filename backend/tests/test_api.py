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


def test_people_lists_named_and_unnamed_faces():
    response = client.get("/api/people")
    assert response.status_code == 200
    assert set(response.json()) == {"people", "unnamed"}


@pytest.mark.parametrize(
    "body",
    [{}, {"face_ids": [], "name": "Mom"}, {"face_ids": [1], "name": "   "}, {"face_ids": [1], "name": "x" * 51}],
)
def test_naming_rejects_bad_input(body):
    assert client.post("/api/people/name", json=body).status_code == 422


def test_unknown_face_crop_is_404():
    assert client.get("/api/faces/999999/crop").status_code == 404


def test_face_crop_is_a_jpeg():
    from app.db import connect

    with connect() as conn:
        row = conn.execute("SELECT id FROM faces ORDER BY id LIMIT 1").fetchone()
    if row is None:
        pytest.skip("no faces scanned yet")
    response = client.get(f"/api/faces/{row[0]}/crop")
    assert response.status_code == 200 and response.content[:3] == b"\xff\xd8\xff"


def test_cleanup_lists_groups_and_summary():
    response = client.get("/api/cleanup")
    assert response.status_code == 200
    assert set(response.json()) == {"summary", "groups"}


@pytest.mark.parametrize(
    "body", [{}, {"photo_ids": [], "decision": "remove"}, {"photo_ids": [1], "decision": "delete"}]
)
def test_cleanup_decide_rejects_bad_input(body):
    assert client.post("/api/cleanup/decide", json=body).status_code == 422


def test_cleanup_list_is_a_text_download():
    response = client.get("/api/cleanup/list.txt")
    assert response.status_code == 200
    assert response.text.startswith("# Memora cleanup list")
    assert "attachment" in response.headers["content-disposition"]


@pytest.mark.parametrize(
    "body", [{"photo_ids": [1]}, {"photo_ids": [1], "confirm": False}, {"photo_ids": [], "confirm": True}]
)
def test_trash_needs_an_explicit_confirmation(body):
    assert client.post("/api/trash", json=body).status_code == 422


def test_trash_never_moves_unapproved_photos():
    response = client.post("/api/trash", json={"photo_ids": [999999], "confirm": True})
    assert response.status_code == 200
    assert response.json()["moved"] == [] and response.json()["skipped"] == ["#999999: not approved for cleanup"]


def test_chat_history_is_limited():
    turns = [{"question": f"q{i}"} for i in range(7)]
    assert client.post("/api/chat", json={"question": "x", "history": turns}).status_code == 422


def test_photo_text_endpoint():
    assert client.get("/api/photos/999999999/text").status_code == 404


def test_tagging_progress():
    body = client.get("/api/tagging").json()
    assert set(body) == {"pending", "queued", "tagged", "failed", "skipped", "spent_usd"}
    assert all(isinstance(body[k], int) for k in ("pending", "queued", "tagged", "failed", "skipped"))


def test_trips_list_and_unknown_trip():
    assert "trips" in client.get("/api/trips").json()
    assert client.get("/api/trips/999999").status_code == 404
    assert client.patch("/api/trips/999999", json={"name": "x"}).status_code == 422
    assert client.post("/api/trips/merge", json={"trip_ids": [1]}).status_code == 422


def test_vlog_api_rejects_unknown_trips_and_music():
    assert client.post("/api/trips/999999/vlogs", json={}).status_code == 422
    assert client.post("/api/trips/999999/vlogs", json={"orientation": "square"}).status_code == 422
    assert client.post("/api/trips/1/vlogs", json={"music": "../../.env"}).status_code == 422
    assert client.get("/api/vlogs/999999").status_code == 404
    assert client.get("/api/vlogs/999999/video").status_code == 404
