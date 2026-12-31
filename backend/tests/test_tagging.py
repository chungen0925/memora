"""The labelling queue: budget, retries, resuming. Fake Claude client, no cost."""

from types import SimpleNamespace

import pytest

from app import tagging
from app.db import connect
from app.vision import PhotoLabel
from tests.test_vision import FakeBatches, FakeMessages, add_photo


@pytest.fixture
def conn():
    connection = connect()
    for table in ("photos", "tag_usage"):
        connection.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")
    yield connection
    connection.rollback()
    connection.close()


def label(n=1):
    return [("end_turn", PhotoLabel(tags=["海邊"], description="海邊。"))] * n


def client(messages):
    return SimpleNamespace(messages=messages)


def status(conn):
    return dict(conn.execute("SELECT id, tag_status FROM photos").fetchall())


def test_only_photos_and_live_photos_are_sent(conn, tmp_path):
    photo, live, shot, video = (add_photo(conn, tmp_path, n) for n in "abcd")
    conn.execute("UPDATE photos SET media_type = 'live_photo' WHERE id = %s", (live,))
    conn.execute("UPDATE photos SET media_type = 'screenshot' WHERE id = %s", (shot,))
    conn.execute("UPDATE photos SET media_type = 'video' WHERE id = %s", (video,))
    messages = FakeMessages(label(2))

    tagging.run(conn, client(messages), thumb_dir=tmp_path)

    assert len(messages.requests) == 2
    assert status(conn) == {photo: "tagged", live: "tagged", shot: "skipped", video: "skipped"}


def test_failures_are_retried_on_later_runs_then_given_up(conn, tmp_path):
    photo = add_photo(conn, tmp_path, "a")
    for attempt in range(1, 4):
        tagging.run(conn, client(FakeMessages([("refusal", None)])), thumb_dir=tmp_path)
        expected = "failed" if attempt == 3 else "pending"
        assert conn.execute("SELECT tag_status, tag_attempts, tag_error FROM photos").fetchone() == (
            expected, attempt, "no usable output: refusal",
        )
    # Given up: the next run sends nothing.
    assert tagging.run(conn, client(FakeMessages([])), thumb_dir=tmp_path).results == []

    assert tagging.retry_failed(conn) == 1
    tagging.run(conn, client(FakeMessages(label())), thumb_dir=tmp_path)
    assert status(conn) == {photo: "tagged"}


def test_budget_stops_before_going_over(conn, tmp_path):
    for n in "abcde":
        add_photo(conn, tmp_path, n)
    # Each fake reply: 1000 in + 80 out tokens = US$0.00014 at Haiku 5.5 prices.
    report = tagging.run(conn, client(FakeMessages(label(5))), thumb_dir=tmp_path, budget_usd=0.0005)

    assert sum(1 for r in report.results if r.label) == 3
    assert report.cost_usd == pytest.approx(0.00042) and report.cost_usd <= 0.0005
    assert "budget" in report.stopped
    assert list(status(conn).values()).count("pending") == 2


def test_interrupted_run_keeps_what_it_saved_and_records_the_cost(conn, tmp_path):
    first, second = add_photo(conn, tmp_path, "a"), add_photo(conn, tmp_path, "b")

    class Interrupted(FakeMessages):
        def parse(self, **request):
            if self.requests:
                raise KeyboardInterrupt
            return super().parse(**request)

    with pytest.raises(KeyboardInterrupt):
        tagging.run(conn, client(Interrupted(label(2))), thumb_dir=tmp_path)

    assert status(conn) == {first: "tagged", second: "pending"}
    assert tagging.progress(conn)["spent_usd"] == pytest.approx(0.0001)  # 0.00014 rounded to 4 places

    messages = FakeMessages(label())
    tagging.run(conn, client(messages), thumb_dir=tmp_path)
    assert len(messages.requests) == 1 and status(conn) == {first: "tagged", second: "tagged"}


def test_a_batch_left_behind_is_collected_not_paid_for_again(conn, tmp_path):
    a, b = add_photo(conn, tmp_path, "a"), add_photo(conn, tmp_path, "b")
    reply = ("end_turn", '{"tags": ["海邊"], "description": "海邊。"}')
    batches = FakeBatches({f"photo-{a}": reply, f"photo-{b}": reply})
    batches.retrieve = lambda batch_id: SimpleNamespace(id=batch_id, processing_status="in_progress")

    def interrupt(seconds):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        tagging.run_batch(conn, client(SimpleNamespace(batches=batches)), thumb_dir=tmp_path, sleep=interrupt)
    assert status(conn) == {a: "queued", b: "queued"}
    assert tagging.open_batches(conn) == ["batch_1"]

    later = FakeBatches({f"photo-{a}": reply, f"photo-{b}": reply})
    later.created = batches.created  # the same batch, now finished
    later.create = lambda requests: pytest.fail("submitted a second batch")
    report = tagging.run_batch(conn, client(SimpleNamespace(batches=later)), thumb_dir=tmp_path, sleep=lambda s: None)

    assert status(conn) == {a: "tagged", b: "tagged"}
    assert report.batch and report.cost_usd == pytest.approx(2 * (500 * 0.1 + 40 * 0.5) / 1e6 / 2)


def test_batch_budget_limits_how_many_photos_are_sent(conn, tmp_path):
    ids = [add_photo(conn, tmp_path, n) for n in "abc"]
    reply = ("end_turn", '{"tags": ["海邊"], "description": "海邊。"}')
    batches = FakeBatches({f"photo-{i}": reply for i in ids})
    # First guess per photo at half price: (1700*0.1 + 400*0.5) / 1e6 / 2 = US$0.000185
    report = tagging.run_batch(conn, client(SimpleNamespace(batches=batches)), thumb_dir=tmp_path,
                               budget_usd=0.0004, sleep=lambda s: None)
    assert len(batches.created) == 2 and "sent 2" in report.stopped


def test_progress_counts_by_status(conn, tmp_path):
    add_photo(conn, tmp_path, "a")
    shot = add_photo(conn, tmp_path, "b")
    conn.execute("UPDATE photos SET media_type = 'screenshot' WHERE id = %s", (shot,))
    tagging.run(conn, client(FakeMessages(label())), thumb_dir=tmp_path)
    p = tagging.progress(conn)
    assert (p["tagged"], p["skipped"], p["pending"]) == (1, 1, 0)
    assert p["spent_usd"] == pytest.approx(0.0001)
