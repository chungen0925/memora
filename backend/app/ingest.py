"""Scan a folder and store each new photo or video's metadata. Originals are only read.

A file is new when neither its path nor its content (sha256) is known, so
running again after an interruption only adds what is missing, the same
photo under another name is not stored twice, and a photo whose file was
moved keeps its labels, faces and text.

Usage: uv run python -m app.ingest ../photos
       uv run python -m app.ingest --backfill-hash   # after 006_ingest.sql
"""

import argparse
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from PIL import Image, ImageOps

from app import geocode, media
from app.config import settings
from app.db import connect
from app.exif import read_metadata

EXTENSIONS = media.MEDIA_EXT
THUMB_DIR = settings.thumb_dir
DB_MARKER = ".database"  # which database this thumbnail folder belongs to
THUMB_SIZE = (1024, 1024)


@dataclass
class Report:
    added: int = 0
    skipped: int = 0     # path already known
    duplicates: int = 0  # same content as a stored photo, or purged before
    moved: int = 0       # known content at a new path: the row now points there
    failed: list[tuple[Path, str]] = field(default_factory=list)


def find_photos(folder: Path) -> list[Path]:
    return sorted(
        path
        for path in folder.rglob("*")
        if path.suffix.lower() in EXTENSIONS
        # Hidden files and folders, including the .trash folder, are skipped.
        and not any(part.startswith(".") for part in path.relative_to(folder).parts)
        and path.is_file()
    )


def save_thumbnail(image: Image.Image, target: Path) -> None:
    """Write an upright JPEG without EXIF, so GPS is not in what we share later."""
    thumb = ImageOps.exif_transpose(image).convert("RGB")
    thumb.thumbnail(THUMB_SIZE)
    clean = Image.new("RGB", thumb.size)
    clean.paste(thumb)
    target.parent.mkdir(parents=True, exist_ok=True)
    clean.save(target, "JPEG", quality=85)


INSERT = (
    "INSERT INTO photos (file_path, taken_at, latitude, longitude, country_code, place_name, camera,"
    " content_hash, media_type, file_bytes, live_video_path, width, height, duration_seconds)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id"
)


def _place(lat: float | None, lon: float | None) -> tuple[str | None, str | None]:
    return geocode.lookup(lat, lon) if lat is not None else (None, None)


def ingest_photo(
    conn: psycopg.Connection, path: Path, thumb_dir: Path,
    digest: str | None = None, kind: str = media.PHOTO, live_video: Path | None = None,
) -> int:
    with Image.open(path) as image:
        meta = read_metadata(image)
        country, place = _place(meta.latitude, meta.longitude)
        # width/height stay NULL here: cleanup.measure_pending fills them.
        photo_id = conn.execute(
            INSERT,
            (str(path), meta.taken_at, meta.latitude, meta.longitude, country, place, meta.camera,
             digest, kind, path.stat().st_size, str(live_video) if live_video else None, None, None, None),
        ).fetchone()[0]
        save_thumbnail(image, thumb_dir / f"{photo_id}.jpg")
    return photo_id


def ingest_video(conn: psycopg.Connection, path: Path, thumb_dir: Path, digest: str | None = None) -> int:
    info = media.video_info(path)
    country, place = _place(info["latitude"], info["longitude"])
    poster = media.poster_frame(path, info["duration"])
    photo_id = conn.execute(
        INSERT,
        (str(path), info["taken_at"], info["latitude"], info["longitude"], country, place, info["camera"],
         digest, media.VIDEO, path.stat().st_size, None, info["width"], info["height"], info["duration"]),
    ).fetchone()[0]
    save_thumbnail(poster, thumb_dir / f"{photo_id}.jpg")
    return photo_id


def _by_hash(conn: psycopg.Connection, digest: str) -> tuple[int, str, bool] | None:
    return conn.execute(
        "SELECT id, file_path, trashed_at IS NOT NULL FROM photos WHERE content_hash = %s", (digest,)
    ).fetchone()


class WrongThumbDir(RuntimeError):
    pass


