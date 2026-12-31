"""What kind of file something is, and what we can read from it without the
database: shared by ingestion and by organizing an iPhone export.

- media type: photo / screenshot / video / live_photo
- Live Photo pairing: IMG_1234.HEIC + IMG_1234.MOV in the same folder
- sha256 of the original, for duplicate detection
- video metadata and a poster frame, through ffprobe / ffmpeg
"""

import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from PIL import Image
from pillow_heif import register_heif_opener

from app.exif import PhotoMetadata, read_metadata

register_heif_opener()

PHOTO_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif"}
VIDEO_EXT = {".mov", ".mp4", ".m4v"}
LIVE_STILL_EXT = {".heic", ".heif", ".jpg", ".jpeg"}
LIVE_VIDEO_EXT = {".mov"}
MEDIA_EXT = PHOTO_EXT | VIDEO_EXT

PHOTO, SCREENSHOT, VIDEO, LIVE_PHOTO = "photo", "screenshot", "video", "live_photo"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def live_pairs(paths: list[Path]) -> dict[Path, Path]:
    """Still -> its MOV, for every Live Photo among these files."""
    stills, videos = {}, {}
    for path in paths:
        key = (path.parent, path.stem.lower())
        ext = path.suffix.lower()
        if ext in LIVE_STILL_EXT:
            stills.setdefault(key, path)
        elif ext in LIVE_VIDEO_EXT:
            videos.setdefault(key, path)
    return {still: videos[key] for key, still in stills.items() if key in videos}


def still_type(path: Path) -> str:
    """photo or screenshot, for a still image that is not half of a Live Photo."""
    name = path.name.lower()
    if path.suffix.lower() == ".png" or "screenshot" in name or "截圖" in name:
        return SCREENSHOT
    return PHOTO


def media_type(path: Path, live: dict[Path, Path]) -> str:
    if path in live:
        return LIVE_PHOTO
    if path.suffix.lower() in VIDEO_EXT:
        return VIDEO
    return still_type(path)


# --- video -------------------------------------------------------------------


class VideoError(ValueError):
    """ffprobe / ffmpeg is missing or could not read the file."""


def _run(cmd: list[str], *, text: bool = True) -> subprocess.CompletedProcess:
    if shutil.which(cmd[0]) is None:
        raise VideoError(f"{cmd[0]} not found: brew install ffmpeg")
    result = subprocess.run(cmd, capture_output=True, text=text, timeout=120)
    if result.returncode != 0:
        err = result.stderr if text else result.stderr.decode(errors="ignore")
        raise VideoError(f"{cmd[0]} failed: {err.strip()[-300:]}")
    return result


ISO6709 = re.compile(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)")


def _location(value: str | None) -> tuple[float | None, float | None]:
    """'+33.4996+126.5312+012.345/' -> (33.4996, 126.5312)."""
    match = ISO6709.match(value or "")
    if not match:
        return None, None
    lat, lon = float(match.group(1)), float(match.group(2))
    if abs(lat) > 90 or abs(lon) > 180 or (lat == 0 and lon == 0):
        return None, None
    return lat, lon


def _video_time(tags: dict) -> datetime | None:
    # Apple writes local time with its offset: keep the local time, like EXIF.
    local = tags.get("com.apple.quicktime.creationdate")
    if local:
        try:
            return datetime.fromisoformat(local.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            pass
    utc = tags.get("creation_time")
    if utc:
        try:
            moment = datetime.fromisoformat(utc.replace("Z", "+00:00"))
            # Seconds since epoch 0 mean "not set"
            if moment.year > 1970:
                return moment.astimezone().replace(tzinfo=None)  # this computer's time zone
        except ValueError:
            pass
    return None


def video_info(path: Path) -> dict:
    """taken_at, latitude, longitude, camera, width, height, duration."""
    out = _run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    data = json.loads(out.stdout)
    tags = {k.lower(): v for k, v in data.get("format", {}).get("tags", {}).items()}
    stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if stream is None:
        raise VideoError("no video stream")
    width, height = stream.get("width"), stream.get("height")
    rotation = int(float(stream.get("tags", {}).get("rotate", 0) or 0))
    for side in stream.get("side_data_list", []):
        rotation = int(float(side.get("rotation", rotation) or 0))
    if rotation % 180:
        width, height = height, width
    lat, lon = _location(tags.get("com.apple.quicktime.location.iso6709") or tags.get("location"))
    make = tags.get("com.apple.quicktime.make", "")
    model = tags.get("com.apple.quicktime.model", "")
    camera = (model if model.lower().startswith(make.lower()) else f"{make} {model}").strip() or None
    duration = data.get("format", {}).get("duration")
    return {
        "taken_at": _video_time(tags),
        "latitude": lat,
        "longitude": lon,
        "camera": camera,
        "width": width,
        "height": height,
        "duration": float(duration) if duration else None,
    }


def poster_frame(path: Path, duration: float | None) -> Image.Image:
    """One upright frame near the start (ffmpeg applies the rotation itself)."""
    at = min(1.0, (duration or 0) / 2)
    out = _run(
        ["ffmpeg", "-v", "error", "-ss", f"{at:.2f}", "-i", str(path), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
        text=False,
    )
    if not out.stdout:
        raise VideoError("no frame")
    image = Image.open(io.BytesIO(out.stdout))
    image.load()
    return image


# --- capture date, for sorting into folders ----------------------------------

FILENAME_DATE = re.compile(r"(20\d{2})[-_]?(\d{2})[-_]?(\d{2})")


def _filename_date(path: Path) -> datetime | None:
    match = FILENAME_DATE.search(path.name)
    if match:
        try:
            return datetime(*(int(g) for g in match.groups()))
        except ValueError:
            pass
    return None


def _spotlight_date(path: Path) -> datetime | None:
    if sys.platform != "darwin":
        return None
    try:
        out = subprocess.run(
            ["mdls", "-name", "kMDItemContentCreationDate", "-raw", str(path)],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        if out and out != "(null)":
            # mdls prints UTC: "2026-12-30 05:03:22 +0000"
            return datetime.strptime(out[:25], "%Y-%m-%d %H:%M:%S %z").astimezone().replace(tzinfo=None)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def photo_metadata(path: Path) -> PhotoMetadata:
    with Image.open(path) as image:
        return read_metadata(image)


def capture_date(path: Path) -> datetime:
    """Best guess at when this was taken: EXIF or video tags, then the file
    name, then Spotlight, then the modification time. Never fails."""
    ext = path.suffix.lower()
    found = None
    try:
        if ext in PHOTO_EXT:
            found = photo_metadata(path).taken_at
        elif ext in VIDEO_EXT:
            found = video_info(path)["taken_at"]
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        pass
    return found or _filename_date(path) or _spotlight_date(path) or datetime.fromtimestamp(path.stat().st_mtime)
