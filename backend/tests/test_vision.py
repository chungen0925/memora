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
    for table in ("photos", "tag_usage"):
        connection.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")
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


class FakeBatches:
    """Stands in for client.messages.batches: in progress once, then ended."""

    def __init__(self, replies):
        self.replies = replies  # custom_id -> (stop_reason, text) or "errored"
        self.created = None
        self.polls = 0

    def create(self, requests):
        self.created = requests
        return SimpleNamespace(id="batch_1", processing_status="in_progress")

    def retrieve(self, batch_id):
        self.polls += 1
        return SimpleNamespace(id=batch_id, processing_status="ended")

    def results(self, batch_id):
        for request in self.created:
            reply = self.replies[request["custom_id"]]
            if reply == "errored":
                yield SimpleNamespace(custom_id=request["custom_id"], result=SimpleNamespace(type="errored"))
                continue
            stop_reason, text = reply
            message = SimpleNamespace(
                stop_reason=stop_reason,
                content=[SimpleNamespace(type="text", text=text)],
                usage=SimpleNamespace(input_tokens=500, output_tokens=40),
            )
            yield SimpleNamespace(custom_id=request["custom_id"], result=SimpleNamespace(type="succeeded", message=message))


def test_batch_mode_labels_all_pending_photos_in_one_batch(conn, tmp_path):
    from app.vision import label_pending_batch

    good, cut, failed = (add_photo(conn, tmp_path, n) for n in ("a", "b", "c"))
    batches = FakeBatches({
        f"photo-{good}": ("end_turn", '{"tags": ["海邊", "夕陽"], "description": "海邊夕陽。"}'),
        f"photo-{cut}": ("max_tokens", '{"tags": ["海'),
        f"photo-{failed}": "errored",
    })
    client = SimpleNamespace(messages=SimpleNamespace(batches=batches))

    report = label_pending_batch(conn, client, thumb_dir=tmp_path, sleep=lambda s: None)

    assert len(batches.created) == 3 and batches.polls == 1
    params = batches.created[0]["params"]
    assert params["output_config"]["format"]["type"] == "json_schema"
    assert params["messages"][0]["content"][0]["type"] == "image"
    rows = dict(conn.execute("SELECT id, ai_description FROM photos").fetchall())
    assert rows == {good: "海邊夕陽。", cut: None, failed: None}
    errors = {r.photo_id: r.error for r in report.results}
    assert errors == {good: None, cut: "no usable output: max_tokens", failed: "batch request errored"}
