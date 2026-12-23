"""Uses a fake Claude client: no API calls, no cost. Needs the database running."""

from types import SimpleNamespace

import pytest
from PIL import Image

from app.db import connect
from app.vision import PhotoLabel, label_pending


@pytest.fixture
def conn():
    connection = connect()
    # label_pending commits, so point "photos" at a temp copy that disappears
    # with this connection instead of touching real rows.
    connection.execute("CREATE TEMP TABLE photos (LIKE public.photos INCLUDING ALL)")
    yield connection
    connection.rollback()
    connection.close()


class FakeMessages:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def parse(self, **request):
        self.requests.append(request)
        stop_reason, label = self.replies.pop(0)
        return SimpleNamespace(
            stop_reason=stop_reason,
            parsed_output=label,
            usage=SimpleNamespace(input_tokens=1000, output_tokens=80),
        )


def add_photo(conn, thumbs, name):
    photo_id = conn.execute(
        "INSERT INTO photos (file_path) VALUES (%s) RETURNING id", (f"test://{name}",)
    ).fetchone()[0]
    Image.new("RGB", (40, 30), "blue").save(thumbs / f"{photo_id}.jpg")
    return photo_id


def test_saves_labels_and_skips_unusable_replies(conn, tmp_path):
    good, refused = add_photo(conn, tmp_path, "beach"), add_photo(conn, tmp_path, "other")
    messages = FakeMessages([
        ("end_turn", PhotoLabel(tags=["海邊", " 夕陽", "兩個人"], description="兩個人在海邊看夕陽。 ")),
        ("refusal", None),
    ])

    report = label_pending(conn, SimpleNamespace(messages=messages), thumb_dir=tmp_path)

    rows = dict(
        (r[0], r[1:]) for r in conn.execute("SELECT id, ai_tags, ai_description FROM photos")
    )
    assert rows[good] == ("海邊 夕陽 兩個人", "兩個人在海邊看夕陽。")
    assert rows[refused] == (None, None)
    assert [r.error for r in report.results] == [None, "no usable output: refusal"]
    assert report.input_tokens == 2000

    image = messages.requests[0]["messages"][0]["content"][0]
    assert image["type"] == "image" and image["source"]["media_type"] == "image/jpeg"


def test_labelled_photos_are_not_sent_again(conn, tmp_path):
    add_photo(conn, tmp_path, "a")
    messages = FakeMessages([("end_turn", PhotoLabel(tags=["人物"], description="一個人。"))])
    label_pending(conn, SimpleNamespace(messages=messages), thumb_dir=tmp_path)

    second = label_pending(conn, SimpleNamespace(messages=FakeMessages([])), thumb_dir=tmp_path)
    assert second.results == []
