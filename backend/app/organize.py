"""Sort an iPhone export (Image Capture) into the photo library by month and type.

    library/2026/2026-12/Photos/       photos
    library/2026/2026-12/Screenshots/  PNG or "Screenshot" in the name
    library/2026/2026-12/Videos/       videos
    library/2026/2026-12/LivePhotos/   a Live Photo's still and MOV, side by side
    library/2026/2026-12/Other/        anything else

Only a preview by default: nothing is copied without --apply. Files are
copied, never moved, unless --move is given, so the export stays as it was.
A file is skipped when the same content is already in this batch, at its
target, or in the database (imported or purged before). Every run writes a
CSV report of what happened to each file.

Usage:
    uv run python -m app.organize ~/Pictures/iPhone匯出 ~/Pictures/照片庫
    uv run python -m app.organize ~/Pictures/iPhone匯出 ~/Pictures/照片庫 --apply
Then import:  PHOTO_ROOT=~/Pictures/照片庫 uv run python -m app.ingest ~/Pictures/照片庫
"""

import argparse
import csv
import shutil
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import psycopg

from app import media

COPY, MOVE = "copy", "move"
SKIP_DUPLICATE = "skip-duplicate"    # already at the target, or twice in this export
SKIP_IN_LIBRARY = "skip-in-library"  # the database has this content (imported or purged)
FOLDERS = {
    media.PHOTO: "Photos",
    media.SCREENSHOT: "Screenshots",
    media.VIDEO: "Videos",
    media.LIVE_PHOTO: "LivePhotos",
}
OTHER = "Other"


@dataclass
class Unit:
    """Files that travel together: a photo, its Live Photo MOV, its .AAE edits."""

    main: Path
    files: list[Path]
    category: str


@dataclass
class Step:
    source: Path
    target: Path
    date: datetime
    category: str
    status: str
    size: int


@dataclass
class Plan:
    steps: list[Step] = field(default_factory=list)

    def counts(self) -> Counter:
        return Counter((f"{s.date:%Y-%m}", s.category, s.status) for s in self.steps)

    def bytes_to_copy(self) -> int:
        return sum(s.size for s in self.steps if s.status in (COPY, MOVE))


def find_files(folder: Path) -> list[Path]:
    return sorted(
        p for p in folder.rglob("*")
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(folder).parts)
    )


def group_units(files: list[Path]) -> list[Unit]:
    live = media.live_pairs(files)
    by_stem: dict[tuple[Path, str], list[Path]] = defaultdict(list)
    for path in files:
        by_stem[(path.parent, path.stem.lower())].append(path)
    units = []
    for group in by_stem.values():
        group.sort()
        stills = [p for p in group if p.suffix.lower() in media.PHOTO_EXT]
        videos = [p for p in group if p.suffix.lower() in media.VIDEO_EXT]
        if stills and any(p in live for p in stills):
            main = next(p for p in stills if p in live)
            units.append(Unit(main, group, FOLDERS[media.LIVE_PHOTO]))
        elif stills:
            # .AAE edits follow the photo; a second still (RAW + JPEG) too
            units.append(Unit(stills[0], [p for p in group if p not in videos], FOLDERS[media.still_type(stills[0])]))
            units += [Unit(v, [v], FOLDERS[media.VIDEO]) for v in videos]
        elif videos:
            units.append(Unit(videos[0], [p for p in group if p not in videos[1:]], FOLDERS[media.VIDEO]))
            units += [Unit(v, [v], FOLDERS[media.VIDEO]) for v in videos[1:]]
        else:
            units += [Unit(p, [p], OTHER) for p in group]
    # Among identical files the first one is copied: prefer the plainest name.
    return sorted(units, key=lambda u: (len(u.main.name), u.main))


class Hasher:
    def __init__(self) -> None:
        self._cache: dict[Path, str] = {}

    def __call__(self, path: Path) -> str:
        if path not in self._cache:
            self._cache[path] = media.sha256(path)
        return self._cache[path]


