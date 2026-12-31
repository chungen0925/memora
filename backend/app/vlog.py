"""Make a vlog from a trip: pick the best photos and clips, then cut them with ffmpeg.

Picking is what makes this more than a slideshow script. It reuses what
Memora already measured about every photo:
1. Leave out screenshots and photos the user approved for cleanup.
2. Duplicates and bursts (app.cleanup's groups) keep one photo each: the one
   Claude chose if the group was reviewed, else the sharpest / largest.
3. Leave out blurry photos: sharpness under BLURRY_RATIO of the trip's median.
4. Score the rest: sharpness against the trip's median, plus a bonus for
   faces (app.faces).
5. Cut the trip's timeline into max_clips equal parts and take the best of
   each, so every day of the trip is in the video, not only the first.
   Videos are at most a third of the clips.

Then: a title card (drawn with Pillow, so Chinese works without ffmpeg's
drawtext), photos for a few seconds each, a few seconds of each video,
optional music that fades out at the end.

Usage:
    uv run python -m app.vlog --trip 3 --dry-run        # show what would be used
    uv run python -m app.vlog --trip 3 --title "濟州島跨年" --music ~/Music/song.mp3
    uv run python -m app.vlog --trip 3 --horizontal
"""

import argparse
import json
import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from PIL import Image, ImageDraw, ImageFont, ImageOps
from pillow_heif import register_heif_opener
from psycopg.rows import dict_row

from app import cleanup
from app.config import settings
from app.db import connect

register_heif_opener()

SIZES = {"vertical": (1080, 1920), "horizontal": (1920, 1080)}
BLURRY_RATIO = 0.35
SHARPNESS_CAP = 1.5  # sharpness counts up to 1.5x the trip's median
FACE_BONUS = 0.3
LIVE_BONUS = 0.05
VIDEO_SCORE = 0.6  # a clip counts like a good photo
MAX_VIDEO_SHARE = 1 / 3
TITLE_SECONDS = 2.5
FADE_OUT_SECONDS = 1.5
FONT_CANDIDATES = [
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
]


class VlogError(RuntimeError):
    pass


# --- picking -----------------------------------------------------------------


@dataclass
class Selection:
    chosen: list[dict]
    left_out: dict[int, str] = field(default_factory=dict)  # photo id -> why

    def summary(self) -> str:
        reasons: dict[str, int] = {}
        for why in self.left_out.values():
            reasons[why] = reasons.get(why, 0) + 1
        parts = ", ".join(f"{why} {n}" for why, n in sorted(reasons.items()))
        return f"{len(self.chosen)} clips" + (f"; left out: {parts}" if parts else "")


CANDIDATE_SQL = """
SELECT p.id, p.file_path, p.taken_at, p.media_type, p.phash, p.sharpness, p.width, p.height,
       p.file_bytes, p.duration_seconds,
       EXISTS (SELECT 1 FROM faces f WHERE f.photo_id = p.id) AS has_faces,
       d.decision
  FROM photos p LEFT JOIN cleanup_decisions d ON d.photo_id = p.id
 WHERE p.trip_id = %s AND p.trashed_at IS NULL
 ORDER BY p.taken_at NULLS LAST, p.id
"""


def candidates(conn: psycopg.Connection, trip_id: int) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(CANDIDATE_SQL, (trip_id,)).fetchall()


def _reviewed_keeps(conn: psycopg.Connection | None, groups: list[cleanup.Group]) -> dict[str, list[int]]:
    if conn is None or not groups:
        return {}
    rows = conn.execute(
        "SELECT group_key, keep_ids FROM cleanup_reviews WHERE group_key = ANY(%s)", ([g.key for g in groups],)
    )
    return {key: keep for key, keep in rows}


