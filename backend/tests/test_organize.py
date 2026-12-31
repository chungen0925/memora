"""Sorting an iPhone export into the library. No database needed."""

import shutil

import pytest
from PIL import Image

from app import media, organize
from tests.test_ingest import make_photo, make_video, needs_ffmpeg


@pytest.fixture
def export(tmp_path):
    folder = tmp_path / "export"
    folder.mkdir()
    return folder


def where(result, library):
    return {s.source.name: (str(s.target.relative_to(library)), s.status) for s in result.steps}


def files_in(folder):
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())


@needs_ffmpeg
def test_sorts_by_month_and_type(export, tmp_path):
    library = tmp_path / "library"
    make_photo(export / "IMG_0001.HEIC", taken="2025:07:15 18:30:00")
    (export / "IMG_0001.AAE").write_text("<plist/>")
    Image.new("RGB", (60, 120)).save(export / "Screenshot 2026-12-28 at 10.00.00.png")
    make_photo(export / "IMG_0002.HEIC", taken="2026:12:30 14:03:00")
    make_video(export / "IMG_0002.MOV", taken="2026-12-30T14:03:01+0900")
    make_video(export / "IMG_0003.MOV", taken="2026-12-31T09:00:00+0900")
    (export / "notes.txt").write_text("hi")

    result = organize.plan(export, library)

    assert where(result, library) == {
        "IMG_0001.HEIC": ("2025/2025-07/Photos/IMG_0001.HEIC", "copy"),
        "IMG_0001.AAE": ("2025/2025-07/Photos/IMG_0001.AAE", "copy"),
        "Screenshot 2026-12-28 at 10.00.00.png": ("2026/2026-12/Screenshots/Screenshot 2026-12-28 at 10.00.00.png", "copy"),
        "IMG_0002.HEIC": ("2026/2026-12/LivePhotos/IMG_0002.HEIC", "copy"),
        "IMG_0002.MOV": ("2026/2026-12/LivePhotos/IMG_0002.MOV", "copy"),
        "IMG_0003.MOV": ("2026/2026-12/Videos/IMG_0003.MOV", "copy"),
        "notes.txt": (f"{media.capture_date(export / 'notes.txt'):%Y/%Y-%m}/Other/notes.txt", "copy"),
    }


def test_preview_touches_nothing_and_apply_copies(export, tmp_path):
    library = tmp_path / "library"
    make_photo(export / "a.jpg")
    before = files_in(export)

    result = organize.plan(export, library)
    assert not library.exists()

    organize.apply(result)
    assert files_in(library) == ["2025/2025-07/Photos/a.jpg"]
    assert files_in(export) == before  # copied, not moved


def test_duplicates_in_the_export_and_second_runs_are_skipped(export, tmp_path):
    library = tmp_path / "library"
    make_photo(export / "a.jpg")
    shutil.copy(export / "a.jpg", export / "a copy.jpg")

    first = organize.plan(export, library)
    assert sorted(s.status for s in first.steps) == ["copy", "skip-duplicate"]
    organize.apply(first)

    second = organize.plan(export, library)
    assert {s.status for s in second.steps} == {"skip-duplicate"}
    assert second.bytes_to_copy() == 0


@needs_ffmpeg
def test_name_clash_renames_a_live_photo_pair_together(export, tmp_path):
    library = tmp_path / "library"
    clash = library / "2026" / "2026-12" / "LivePhotos"
    clash.mkdir(parents=True)
    make_photo(clash / "IMG_0005.HEIC", taken="2026:12:30 08:00:00")  # another phone's IMG_0005
    make_photo(export / "IMG_0005.HEIC", taken="2026:12:30 14:03:00")
    make_video(export / "IMG_0005.MOV")

    targets = {s.target.name for s in organize.plan(export, library).steps}
    assert targets == {"IMG_0005_2.HEIC", "IMG_0005_2.MOV"}


@needs_ffmpeg
def test_photos_already_in_the_library_are_skipped_with_their_video(export, tmp_path):
    make_photo(export / "IMG_0006.HEIC")
    make_video(export / "IMG_0006.MOV")
    known = {media.sha256(export / "IMG_0006.HEIC")}

    result = organize.plan(export, tmp_path / "library", known)
    assert {s.status for s in result.steps} == {"skip-in-library"}


def test_report_lists_every_file(export, tmp_path):
    make_photo(export / "a.jpg")
    result = organize.plan(export, tmp_path / "library")
    report = tmp_path / "report.csv"
    organize.write_report(result, report)
    lines = report.read_text(encoding="utf-8-sig").splitlines()
    assert lines[0] == "source,target,date,category,status,bytes" and len(lines) == 2