def _choose_stem(unit: Unit, target_dir: Path, digest: Hasher) -> str:
    """The file name every file of the unit gets. A clash with different
    content adds _2, _3 ... to all of them, so a Live Photo pair stays a pair."""
    stem, n = unit.main.stem, 2
    while True:
        clash = False
        for path in unit.files:
            target = target_dir / f"{stem}{path.suffix}"
            if target.exists() and (target.stat().st_size != path.stat().st_size or digest(target) != digest(path)):
                clash = True
                break
        if not clash:
            return stem
        stem, n = f"{unit.main.stem}_{n}", n + 1


def plan(source: Path, library: Path, known_hashes: set[str] = frozenset(), move: bool = False) -> Plan:
    """Decide where each file goes. Touches nothing."""
    digest = Hasher()
    result = Plan()
    seen: set[str] = set()
    action = MOVE if move else COPY
    for unit in group_units(find_files(source)):
        date = media.capture_date(unit.main)
        target_dir = library / f"{date:%Y}" / f"{date:%Y-%m}" / unit.category
        in_library = unit.main.suffix.lower() in media.MEDIA_EXT and digest(unit.main) in known_hashes
        stem = _choose_stem(unit, target_dir, digest)
        for path in unit.files:
            target = target_dir / f"{stem}{path.suffix}"
            if in_library:
                status = SKIP_IN_LIBRARY
            elif target.exists() or digest(path) in seen:
                status = SKIP_DUPLICATE  # _choose_stem made sure an existing target is identical
            else:
                status = action
            seen.add(digest(path))
            result.steps.append(Step(path, target, date, unit.category, status, path.stat().st_size))
    return result


def apply(result: Plan) -> None:
    for step in result.steps:
        if step.status not in (COPY, MOVE):
            continue
        step.target.parent.mkdir(parents=True, exist_ok=True)
        if step.status == MOVE:
            shutil.move(step.source, step.target)
        else:
            shutil.copy2(step.source, step.target)  # keeps the modification time


def write_report(result: Plan, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:  # BOM so Excel reads 中文
        writer = csv.writer(f)
        writer.writerow(["source", "target", "date", "category", "status", "bytes"])
        for s in result.steps:
            writer.writerow([s.source, s.target, f"{s.date:%Y-%m-%d %H:%M:%S}", s.category, s.status, s.size])


def known_hashes(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT content_hash FROM photos WHERE content_hash IS NOT NULL"
        " UNION SELECT content_hash FROM purged_hashes"
    )
    return {r[0] for r in rows}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path, help="the export folder")
    parser.add_argument("library", type=Path, help="the photo library")
    parser.add_argument("--apply", action="store_true", help="copy for real; without it, only preview")
    parser.add_argument("--move", action="store_true", help="move instead of copy")
    parser.add_argument("--no-db", action="store_true", help="do not check the database for known photos")
    args = parser.parse_args()

    source, library = args.source.expanduser().resolve(), args.library.expanduser().resolve()
    if not source.is_dir():
        sys.exit(f"export folder not found: {source}")
    if library.is_relative_to(source) or source.is_relative_to(library):
        sys.exit("the export folder and the library must not be inside each other")

    known: set[str] = set()
    if not args.no_db:
        from app.db import connect

        try:
            with connect() as conn:
                known = known_hashes(conn)
        except psycopg.OperationalError as error:
            sys.exit(f"cannot reach the database ({error}); start it, or pass --no-db")

    result = plan(source, library, known, move=args.move)
    if not result.steps:
        sys.exit("the export folder has no files")
    if args.apply:
        apply(result)

    print(f"{'Done' if args.apply else 'Preview only (nothing copied)'}: {len(result.steps)} files")
    for (month, category, status), n in sorted(result.counts().items()):
        print(f"  {month}  {category:<12} {status:<16} {n}")
    print(f"  {'copied' if args.apply else 'to copy'}: {result.bytes_to_copy() / 1e9:.2f} GB")

    report_dir = library if args.apply else Path.cwd()
    report = report_dir / f"organize_report_{datetime.now():%Y%m%d_%H%M%S}.csv"
    write_report(result, report)
    print(f"  report: {report}")
    if not args.apply:
        print("\nIf it looks right, run again with --apply.")


if __name__ == "__main__":
    main()
