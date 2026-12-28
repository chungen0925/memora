"""Smart cleanup: hashing, grouping, picking, Claude review (fake), decisions."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from app import cleanup, services
from app.cleanup import Group, PhotoVerdict, Review
from app.db import connect


def scene(seed: int) -> np.ndarray:
    """A synthetic photo: random shapes on a gradient."""
    rng = np.random.default_rng(seed)
    image = np.zeros((480, 640, 3), np.uint8)
    image[:] = np.linspace(0, 255, 640, dtype=np.uint8)[None, :, None]
    for _ in range(25):
        color = tuple(int(c) for c in rng.integers(0, 255, 3))
        center = tuple(int(c) for c in rng.integers(0, 640, 2))
        cv2.circle(image, center, int(rng.integers(10, 90)), color, -1)
    return image


def bits(a: int, b: int) -> int:
    return bin((a ^ b) & (2**64 - 1)).count("1")


# --- measurements ------------------------------------------------------------


def test_hash_survives_resize_recompression_and_brightness():
    original = scene(1)
    small = cv2.resize(original, (256, 192))
    _, jpeg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 60])
    copy = cv2.imdecode(jpeg, cv2.IMREAD_COLOR)
    brighter = cv2.convertScaleAbs(original, alpha=1.0, beta=25)
    assert bits(cleanup.phash(original), cleanup.phash(copy)) <= cleanup.DUPLICATE_BITS
    assert bits(cleanup.phash(original), cleanup.phash(brighter)) <= cleanup.DUPLICATE_BITS


def test_different_photos_have_distant_hashes():
    assert bits(cleanup.phash(scene(1)), cleanup.phash(scene(2))) > cleanup.SIMILAR_BITS


def test_blur_lowers_sharpness():
    image = scene(3)
    assert cleanup.sharpness(cv2.GaussianBlur(image, (0, 0), 3)) < 0.5 * cleanup.sharpness(image)


# --- grouping and picking (pure) ---------------------------------------------

T0 = datetime(2025, 7, 13, 15, 0, 0)


def photo(pid, hash_, taken=T0, sharp=100.0, size=(4000, 3000), file_bytes=3_000_000):
    return {"id": pid, "file_path": f"/p/{pid}.jpg", "taken_at": taken, "phash": hash_,
            "sharpness": sharp, "width": size[0], "height": size[1], "file_bytes": file_bytes}


def test_duplicates_group_even_years_apart():
    groups = cleanup.find_groups([photo(1, 0b1011), photo(2, 0b1111, taken=T0 - timedelta(days=900))])
    assert [(g.kind, g.key) for g in groups] == [("duplicate", "1,2")]


def test_similar_shots_group_only_when_close_in_time():
    near = 0xFFFF  # 16 bits differ from 0: too many for a duplicate
    burst = cleanup.find_groups([photo(1, 0), photo(2, near, taken=T0 + timedelta(seconds=3))])
    apart = cleanup.find_groups([photo(1, 0), photo(2, near, taken=T0 + timedelta(hours=2))])
    assert [g.kind for g in burst] == ["similar"]
    assert apart == []


def test_unrelated_photos_and_missing_dates_are_left_alone():
    far = 0x0F0F0F0F0F0F0F0F  # 32 bits differ
    assert cleanup.find_groups([photo(1, 0, taken=None), photo(2, far, taken=None), photo(3, 0xFFFFF, taken=None)]) == []


def test_negative_hashes_compare_like_positive_ones():
    a, b = -1, -2  # all ones vs. all ones but the last bit
    assert [g.kind for g in cleanup.find_groups([photo(1, a), photo(2, b)])] == ["duplicate"]


def test_pick_largest_copy_of_a_duplicate_and_sharpest_shot_of_a_burst():
    dup = Group("duplicate", [photo(1, 0, size=(1600, 1200), sharp=300), photo(2, 0)])
    burst = Group("similar", [photo(1, 0, sharp=40), photo(2, 0, sharp=120), photo(3, 0, sharp=90)])
    assert cleanup.local_pick(dup) == 2
    assert cleanup.local_pick(burst) == 2


# --- Claude review with a fake client ----------------------------------------


class FakeClaude:
    def __init__(self, verdicts):
        self.verdicts = verdicts
        self.messages = self
        self.sent = None

    def parse(self, **kwargs):
        self.sent = kwargs["messages"][0]["content"]
        return SimpleNamespace(stop_reason="end_turn", parsed_output=Review(verdicts=self.verdicts))


@pytest.fixture
def thumbs(tmp_path):
    for pid in (1, 2):
        cv2.imwrite(str(tmp_path / f"{pid}.jpg"), scene(pid))
    return tmp_path


def test_review_uses_claude_choice_and_hides_photo_numbers(thumbs):
    group = Group("similar", [photo(1, 0, sharp=200), photo(2, 0, sharp=100)])
    client = FakeClaude([
        PhotoVerdict(photo=1, keep=False, reason_zh="比照片 2 模糊", reason_en="Blurrier than photo 2"),
        PhotoVerdict(photo=2, keep=True, reason_zh="表情自然", reason_en="Natural expression"),
    ])
    assert cleanup.review_group(client, group, thumbs)
    assert group.reviewed and group.keep_ids == [2]
    assert group.reasons[1] == {"zh": "比另一張模糊", "en": "Blurrier than the other copy"}
    assert sum(1 for part in client.sent if part["type"] == "image") == 2  # thumbnails only


def test_review_never_suggests_removing_every_photo(thumbs):
    group = Group("duplicate", [photo(1, 0, size=(800, 600)), photo(2, 0)])
    client = FakeClaude([
        PhotoVerdict(photo=1, keep=False, reason_zh="小", reason_en="small"),
        PhotoVerdict(photo=2, keep=False, reason_zh="重複", reason_en="duplicate"),
    ])
    cleanup.review_group(client, group, thumbs)
    assert group.keep_ids == [2]


# --- decisions (database, temp tables) ---------------------------------------


@pytest.fixture
def conn():
    connection = connect()
    for table in ("photos", "cleanup_reviews", "cleanup_decisions"):
        connection.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")
    rows = [photo(0, 0, sharp=200), photo(0, 1, taken=T0 + timedelta(seconds=2), sharp=50, file_bytes=1_000),
            photo(0, 0x0F0F0F0F0F0F0F0F)]
    ids = []
    for i, p in enumerate(rows):
        ids.append(connection.execute(
            "INSERT INTO photos (file_path, taken_at, phash, sharpness, width, height, file_bytes)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (f"/elsewhere/{i}.jpg", p["taken_at"], p["phash"], p["sharpness"], p["width"], p["height"], p["file_bytes"]),
        ).fetchone()[0])
    connection.ids = ids
    yield connection
    connection.rollback()
    connection.close()


def test_suggestion_then_approval_then_undo(conn):
    keep, blurry, _ = conn.ids
    result = services.cleanup_suggestions(conn)
    assert result.summary.groups == 1 and result.summary.unreviewed == 1
    assert {p.id: p.suggestion for p in result.groups[0].photos} == {keep: "keep", blurry: "remove"}
    assert result.summary.suggested == 1 and result.summary.suggested_bytes == 1_000

    cleanup.decide(conn, [blurry], "remove")
    result = services.cleanup_suggestions(conn)
    assert result.summary.approved == 1 and result.summary.suggested == 0
    assert "1.jpg" in services.cleanup_list(conn)
    assert conn.execute("SELECT count(*) FROM photos").fetchone()[0] == 3  # nothing deleted

    cleanup.decide(conn, [blurry], None)
    assert services.cleanup_suggestions(conn).summary.approved == 0
    assert "0 photos approved" in services.cleanup_list(conn)


def test_user_can_keep_a_suggested_photo(conn):
    _, blurry, _ = conn.ids
    cleanup.decide(conn, [blurry], "keep")
    result = services.cleanup_suggestions(conn)
    assert result.summary.suggested == 0 and result.summary.approved == 0
    assert {p.id: p.decision for p in result.groups[0].photos}[blurry] == "keep"