def select(rows: list[dict], max_clips: int, conn: psycopg.Connection | None = None) -> Selection:
    left_out: dict[int, str] = {}
    pool = []
    for r in rows:
        if r["media_type"] == "screenshot":
            left_out[r["id"]] = "screenshot"
        elif r["decision"] == "remove":
            left_out[r["id"]] = "approved for cleanup"
        else:
            pool.append(r)

    # One photo per duplicate group or burst.
    stills = [r for r in pool if r["media_type"] != "video"]
    groups = cleanup.find_groups([r for r in stills if r["phash"] is not None])
    reviewed = _reviewed_keeps(conn, groups)
    for group in groups:
        keep = set(reviewed.get(group.key) or [cleanup.local_pick(group)])
        for p in group.photos:
            if p["id"] not in keep:
                left_out[p["id"]] = "duplicate or burst"

    # Not blurry, compared with the rest of this trip.
    sharp = sorted(r["sharpness"] for r in stills if r["sharpness"] is not None)
    median = sharp[len(sharp) // 2] if sharp else None
    for r in stills:
        if median and r["sharpness"] is not None and r["sharpness"] < BLURRY_RATIO * median and r["id"] not in left_out:
            left_out[r["id"]] = "blurry"
    pool = [r for r in pool if r["id"] not in left_out]

    # Score: sharpness against the trip's median (capped, so a very sharp photo
    # of a wall does not beat everything), faces, Live Photos.
    for r in pool:
        if r["media_type"] == "video":
            r["score"] = VIDEO_SCORE
            continue
        quality = min(r["sharpness"] / median, SHARPNESS_CAP) / SHARPNESS_CAP if median and r["sharpness"] else 0.5
        r["score"] = quality + (FACE_BONUS if r["has_faces"] else 0) + (LIVE_BONUS if r["media_type"] == "live_photo" else 0)

    if len(pool) <= max_clips:
        chosen = pool
    else:
        # The best of each equal stretch of the timeline.
        chunks = [pool[i * len(pool) // max_clips:(i + 1) * len(pool) // max_clips] for i in range(max_clips)]
        chosen = [max(c, key=lambda r: r["score"]) for c in chunks]
        video_cap = max(1, int(max_clips * MAX_VIDEO_SHARE))
        videos = sorted((i for i, r in enumerate(chosen) if r["media_type"] == "video"), key=lambda i: chosen[i]["score"])
        for i in videos[: max(0, len(videos) - video_cap)]:
            stills_here = [r for r in chunks[i] if r["media_type"] != "video"]
            if stills_here:
                chosen[i] = max(stills_here, key=lambda r: r["score"])
        for r in pool:
            if r not in chosen:
                left_out[r["id"]] = "not needed"
    chosen.sort(key=lambda r: (r["taken_at"] is None, r["taken_at"], r["id"]))
    return Selection(chosen, left_out)


# --- rendering ---------------------------------------------------------------


def _ffmpeg(cmd: list[str]) -> None:
    if shutil.which("ffmpeg") is None:
        raise VlogError("ffmpeg not found: brew install ffmpeg")
    result = subprocess.run(["ffmpeg", "-v", "error", "-y", *cmd], capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        raise VlogError(f"ffmpeg failed: {result.stderr.strip()[-400:]}")


def _has_audio(path: Path) -> bool:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "json", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    return bool(json.loads(out.stdout or "{}").get("streams"))


def _font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)  # no Chinese glyphs, but never fails


def title_card(title: str, subtitle: str | None, size: tuple[int, int], target: Path) -> None:
    width, height = size
    card = Image.new("RGB", size, (26, 42, 58))
    draw = ImageDraw.Draw(card)
    big, small = _font(width // 12), _font(width // 28)
    lines = [(title, big, (255, 255, 255))] + ([(subtitle, small, (190, 205, 220))] if subtitle else [])
    boxes = [draw.textbbox((0, 0), text, font=font) for text, font, _ in lines]
    gap = width // 30
    total = sum(b[3] - b[1] for b in boxes) + gap * (len(lines) - 1)
    y = (height - total) // 2
    for (text, font, color), box in zip(lines, boxes):
        draw.text(((width - (box[2] - box[0])) // 2 - box[0], y - box[1]), text, font=font, fill=color)
        y += box[3] - box[1] + gap
    card.save(target, "PNG")


def _upright_jpeg(path: Path, target: Path, size: tuple[int, int]) -> Path:
    """HEIC and rotated photos as an upright JPEG ffmpeg can read."""
    with Image.open(path) as image:
        upright = ImageOps.exif_transpose(image).convert("RGB")
        upright.thumbnail((size[0] * 2, size[1] * 2))
        upright.save(target, "JPEG", quality=92)
    return target


def render(
    clips: list[dict],
    output: Path,
    orientation: str = "vertical",
    title: str | None = None,
    subtitle: str | None = None,
    music: Path | None = None,
    seconds_per_photo: float = 2.0,
    max_clip_seconds: float = 4.0,
    size: tuple[int, int] | None = None,
) -> float:
    """Write the video; returns its length in seconds."""
    if not clips:
        raise VlogError("no photos to use")
    width, height = size or SIZES[orientation]
    fit = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps=30,format=yuv420p,setsar=1"
    encode = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-c:a", "aac", "-ar", "44100", "-ac", "2",
              "-video_track_timescale", "30000"]
    silence = ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        segments, duration = [], 0.0
        if title:
            card = tmp / "title.png"
            title_card(title, subtitle, (width, height), card)
            seg = tmp / "seg_title.mp4"
            _ffmpeg(["-loop", "1", "-i", str(card), *silence, "-t", str(TITLE_SECONDS), "-vf", fit,
                     "-map", "0:v", "-map", "1:a", *encode, str(seg)])
            segments.append(seg)
            duration += TITLE_SECONDS
        for i, clip in enumerate(clips):
            source = Path(clip["file_path"])
            seg = tmp / f"seg_{i:04d}.mp4"
            if clip["media_type"] == "video":
                length = clip.get("duration_seconds") or max_clip_seconds
                start = min(0.5, length / 4)
                take = min(max_clip_seconds, max(0.5, length - start))
                audio = ["-map", "0:a:0"] if _has_audio(source) else ["-map", "1:a"]
                _ffmpeg(["-ss", f"{start:.2f}", "-t", f"{take:.2f}", "-i", str(source), *silence, "-t", f"{take:.2f}",
                         "-vf", fit, "-map", "0:v:0", *audio, *encode, str(seg)])
                duration += take
            else:
                still = _upright_jpeg(source, tmp / f"still_{i:04d}.jpg", (width, height))
                _ffmpeg(["-loop", "1", "-i", str(still), *silence, "-t", str(seconds_per_photo), "-vf", fit,
                         "-map", "0:v", "-map", "1:a", *encode, str(seg)])
                duration += seconds_per_photo
            segments.append(seg)

        concat = tmp / "list.txt"
        concat.write_text("".join(f"file '{s}'\n" for s in segments))
        output.parent.mkdir(parents=True, exist_ok=True)
        if music:
            joined = tmp / "joined.mp4"
            _ffmpeg(["-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", str(joined)])
            fade_at = max(0.0, duration - FADE_OUT_SECONDS)
            _ffmpeg(["-i", str(joined), "-stream_loop", "-1", "-i", str(music), "-map", "0:v", "-map", "1:a",
                     "-af", f"afade=t=out:st={fade_at:.2f}:d={FADE_OUT_SECONDS}", "-c:v", "copy", "-c:a", "aac",
                     "-t", f"{duration:.2f}", "-movflags", "+faststart", str(output)])
        else:
            _ffmpeg(["-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", "-movflags", "+faststart",
                     str(output)])
    return duration


# --- jobs --------------------------------------------------------------------

VLOG_COLUMNS = (
    "id, trip_id, status, orientation, title, music, max_clips, photo_ids, duration_seconds,"
    " output_path, error, created_at, finished_at"
)


def music_path(name: str | None) -> Path | None:
    """A music file name from the API, only from inside the music folder."""
    if not name:
        return None
    folder = settings.music_dir.resolve()
    path = (folder / name).resolve()
    if not path.is_relative_to(folder) or not path.is_file() or path.suffix.lower() not in MUSIC_EXT:
        raise VlogError(f"music must be a file in {settings.music_dir.name}/")
    return path


MUSIC_EXT = {".mp3", ".m4a", ".aac", ".wav", ".flac"}


def list_music() -> list[str]:
    folder = settings.music_dir
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir() if p.suffix.lower() in MUSIC_EXT and not p.name.startswith("."))


def get_vlog(conn: psycopg.Connection, vlog_id: int) -> dict | None:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(f"SELECT {VLOG_COLUMNS} FROM vlogs WHERE id = %s", (vlog_id,)).fetchone()


def trip_vlogs(conn: psycopg.Connection, trip_id: int) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(f"SELECT {VLOG_COLUMNS} FROM vlogs WHERE trip_id = %s ORDER BY id DESC", (trip_id,)).fetchall()


def create(
    conn: psycopg.Connection, trip_id: int, orientation: str = "vertical", title: str | None = None,
    music: str | None = None, max_clips: int = 40,
) -> int:
    if conn.execute("SELECT 1 FROM trips WHERE id = %s", (trip_id,)).fetchone() is None:
        raise VlogError("no such trip")
    if orientation not in SIZES:
        raise VlogError("orientation must be vertical or horizontal")
    vlog_id = conn.execute(
        "INSERT INTO vlogs (trip_id, orientation, title, music, max_clips) VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (trip_id, orientation, title, music, max_clips),
    ).fetchone()[0]
    conn.commit()
    return vlog_id


def run(conn: psycopg.Connection, vlog_id: int, music_override: Path | None = None) -> dict:
    """Pick and render one queued vlog. Never raises: failure is recorded."""
    job = get_vlog(conn, vlog_id)
    conn.execute("UPDATE vlogs SET status = 'running', error = NULL WHERE id = %s", (vlog_id,))
    conn.commit()
    try:
        trip = conn.execute(
            "SELECT name, started_at, ended_at FROM trips WHERE id = %s", (job["trip_id"],)
        ).fetchone()
        if trip is None:
            raise VlogError("the trip no longer exists")
        selection = select(candidates(conn, job["trip_id"]), job["max_clips"], conn)
        if not selection.chosen:
            raise VlogError("this trip has no usable photos")
        name, started, ended = trip
        subtitle = f"{started:%Y.%m.%d}" + ("" if started.date() == ended.date() else f" – {ended:%m.%d}")
        output = settings.vlog_dir / f"{conn.info.dbname}-{vlog_id}.mp4"
        duration = render(
            selection.chosen, output, job["orientation"], title=job["title"] or name, subtitle=subtitle,
            music=music_override or music_path(job["music"]),
        )
        conn.execute(
            "UPDATE vlogs SET status = 'done', photo_ids = %s, duration_seconds = %s, output_path = %s,"
            " finished_at = clock_timestamp() WHERE id = %s",
            ([c["id"] for c in selection.chosen], duration, str(output), vlog_id),
        )
    except (VlogError, OSError, ValueError, subprocess.SubprocessError) as error:
        conn.rollback()
        conn.execute(
            "UPDATE vlogs SET status = 'failed', error = %s, finished_at = clock_timestamp() WHERE id = %s",
            (str(error)[:500], vlog_id),
        )
    conn.commit()
    return get_vlog(conn, vlog_id)


def make(conn: psycopg.Connection, trip_id: int, **options) -> dict:
    """Create and render right away (command line, agent tool)."""
    music_file = options.pop("music_file", None)
    return run(conn, create(conn, trip_id, **options), music_override=music_file)


# One video at a time in the background: ffmpeg already uses every core.
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vlog")
_cleared_stale = threading.Event()


def _clear_stale(conn: psycopg.Connection) -> None:
    """Jobs left queued or running by an earlier server process will never finish."""
    if not _cleared_stale.is_set():
        conn.execute(
            "UPDATE vlogs SET status = 'failed', error = 'interrupted: the server restarted', finished_at = clock_timestamp()"
            " WHERE status IN ('queued', 'running')"
        )
        conn.commit()
        _cleared_stale.set()


def _run_in_background(vlog_id: int) -> None:
    with connect() as conn:
        run(conn, vlog_id)


def start(conn: psycopg.Connection, trip_id: int, **options) -> int:
    """Queue a vlog to render in the background; returns its id."""
    _clear_stale(conn)
    if options.get("music"):
        music_path(options["music"])  # reject a bad name now, not later in the job
    vlog_id = create(conn, trip_id, **options)
    _executor.submit(_run_in_background, vlog_id)
    return vlog_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--trip", type=int, required=True, help="trip id (python -m app.trips lists them)")
    parser.add_argument("--horizontal", action="store_true", help="1920x1080 instead of 1080x1920")
    parser.add_argument("--title", help="title card text (default: the trip's name)")
    parser.add_argument("--music", type=Path, help="background music file")
    parser.add_argument("--max-clips", type=int, default=40)
    parser.add_argument("--dry-run", action="store_true", help="only show which photos would be used")
    args = parser.parse_args()
    with connect() as conn:
        if args.dry_run:
            selection = select(candidates(conn, args.trip), args.max_clips, conn)
            print(selection.summary())
            for c in selection.chosen:
                print(f"  #{c['id']}  {c['taken_at']}  {c['media_type']:<10} score {c['score']:.2f}  {Path(c['file_path']).name}")
            return
        job = make(conn, args.trip, orientation="horizontal" if args.horizontal else "vertical",
                   title=args.title, max_clips=args.max_clips,
                   music_file=args.music.expanduser() if args.music else None)
        if job["status"] == "done":
            print(f"done: {job['output_path']} ({len(job['photo_ids'])} clips, {job['duration_seconds']:.0f} s)")
        else:
            raise SystemExit(f"failed: {job['error']}")


if __name__ == "__main__":
    main()
