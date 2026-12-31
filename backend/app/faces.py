"""Find faces, group the ones that look alike, and attach the names the user gives.

Everything here runs on this computer: OpenCV's YuNet finds faces and SFace
turns each face into a 128-number vector. Faces never go to Claude.

Usage: uv run python -m app.faces
"""

import argparse
import hashlib
import urllib.request
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
import psycopg
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from app.config import PROJECT_ROOT
from app.db import connect

register_heif_opener()

MODEL_DIR = PROJECT_ROOT / "data" / "models"
ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models"
MODELS = {  # file name, URL, SHA-256
    "detector": (
        "face_detection_yunet_2023mar.onnx",
        f"{ZOO}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    ),
    "recognizer": (
        "face_recognition_sface_2021dec.onnx",
        f"{ZOO}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
    ),
}

DIMENSIONS = 128
SCAN_SIZE = 2048  # longest side the detector sees; the 1024 thumbnail loses small faces
DETECT_SCORE = 0.8
# Faces smaller than this (at SCAN_SIZE) give vectors that match strangers:
# on the sample library, keeping them made 82 false cross-photo matches.
MIN_FACE_PX = 40
# Cosine similarity for "same person". SFace's published value is 0.363, but
# strangers in the sample library reached 0.395, so this asks for a bit more.
SAME_PERSON = 0.42


@dataclass
class Face:
    box: tuple[float, float, float, float]  # x, y, w, h as fractions of the image
    score: float
    vector: np.ndarray


@dataclass
class ScanReport:
    scanned: int = 0
    faces: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    assigned: int = 0


def _model_path(key: str) -> Path:
    """The model file, downloaded once and checked against its pinned hash."""
    name, url, sha256 = MODELS[key]
    path = MODEL_DIR / name
    if not path.is_file():
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".part")
        urllib.request.urlretrieve(url, partial)
        if hashlib.sha256(partial.read_bytes()).hexdigest() != sha256:
            partial.unlink()
            raise RuntimeError(f"{name}: download does not match the pinned SHA-256")
        partial.rename(path)
    return path


@lru_cache(maxsize=1)
def _models():
    detector = cv2.FaceDetectorYN.create(
        str(_model_path("detector")), "", (320, 320), DETECT_SCORE, 0.3, 5000
    )
    recognizer = cv2.FaceRecognizerSF.create(str(_model_path("recognizer")), "")
    return detector, recognizer


def open_upright(path: Path, size: int = SCAN_SIZE) -> Image.Image:
    """The photo turned the way it was taken (as the thumbnail is), at most size px."""
    with Image.open(path) as image:
        image.draft("RGB", (size, size))  # JPEG: decode at reduced size, much faster
        upright = ImageOps.exif_transpose(image).convert("RGB")
    upright.thumbnail((size, size))
    return upright


def detect(image: Image.Image) -> list[Face]:
    detector, recognizer = _models()
    bgr = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
    height, width = bgr.shape[:2]
    detector.setInputSize((width, height))
    _, found = detector.detect(bgr)
    faces = []
    for row in [] if found is None else found:
        x, y, w, h = (float(v) for v in row[:4])
        if min(w, h) < MIN_FACE_PX:
            continue
        vector = recognizer.feature(recognizer.alignCrop(bgr, row)).flatten()
        vector = vector / np.linalg.norm(vector)
        x0, y0 = max(x, 0.0), max(y, 0.0)
        box = (x0 / width, y0 / height, min(w, width - x0) / width, min(h, height - y0) / height)
        faces.append(Face(box=box, score=float(row[-1]), vector=vector))
    return faces


def scan_pending(conn: psycopg.Connection, limit: int | None = None) -> ScanReport:
    """Find faces in photos not scanned yet, then match and regroup."""
    rows = conn.execute(
        "SELECT id, file_path FROM photos WHERE NOT faces_scanned AND trashed_at IS NULL AND media_type <> 'video' ORDER BY id LIMIT %s", (limit,)
    ).fetchall()
    report = ScanReport()
    for photo_id, file_path in rows:
        try:
            faces = detect(open_upright(Path(file_path)))
        except (OSError, ValueError, cv2.error) as error:
            report.failed.append((file_path, str(error)))
            continue
        with conn.transaction():
            conn.execute("DELETE FROM faces WHERE photo_id = %s", (photo_id,))
            for face in faces:
                conn.execute(
                    "INSERT INTO faces (photo_id, box_x, box_y, box_w, box_h, score, embedding)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (photo_id, *face.box, face.score, face.vector),
                )
            conn.execute("UPDATE photos SET faces_scanned = TRUE WHERE id = %s", (photo_id,))
        report.scanned += 1
        report.faces += len(faces)
    report.assigned = assign_known(conn)
    regroup(conn)
    return report


