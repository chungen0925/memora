"""Trash: only approved photos move, restore puts them back, purge waits 30 days."""

from datetime import datetime, timedelta, timezone

import pytest

from app import repository, trash
from app.db import connect
from app.ingest import find_photos


@pytest.fixture
def root(tmp_path, monkeypatch):
    photos = tmp_path / "photos"
    (photos / "trip").mkdir(parents=True)
    monkeypatch.setattr(trash.settings, "photo_root", photos)
    return photos


@pytest.fixture
def conn():
    connection = connect()
    for table in ("photos", "cleanup_decisions"):
        connection.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")
    yield connection
    connection.rollback()
    connection.close()


def add(conn, path, approved=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xd8\xff fake jpeg")
    photo_id = conn.execute(
        "INSERT INTO photos (file_path, file_bytes) VALUES (%s, 13) RETURNING id", (str(path),)
    ).fetchone()[0]
    if approved:
        conn.execute("INSERT INTO cleanup_decisions (photo_id, decision) VALUES (%s, 'remove')", (photo_id,))
    return photo_id


def test_only_approved_photos_move_to_trash(conn, root, monkeypatch):
    monkeypatch.setattr(conn, "commit", lambda: None)  # keep the temp tables
    approved = add(conn, root / "trip" / "a.jpg")
    not_approved = add(conn, root / "trip" / "b.jpg", approved=False)

    report = trash.move_to_trash(conn, [approved, not_approved])

    assert report.moved == [approved]
    assert report.skipped == [(not_approved, "not approved for cleanup")]
    assert not (root / "trip" / "a.jpg").exists()
    assert (root / ".trash" / f"{approved}-a.jpg").is_file()
    assert (root / "trip" / "b.jpg").is_file()
    assert [r["id"] for r in trash.list_trash(conn)] == [approved]
    assert trash.list_trash(conn)[0]["days_left"] == trash.RETENTION_DAYS


def test_files_outside_the_photo_folder_are_never_moved(conn, root, tmp_path, monkeypatch):
    monkeypatch.setattr(conn, "commit", lambda: None)
    outside = add(conn, tmp_path / "elsewhere" / "c.jpg")
    report = trash.move_to_trash(conn, [outside])
    assert report.moved == [] and report.skipped == [(outside, "outside the photo folder")]
    assert (tmp_path / "elsewhere" / "c.jpg").is_file()


def test_restore_puts_the_file_back_and_keeps_it(conn, root, monkeypatch):
    monkeypatch.setattr(conn, "commit", lambda: None)
    photo_id = add(conn, root / "trip" / "a.jpg")
    trash.move_to_trash(conn, [photo_id])

    report = trash.restore(conn, [photo_id])

    assert report.moved == [photo_id]
    assert (root / "trip" / "a.jpg").is_file()
    assert trash.list_trash(conn) == []
    decision = conn.execute("SELECT decision FROM cleanup_decisions WHERE photo_id = %s", (photo_id,)).fetchone()
    assert decision == ("keep",)


def test_trashed_photos_are_left_out_of_search(conn, root, monkeypatch):
    monkeypatch.setattr(conn, "commit", lambda: None)
    kept = add(conn, root / "trip" / "keep.jpg", approved=False)
    gone = add(conn, root / "trip" / "gone.jpg")
    trash.move_to_trash(conn, [gone])
    assert [r["id"] for r in repository.search_metadata(conn, repository.Filters())] == [kept]


def test_purge_deletes_only_what_waited_30_days(conn, root, tmp_path, monkeypatch):
    monkeypatch.setattr(conn, "commit", lambda: None)
    old, recent = add(conn, root / "trip" / "old.jpg"), add(conn, root / "trip" / "new.jpg")
    trash.move_to_trash(conn, [old, recent])
    conn.execute("UPDATE photos SET trashed_at = now() - interval '31 days' WHERE id = %s", (old,))

    rows = trash.expired(conn)
    assert [r["id"] for r in rows] == [old]
    assert trash.purge(conn, rows, thumb_dir=tmp_path) == 1
    assert not (root / ".trash" / f"{old}-old.jpg").exists()
    assert (root / ".trash" / f"{recent}-new.jpg").is_file()
    assert conn.execute("SELECT id FROM photos ORDER BY id").fetchall() == [(recent,)]


def test_nothing_is_expired_before_30_days(conn, root, monkeypatch):
    monkeypatch.setattr(conn, "commit", lambda: None)
    photo_id = add(conn, root / "trip" / "a.jpg")
    trash.move_to_trash(conn, [photo_id])
    in_29_days = datetime.now(timezone.utc) + timedelta(days=29)
    assert trash.expired(conn, now=in_29_days) == []


def test_ingest_skips_the_trash_folder(root):
    (root / ".trash").mkdir()
    (root / ".trash" / "1-a.jpg").write_bytes(b"x")
    (root / "trip" / "b.jpg").write_bytes(b"x")
    assert [p.name for p in find_photos(root)] == ["b.jpg"]


def add_live(conn, still):
    photo_id = add(conn, still)
    video = still.with_suffix(".MOV")
    video.write_bytes(b"fake mov")
    conn.execute("UPDATE photos SET live_video_path = %s, content_hash = %s WHERE id = %s", (str(video), f"test-{photo_id}", photo_id))
    return photo_id, video


def test_live_photo_video_goes_to_trash_and_back_with_its_photo(conn, root, monkeypatch):
    monkeypatch.setattr(conn, "commit", lambda: None)
    photo_id, video = add_live(conn, root / "trip" / "IMG_1.HEIC")

    trash.move_to_trash(conn, [photo_id])
    assert not video.exists() and (root / ".trash" / f"{photo_id}-IMG_1.MOV").is_file()

    trash.restore(conn, [photo_id])
    assert video.is_file() and not (root / ".trash" / f"{photo_id}-IMG_1.MOV").exists()


def test_purge_remembers_the_content_and_deletes_the_live_video(conn, root, tmp_path, monkeypatch):
    monkeypatch.setattr(conn, "commit", lambda: None)
    photo_id, _ = add_live(conn, root / "trip" / "IMG_2.HEIC")
    trash.move_to_trash(conn, [photo_id])
    conn.execute("UPDATE photos SET trashed_at = now() - interval '31 days' WHERE id = %s", (photo_id,))

    trash.purge(conn, trash.expired(conn), thumb_dir=tmp_path)

    assert not (root / ".trash" / f"{photo_id}-IMG_2.MOV").exists()
    assert conn.execute("SELECT 1 FROM purged_hashes WHERE content_hash = %s", (f"test-{photo_id}",)).fetchone()
