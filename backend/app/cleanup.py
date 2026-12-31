"""Smart cleanup: find duplicate and similar photos and suggest which to keep.

1. Measure each photo locally: a perceptual hash, sharpness, size.
2. Group photos that look the same (duplicates) or were shot seconds apart
   and look alike (bursts).
3. Pick a photo to keep in each group from the measurements; Claude can then
   look at the group and pick, with a reason for every photo.
4. The user approves or rejects each suggestion. Nothing here deletes files:
   approved photos only go on a cleanup list.

Usage: uv run python -m app.cleanup [--review]
"""

import argparse
import base64
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import anthropic
import cv2
import numpy as np
import psycopg
import pydantic
from PIL import Image
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from app.config import settings
from app.db import connect
from app.ingest import THUMB_DIR

DUPLICATE_BITS = 8  # of 64 differ: the same picture (resized, re-saved, lightly edited)
SIMILAR_BITS = 20  # differ, and shot close together: a burst of the same scene
BURST_SECONDS = 120
MAX_REVIEW_PHOTOS = 6  # per Claude call; bigger groups are judged on their best six

# Measured on the sample library: the closest two unrelated photos differ in 18
# bits but were taken years apart; unrelated photos usually differ in 28-32.


def phash(image: np.ndarray) -> int:
    """64-bit DCT perceptual hash, as a signed integer for Postgres BIGINT."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    low = cv2.dct(small)[:8, :8].flatten()
    bits = low > np.median(low[1:])  # leave out the DC term: it is overall brightness
    value = int("".join("1" if b else "0" for b in bits), 2)
    return value - (1 << 64) if value >= 1 << 63 else value


def sharpness(image: np.ndarray) -> float:
    """Variance of the Laplacian on a fixed-size image: blur lowers it."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    scale = 1024 / max(gray.shape)
    gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def measure_pending(conn: psycopg.Connection, thumb_dir: Path = THUMB_DIR) -> int:
    rows = conn.execute("SELECT id, file_path FROM photos WHERE phash IS NULL AND trashed_at IS NULL AND media_type <> 'video' ORDER BY id").fetchall()
    measured = 0
    for photo_id, file_path in rows:
        thumb = cv2.imread(str(thumb_dir / f"{photo_id}.jpg"))
        path = Path(file_path)
        if thumb is None or not path.is_file():
            continue
        with Image.open(path) as original:
            width, height = original.size
        conn.execute(
            "UPDATE photos SET phash = %s, sharpness = %s, width = %s, height = %s, file_bytes = %s"
            " WHERE id = %s",
            (phash(thumb), sharpness(thumb), width, height, path.stat().st_size, photo_id),
        )
        measured += 1
    return measured


# --- grouping ----------------------------------------------------------------


@dataclass
class Group:
    kind: str  # duplicate | similar
    photos: list[dict]  # id, file_path, taken_at, sharpness, width, height, file_bytes
    keep_ids: list[int] = field(default_factory=list)
    reasons: dict[int, dict[str, str]] = field(default_factory=dict)  # id -> {"zh", "en"}
    reviewed: bool = False  # True when Claude made the suggestion

    @property
    def key(self) -> str:
        return ",".join(str(p["id"]) for p in sorted(self.photos, key=lambda p: p["id"]))


def _seconds(taken: datetime | None) -> float:
    return taken.timestamp() if taken else np.nan