def assign_known(conn: psycopg.Connection) -> int:
    """Give each unnamed face the name of the nearest named face, if close enough.

    pgvector finds the nearest named face per unnamed face. A person appears at
    most once per photo, so the closest match in a photo wins.
    """
    candidates = conn.execute(
        """
        SELECT u.id, u.photo_id, best.person_id
        FROM faces u
        CROSS JOIN LATERAL (
            SELECT n.person_id, n.embedding <=> u.embedding AS distance
            FROM faces n
            WHERE n.person_id IS NOT NULL AND n.photo_id <> u.photo_id
            ORDER BY n.embedding <=> u.embedding
            LIMIT 1
        ) best
        WHERE u.person_id IS NULL AND NOT u.manual AND best.distance <= %s
        ORDER BY best.distance
        """,
        (1 - SAME_PERSON,),
    ).fetchall()
    taken = set(conn.execute("SELECT photo_id, person_id FROM faces WHERE person_id IS NOT NULL"))
    assigned = 0
    with conn.transaction():
        for face_id, photo_id, person_id in candidates:
            if (photo_id, person_id) in taken:
                continue
            conn.execute("UPDATE faces SET person_id = %s, cluster = NULL WHERE id = %s", (person_id, face_id))
            taken.add((photo_id, person_id))
            assigned += 1
    return assigned


def group(photo_ids: list[int], vectors: np.ndarray, threshold: float = SAME_PERSON) -> list[int]:
    """Group look-alike faces; returns a group index per face.

    Most similar pairs join first. Two groups never merge if they would put two
    faces of one photo together: one photo cannot show the same person twice.
    """
    count = len(photo_ids)
    parent = list(range(count))
    photos = [{p} for p in photo_ids]

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    if count > 1:
        similarity = vectors @ vectors.T
        rows, cols = np.triu_indices(count, k=1)
        scores = similarity[rows, cols]
        for k in np.argsort(-scores):
            if scores[k] < threshold:
                break
            a, b = root(int(rows[k])), root(int(cols[k]))
            if a != b and not photos[a] & photos[b]:
                parent[b] = a
                photos[a] |= photos[b]
    return [root(i) for i in range(count)]


def regroup(conn: psycopg.Connection) -> None:
    """Recompute groups of unnamed faces. A group is named after its lowest face id."""
    rows = conn.execute(
        "SELECT id, photo_id, embedding FROM faces WHERE person_id IS NULL ORDER BY id"
    ).fetchall()
    with conn.transaction():
        conn.execute("UPDATE faces SET cluster = NULL WHERE person_id IS NOT NULL AND cluster IS NOT NULL")
        if not rows:
            return
        ids = [r[0] for r in rows]
        groups = group([r[1] for r in rows], np.array([r[2].to_numpy() for r in rows], dtype=np.float32))
        first: dict[int, int] = {}
        for face_id, g in zip(ids, groups):
            first.setdefault(g, face_id)
        with conn.cursor() as cur:
            cur.executemany(
                "UPDATE faces SET cluster = %s WHERE id = %s",
                [(first[g], face_id) for face_id, g in zip(ids, groups)],
            )


def name_faces(conn: psycopg.Connection, face_ids: list[int], name: str) -> int:
    """Name these faces (a new or an existing person), then match the rest again."""
    name = " ".join(name.split())
    with conn.transaction():
        person_id = conn.execute(
            "INSERT INTO persons (name) VALUES (%s)"
            " ON CONFLICT ((lower(name))) DO UPDATE SET name = persons.name RETURNING id",
            (name,),
        ).fetchone()[0]
        conn.execute(
            "UPDATE faces SET person_id = %s, manual = TRUE, cluster = NULL WHERE id = ANY(%s)",
            (person_id, face_ids),
        )
    assign_known(conn)
    regroup(conn)
    return person_id


def unname_faces(conn: psycopg.Connection, face_ids: list[int]) -> None:
    """Take the name off these faces (a wrong match). They are not auto-named again."""
    with conn.transaction():
        conn.execute("UPDATE faces SET person_id = NULL, manual = TRUE WHERE id = ANY(%s)", (face_ids,))
        conn.execute("DELETE FROM persons p WHERE NOT EXISTS (SELECT 1 FROM faces f WHERE f.person_id = p.id)")
    regroup(conn)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--rescan", action="store_true", help="scan every photo again; keeps no names")
    args = parser.parse_args()
    with connect() as conn:
        conn.autocommit = True
        if args.rescan:
            conn.execute("UPDATE photos SET faces_scanned = FALSE")
        report = scan_pending(conn, args.limit)
        groups = conn.execute("SELECT count(DISTINCT cluster) FROM faces").fetchone()[0]
    print(
        f"scanned {report.scanned} photos, {report.faces} faces, "
        f"auto-named {report.assigned}, {groups} unnamed groups, failed {len(report.failed)}"
    )
    for path, error in report.failed:
        print(f"  {path}: {error}")


if __name__ == "__main__":
    main()