def claim_thumb_dir(conn: psycopg.Connection, thumb_dir: Path) -> None:
    """Refuse to write thumbnails into a folder that belongs to another
    database: ids overlap, so they would overwrite each other's."""
    database = conn.info.dbname
    marker = thumb_dir / DB_MARKER
    if marker.is_file():
        owner = marker.read_text().strip()
        if owner != database:
            raise WrongThumbDir(
                f"{thumb_dir} holds thumbnails of database {owner!r}, not {database!r}: set THUMB_DIR"
            )
        return
    thumb_dir.mkdir(parents=True, exist_ok=True)
    marker.write_text(database + "\n")


def ingest_folder(conn: psycopg.Connection, folder: Path, thumb_dir: Path = THUMB_DIR) -> Report:
    folder = folder.resolve()
    if not folder.is_dir():
        raise NotADirectoryError(folder)
    claim_thumb_dir(conn, thumb_dir)
    known = {row[0] for row in conn.execute("SELECT file_path FROM photos")}
    purged = {row[0] for row in conn.execute("SELECT content_hash FROM purged_hashes")}
    files = find_photos(folder)
    live = media.live_pairs(files)
    companions = set(live.values())  # stored on their still's row, not on their own
    report = Report()
    for path in files:
        if path in companions:
            continue
        if str(path) in known:
            report.skipped += 1
            continue
        try:
            digest = media.sha256(path)
            if digest in purged:
                report.duplicates += 1
                continue
            existing = _by_hash(conn, digest)
            if existing:
                photo_id, old_path, trashed = existing
                if trashed or Path(old_path).exists():
                    report.duplicates += 1
                else:
                    with conn.transaction():
                        conn.execute(
                            "UPDATE photos SET file_path = %s, live_video_path = %s WHERE id = %s",
                            (str(path), str(live[path]) if path in live else None, photo_id),
                        )
                    report.moved += 1
                continue
            kind = media.media_type(path, live)
            # One transaction per file: a bad file leaves no row behind.
            with conn.transaction():
                if kind == media.VIDEO:
                    ingest_video(conn, path, thumb_dir, digest)
                else:
                    ingest_photo(conn, path, thumb_dir, digest, kind, live.get(path))
            report.added += 1
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            report.failed.append((path, str(error)))
    return report


def backfill_hashes(conn: psycopg.Connection) -> tuple[int, list[tuple[str, str]]]:
    """Fill content_hash for rows imported before it existed."""
    rows = conn.execute("SELECT id, file_path, trash_path FROM photos WHERE content_hash IS NULL ORDER BY id").fetchall()
    filled, problems = 0, []
    for photo_id, file_path, trash_path in rows:
        path = Path(trash_path or file_path)
        if not path.is_file():
            problems.append((file_path, "file not found"))
            continue
        digest = media.sha256(path)
        clash = conn.execute("SELECT id FROM photos WHERE content_hash = %s", (digest,)).fetchone()
        if clash:
            problems.append((file_path, f"same content as photo #{clash[0]}"))
            continue
        conn.execute("UPDATE photos SET content_hash = %s WHERE id = %s", (digest, photo_id))
        filled += 1
    return filled, problems


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path, nargs="?")
    parser.add_argument("--backfill-hash", action="store_true", help="fill content_hash for older rows")
    args = parser.parse_args()
    if not args.folder and not args.backfill_hash:
        parser.error("give a folder, or --backfill-hash")
    with connect() as conn:
        conn.autocommit = True  # so each photo's transaction commits on its own
        if args.backfill_hash:
            filled, problems = backfill_hashes(conn)
            print(f"hashed {filled}, skipped {len(problems)}")
            for path, why in problems:
                print(f"  {path}: {why}")
        if args.folder:
            report = ingest_folder(conn, args.folder)
            print(
                f"added {report.added}, skipped {report.skipped}, duplicates {report.duplicates},"
                f" moved {report.moved}, failed {len(report.failed)}"
            )
            for path, error in report.failed:
                print(f"  {path}: {error}")


if __name__ == "__main__":
    main()
