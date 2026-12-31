"""Move approved cleanup photos to a trash folder, restore them, purge old ones.

Rules that keep this safe:
- Only photos the user approved for cleanup can be trashed, and the API asks
  for an explicit confirmation as well.
- Only files inside the photo folder are moved, never anything outside it.
- Trashing moves the file to photos/.trash/; it can be restored for
  RETENTION_DAYS. Deleting for good happens only from the command line:

      uv run python -m app.trash --purge          # list what would go
      uv run python -m app.trash --purge --yes    # delete files older than 30 days
"""

import argparse
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from app.config import settings
from app.db import connect
from app.ingest import THUMB_DIR

RETENTION_DAYS = 30


def trash_dir() -> Path:
    return settings.photo_root / ".trash"


@dataclass
class MoveReport:
    moved: list[int] = field(default_factory=list)
    skipped: list[tuple[int, str]] = field(default_factory=list)


def _inside_photo_root(path: Path) -> bool:
    return path.resolve().is_relative_to(settings.photo_root.resolve())


def _companion_in_trash(photo_id: int, live_video_path: str) -> Path:
    """Where the MOV half of a trashed Live Photo goes; it travels with its still."""
    return trash_dir() / f"{photo_id}-{Path(live_video_path).name}"


def move_to_trash(conn: psycopg.Connection, photo_ids: list[int]) -> MoveReport:
    """Trash the given photos that the user approved for cleanup."""
    rows = conn.execute(
        "SELECT p.id, p.file_path, p.live_video_path FROM photos p JOIN cleanup_decisions d ON d.photo_id = p.id"
        " WHERE p.id = ANY(%s) AND d.decision = 'remove' AND p.trashed_at IS NULL",
        (photo_ids,),
    ).fetchall()
    report = MoveReport()
    approved = {r[0] for r in rows}
    report.skipped += [(i, "not approved for cleanup") for i in photo_ids if i not in approved]
    for photo_id, file_path, live_video_path in rows:
        source = Path(file_path)
        if not _inside_photo_root(source):
            report.skipped.append((photo_id, "outside the photo folder"))
            continue
        if not source.is_file():
            report.skipped.append((photo_id, "file not found"))
            continue
        target = trash_dir() / f"{photo_id}-{source.name}"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            report.skipped.append((photo_id, "already in trash folder"))
            continue
        shutil.move(source, target)
        companion = Path(live_video_path) if live_video_path else None
        if companion and not (companion.is_file() and _inside_photo_root(companion)):
            companion = None
        if companion:
            shutil.move(companion, _companion_in_trash(photo_id, live_video_path))
        try:
            conn.execute(
                "UPDATE photos SET trashed_at = now(), trash_path = %s WHERE id = %s",
                (str(target), photo_id),
            )
            conn.commit()
        except Exception:
            shutil.move(target, source)  # keep the file where the database says it is
            if companion:
                shutil.move(_companion_in_trash(photo_id, live_video_path), companion)
            raise
        report.moved.append(photo_id)
    return report


def restore(conn: psycopg.Connection, photo_ids: list[int]) -> MoveReport:
    """Put trashed photos back where they were. They are then marked 'keep'."""
    rows = conn.execute(
        "SELECT id, file_path, trash_path, live_video_path FROM photos WHERE id = ANY(%s) AND trashed_at IS NOT NULL",
        (photo_ids,),
    ).fetchall()
    report = MoveReport()
    for photo_id, file_path, trash_path, live_video_path in rows:
        source, target = Path(trash_path), Path(file_path)
        if not source.is_file():
            report.skipped.append((photo_id, "file missing from trash"))
            continue
        if target.exists():
            report.skipped.append((photo_id, "a file is already at the original place"))
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(source, target)
        if live_video_path:
            companion = _companion_in_trash(photo_id, live_video_path)
            if companion.is_file() and not Path(live_video_path).exists():
                shutil.move(companion, live_video_path)
        conn.execute("UPDATE photos SET trashed_at = NULL, trash_path = NULL WHERE id = %s", (photo_id,))
        conn.execute(
            "INSERT INTO cleanup_decisions (photo_id, decision) VALUES (%s, 'keep')"
            " ON CONFLICT (photo_id) DO UPDATE SET decision = 'keep', decided_at = now()",
            (photo_id,),
        )
        conn.commit()
        report.moved.append(photo_id)
    return report


def list_trash(conn: psycopg.Connection) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            "SELECT id, file_path, trashed_at, file_bytes FROM photos"
            " WHERE trashed_at IS NOT NULL ORDER BY trashed_at DESC, id"
        ).fetchall()
    now = datetime.now(timezone.utc)
    for row in rows:
        left = row["trashed_at"] + timedelta(days=RETENTION_DAYS) - now
        row["days_left"] = max(0, left.days + (1 if left.seconds else 0))
    return rows


def expired(conn: psycopg.Connection, now: datetime | None = None) -> list[dict]:
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=RETENTION_DAYS)
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT id, file_path, trash_path, live_video_path FROM photos WHERE trashed_at < %s ORDER BY id", (cutoff,)
        ).fetchall()


def purge(conn: psycopg.Connection, rows: list[dict], thumb_dir: Path = THUMB_DIR) -> int:
    """Delete these trashed photos for good: file, thumbnail and database row."""
    for row in rows:
        trashed = Path(row["trash_path"])
        if trashed.is_file() and trashed.resolve().is_relative_to(trash_dir().resolve()):
            trashed.unlink()
        if row.get("live_video_path"):
            _companion_in_trash(row["id"], row["live_video_path"]).unlink(missing_ok=True)
        (thumb_dir / f"{row['id']}.jpg").unlink(missing_ok=True)
        # Remember the content, so the next export of the phone does not bring it back.
        conn.execute(
            "INSERT INTO purged_hashes (content_hash) SELECT content_hash FROM photos"
            " WHERE id = %s AND trashed_at IS NOT NULL AND content_hash IS NOT NULL ON CONFLICT DO NOTHING",
            (row["id"],),
        )
        conn.execute("DELETE FROM photos WHERE id = %s AND trashed_at IS NOT NULL", (row["id"],))
    conn.commit()
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--purge", action="store_true", help=f"photos trashed over {RETENTION_DAYS} days ago")
    parser.add_argument("--yes", action="store_true", help="really delete them")
    args = parser.parse_args()
    with connect() as conn:
        if not args.purge:
            for row in list_trash(conn):
                print(f"#{row['id']}  {row['days_left']:>2} days left  {row['file_path']}")
            return
        rows = expired(conn)
        for row in rows:
            print(f"#{row['id']}  {row['file_path']}")
        if not rows:
            print(f"Nothing has been in the trash for over {RETENTION_DAYS} days.")
        elif args.yes:
            print(f"Deleted {purge(conn, rows)} photos for good.")
        else:
            print(f"{len(rows)} photos would be deleted for good. Run again with --yes to delete them.")


if __name__ == "__main__":
    main()
