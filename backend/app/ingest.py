"""Scan a folder and store each new photo's metadata. Originals are only read.

Usage: uv run python -m app.ingest ../photos
"""

import argparse
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from app import geocode
from app.config import PROJECT_ROOT
from app.db import connect
from app.exif import read_metadata

register_heif_opener()

EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".heif"}
THUMB_DIR = PROJECT_ROOT / "data" / "thumbs"
THUMB_SIZE = (1024, 1024)


@dataclass
class Report:
    added: int = 0
    skipped: int = 0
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


def ingest_photo(conn: psycopg.Connection, path: Path, thumb_dir: Path) -> None:
    with Image.open(path) as image:
        meta = read_metadata(image)
        country = place = None
        if meta.latitude is not None:
            country, place = geocode.lookup(meta.latitude, meta.longitude)
        photo_id = conn.execute(
            "INSERT INTO photos"
            " (file_path, taken_at, latitude, longitude, country_code, place_name, camera)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (str(path), meta.taken_at, meta.latitude, meta.longitude, country, place, meta.camera),
        ).fetchone()[0]
        save_thumbnail(image, thumb_dir / f"{photo_id}.jpg")


def ingest_folder(conn: psycopg.Connection, folder: Path, thumb_dir: Path = THUMB_DIR) -> Report:
    folder = folder.resolve()
    if not folder.is_dir():
        raise NotADirectoryError(folder)
    known = {row[0] for row in conn.execute("SELECT file_path FROM photos")}
    report = Report()
    for path in find_photos(folder):
        if str(path) in known:
            report.skipped += 1
            continue
        try:
            # One transaction per photo: a bad file leaves no row behind.
            with conn.transaction():
                ingest_photo(conn, path, thumb_dir)
            report.added += 1
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            report.failed.append((path, str(error)))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    with connect() as conn:
        conn.autocommit = True  # so each photo's transaction commits on its own
        report = ingest_folder(conn, args.folder)
    print(f"added {report.added}, skipped {report.skipped}, failed {len(report.failed)}")
    for path, error in report.failed:
        print(f"  {path}: {error}")


if __name__ == "__main__":
    main()