def find_groups(photos: list[dict]) -> list[Group]:
    """Photos joined by "same picture" or "same moment and looks alike"."""
    if len(photos) < 2:
        return []
    hashes = np.array([p["phash"] for p in photos], dtype=np.int64).view(np.uint64)
    distance = np.bitwise_count(hashes[:, None] ^ hashes[None, :])
    times = np.array([_seconds(p["taken_at"]) for p in photos])
    with np.errstate(invalid="ignore"):
        close_in_time = np.abs(times[:, None] - times[None, :]) <= BURST_SECONDS
    duplicate = distance <= DUPLICATE_BITS
    linked = duplicate | (close_in_time & (distance <= SIMILAR_BITS))

    parent = list(range(len(photos)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    rows, cols = np.nonzero(np.triu(linked, k=1))
    for a, b in zip(rows, cols):
        parent[root(int(b))] = root(int(a))
    members: dict[int, list[int]] = {}
    for i in range(len(photos)):
        members.setdefault(root(i), []).append(i)

    groups = []
    for idx in members.values():
        if len(idx) < 2:
            continue
        sub = duplicate[np.ix_(idx, idx)]
        kind = "duplicate" if sub.all() else "similar"
        groups.append(Group(kind=kind, photos=[photos[i] for i in idx]))
    groups.sort(key=lambda g: (g.kind != "duplicate", -len(g.photos), g.key))
    return groups


def local_pick(group: Group) -> int:
    """The photo to keep without asking Claude.

    Duplicates show the same picture: keep the largest, least compressed copy.
    Bursts differ in the moment: keep the sharpest, then the largest.
    """
    def pixels(p):
        return (p["width"] or 0) * (p["height"] or 0)

    if group.kind == "duplicate":
        best = max(group.photos, key=lambda p: (pixels(p), p["file_bytes"] or 0, p["sharpness"] or 0))
    else:
        best = max(group.photos, key=lambda p: (p["sharpness"] or 0, pixels(p)))
    return best["id"]


def _local_reasons(group: Group, keep_id: int) -> dict[int, dict[str, str]]:
    keep = next(p for p in group.photos if p["id"] == keep_id)
    reasons = {}
    for p in group.photos:
        if p["id"] == keep_id:
            reasons[p["id"]] = {"zh": "畫質最好的一張", "en": "Best quality of the group"}
        elif group.kind == "duplicate":
            reasons[p["id"]] = {"zh": "同一張照片的較小或重複副本", "en": "Smaller or repeated copy of the same photo"}
        elif (p["sharpness"] or 0) < 0.6 * (keep["sharpness"] or 0):
            reasons[p["id"]] = {"zh": "比保留的那張模糊", "en": "Blurrier than the one kept"}
        else:
            reasons[p["id"]] = {"zh": "幾秒內連拍的相似照片", "en": "Near-identical shot taken seconds apart"}
    return reasons


# --- Claude review -----------------------------------------------------------

REVIEW_PROMPT = """\
這幾張照片來自同一個人的相簿，系統判斷它們是{kind}。
請幫忙挑出值得保留的照片，其餘的會列入「建議清理」，之後由使用者決定是否刪除。

挑選原則：清晰、沒有閉眼或表情不自然、構圖完整、曝光正確。
如果是重複的照片，優先保留解析度最高、檔案最大的原始檔；調亮或加濾鏡後的副本只有在明顯更好時才保留。
清晰度數字會受亮度和對比影響，同一張照片的副本之間不能只看這個數字。
通常只保留 1 張；只有在畫面內容明顯不同（例如不同的人或不同的動作）時才保留多張。
每張照片都要給一個理由，12 個字以內，各寫一個繁體中文版和一個英文版。
理由要能單獨看懂：不要提到「照片 1」這類編號，直接說這張的優缺點。

系統量測（數字越大越清晰）：
{metrics}"""

KIND_TEXT = {"duplicate": "重複的照片（同一張照片的副本）", "similar": "幾秒內連拍的相似照片"}


class PhotoVerdict(BaseModel):
    photo: int = Field(description="Photo number as labelled, starting at 1")
    keep: bool
    reason_zh: str
    reason_en: str


class Review(BaseModel):
    verdicts: list[PhotoVerdict]


def _no_numbers(reason: str, lang: str) -> str:
    """The user never sees our photo numbers, so "same as photo 1" means nothing."""
    other = "另一張" if lang == "zh" else "the other copy"
    pattern = r"照片\s*\d+\s*" if lang == "zh" else r"(?i)photo\s*#?\d+"
    return re.sub(pattern, other, reason.strip())


def review_group(client: anthropic.Anthropic, group: Group, thumb_dir: Path = THUMB_DIR) -> bool:
    """Ask Claude which photos to keep. Updates the group; False if no usable answer."""
    photos = sorted(group.photos, key=lambda p: -(p["sharpness"] or 0))[:MAX_REVIEW_PHOTOS]
    content: list[dict] = []
    metrics = []
    for n, p in enumerate(photos, 1):
        image = base64.standard_b64encode((thumb_dir / f"{p['id']}.jpg").read_bytes()).decode("ascii")
        content.append({"type": "text", "text": f"照片 {n}"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": image}})
        size = (p["file_bytes"] or 0) / 1_000_000
        metrics.append(f"- 照片 {n}：{p['width']}x{p['height']}，{size:.1f} MB，清晰度 {p['sharpness']:.0f}")
    content.append({"type": "text", "text": REVIEW_PROMPT.format(kind=KIND_TEXT[group.kind], metrics="\n".join(metrics))})
    try:
        response = client.messages.parse(
            model=settings.vision_model,
            max_tokens=4000,
            output_config={"effort": "low"},
            output_format=Review,
            messages=[{"role": "user", "content": content}],
        )
    except pydantic.ValidationError:
        return False
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        return False

    by_number = {v.photo: v for v in response.parsed_output.verdicts if 1 <= v.photo <= len(photos)}
    for v in by_number.values():
        v.reason_zh, v.reason_en = _no_numbers(v.reason_zh, "zh"), _no_numbers(v.reason_en, "en")
    keep_ids = [photos[n - 1]["id"] for n, v in by_number.items() if v.keep]
    if not keep_ids:  # never suggest removing every photo of a group
        keep_ids = [local_pick(group)]
    reasons = _local_reasons(group, keep_ids[0])
    for n, v in by_number.items():
        reasons[photos[n - 1]["id"]] = {"zh": v.reason_zh.strip(), "en": v.reason_en.strip()}
    group.keep_ids, group.reasons, group.reviewed = keep_ids, reasons, True
    return True


# --- suggestions and decisions -----------------------------------------------

PHOTO_FIELDS = "id, file_path, taken_at, phash, sharpness, width, height, file_bytes"


def suggestions(conn: psycopg.Connection) -> list[Group]:
    with conn.cursor(row_factory=dict_row) as cur:
        photos = cur.execute(f"SELECT {PHOTO_FIELDS} FROM photos WHERE phash IS NOT NULL AND trashed_at IS NULL ORDER BY id").fetchall()
        groups = find_groups(photos)
        cached = {
            row["group_key"]: row
            for row in cur.execute(
                "SELECT group_key, keep_ids, reasons FROM cleanup_reviews WHERE group_key = ANY(%s)",
                ([g.key for g in groups],),
            )
        }
    for group in groups:
        review = cached.get(group.key)
        if review:
            group.keep_ids = list(review["keep_ids"])
            group.reasons = {int(k): v for k, v in review["reasons"].items()}
            group.reviewed = True
        else:
            group.keep_ids = [local_pick(group)]
            group.reasons = _local_reasons(group, group.keep_ids[0])
    return groups


def review_pending(conn: psycopg.Connection, client: anthropic.Anthropic, limit: int = 10) -> int:
    """Ask Claude about groups it has not seen yet. Returns how many it reviewed."""
    reviewed = 0
    for group in [g for g in suggestions(conn) if not g.reviewed][:limit]:
        if review_group(client, group):
            conn.execute(
                "INSERT INTO cleanup_reviews (group_key, keep_ids, reasons, model) VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (group_key) DO UPDATE SET keep_ids = EXCLUDED.keep_ids,"
                " reasons = EXCLUDED.reasons, model = EXCLUDED.model, created_at = now()",
                (group.key, group.keep_ids, Jsonb({str(k): v for k, v in group.reasons.items()}), settings.vision_model),
            )
            reviewed += 1
    return reviewed


def decide(conn: psycopg.Connection, photo_ids: list[int], decision: str | None) -> None:
    """Record the user's choice: 'remove' (approve for the list), 'keep', or None (undo)."""
    if decision is None:
        conn.execute("DELETE FROM cleanup_decisions WHERE photo_id = ANY(%s)", (photo_ids,))
        return
    conn.execute(
        "INSERT INTO cleanup_decisions (photo_id, decision)"
        " SELECT id, %s FROM photos WHERE id = ANY(%s)"
        " ON CONFLICT (photo_id) DO UPDATE SET decision = EXCLUDED.decision, decided_at = now()",
        (decision, photo_ids),
    )


def decisions(conn: psycopg.Connection) -> dict[int, str]:
    return dict(conn.execute("SELECT photo_id, decision FROM cleanup_decisions").fetchall())


def approved_paths(conn: psycopg.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT p.file_path FROM cleanup_decisions d JOIN photos p ON p.id = d.photo_id"
        " WHERE d.decision = 'remove' AND p.trashed_at IS NULL ORDER BY p.file_path"
    )
    return [row[0] for row in rows]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", action="store_true", help="ask Claude about groups not reviewed yet")
    args = parser.parse_args()
    with connect() as conn:
        conn.autocommit = True
        measured = measure_pending(conn)
        reviewed = review_pending(conn, anthropic.Anthropic()) if args.review else 0
        groups = suggestions(conn)
    print(f"measured {measured} photos, {len(groups)} groups, Claude reviewed {reviewed}")
    for group in groups:
        print(f"  {group.kind:9} {'AI' if group.reviewed else 'local':5} keep {group.keep_ids} of {group.key}")


if __name__ == "__main__":
    main()
