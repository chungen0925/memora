"""Face grouping, naming and matching. Fake vectors in temp tables, plus one
check of the real models on a sample photo."""

import numpy as np
import pytest
from PIL import ImageOps

from app import faces
from app.config import PROJECT_ROOT
from app.db import connect

SAMPLE = PROJECT_ROOT / "photos" / "commons-samples" / "46_friends_food.jpg"


def vec(*weights: float) -> np.ndarray:
    v = np.zeros(faces.DIMENSIONS, dtype=np.float32)
    v[: len(weights)] = weights
    return v / np.linalg.norm(v)


ALICE, BOB, CAROL = vec(1, 0, 0), vec(0, 1, 0), vec(0, 0, 1)
ALICE_AGAIN = vec(1, 0.3, 0)  # similarity 0.96 with ALICE


# --- grouping (pure) ---------------------------------------------------------


def test_group_joins_look_alikes_across_photos():
    groups = faces.group([1, 2, 3], np.array([ALICE, ALICE_AGAIN, BOB]))
    assert groups[0] == groups[1] != groups[2]


def test_group_never_puts_two_faces_of_one_photo_together():
    # Two near-identical faces in photo 1 (twins, or a mirror) stay apart.
    groups = faces.group([1, 1], np.array([ALICE, ALICE_AGAIN]))
    assert groups[0] != groups[1]


def test_group_respects_threshold():
    just_below = vec(1, 2.2, 0)  # similarity with ALICE ~0.41
    assert float(just_below @ ALICE) < faces.SAME_PERSON
    groups = faces.group([1, 2], np.array([ALICE, just_below]))
    assert groups[0] != groups[1]


# --- naming and matching (database, temp tables) -----------------------------


@pytest.fixture
def conn():
    connection = connect()
    for table in ("photos", "persons", "faces"):
        connection.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")
    yield connection
    connection.rollback()
    connection.close()


def add_photo(conn, name: str) -> int:
    return conn.execute(
        "INSERT INTO photos (file_path, faces_scanned) VALUES (%s, TRUE) RETURNING id", (name,)
    ).fetchone()[0]


def add_face(conn, photo_id: int, vector: np.ndarray) -> int:
    return conn.execute(
        "INSERT INTO faces (photo_id, box_x, box_y, box_w, box_h, score, embedding)"
        " VALUES (%s, 0.1, 0.1, 0.2, 0.2, 0.9, %s) RETURNING id",
        (photo_id, vector),
    ).fetchone()[0]


def names(conn) -> dict[int, str | None]:
    rows = conn.execute(
        "SELECT f.id, p.name FROM faces f LEFT JOIN persons p ON p.id = f.person_id"
    ).fetchall()
    return dict(rows)


def test_naming_one_face_names_its_look_alikes_in_other_photos(conn):
    p1, p2, p3 = add_photo(conn, "a"), add_photo(conn, "b"), add_photo(conn, "c")
    alice1, bob1 = add_face(conn, p1, ALICE), add_face(conn, p1, BOB)
    alice2 = add_face(conn, p2, ALICE_AGAIN)
    carol3 = add_face(conn, p3, CAROL)
    faces.regroup(conn)

    faces.name_faces(conn, [alice1], "  Alice  ")

    assert names(conn) == {alice1: "Alice", alice2: "Alice", bob1: None, carol3: None}


def test_name_is_case_insensitive_and_merges(conn):
    p1, p2 = add_photo(conn, "a"), add_photo(conn, "b")
    f1, f2 = add_face(conn, p1, BOB), add_face(conn, p2, CAROL)
    first = faces.name_faces(conn, [f1], "媽媽")
    assert faces.name_faces(conn, [f2], "媽媽") == first
    english = faces.name_faces(conn, [f2], "mom")
    assert faces.name_faces(conn, [f1], "MOM") == english


def test_a_person_is_matched_once_per_photo(conn):
    p1, p2 = add_photo(conn, "a"), add_photo(conn, "b")
    named = add_face(conn, p1, ALICE)
    close, closer = add_face(conn, p2, vec(1, 0.5, 0)), add_face(conn, p2, ALICE_AGAIN)
    faces.name_faces(conn, [named], "Alice")
    assert names(conn)[closer] == "Alice"
    assert names(conn)[close] is None


def test_unnamed_face_is_not_auto_named_again(conn):
    p1, p2 = add_photo(conn, "a"), add_photo(conn, "b")
    alice1, alice2 = add_face(conn, p1, ALICE), add_face(conn, p2, ALICE_AGAIN)
    faces.name_faces(conn, [alice1], "Alice")
    assert names(conn)[alice2] == "Alice"

    faces.unname_faces(conn, [alice2])  # the user says: that is not Alice
    faces.assign_known(conn)
    assert names(conn)[alice2] is None

    faces.unname_faces(conn, [alice1])
    assert conn.execute("SELECT count(*) FROM persons").fetchone()[0] == 0  # no faces left


# --- the real models ---------------------------------------------------------


@pytest.mark.skipif(not SAMPLE.is_file(), reason="sample photos not downloaded")
def test_same_faces_match_in_a_mirrored_smaller_copy():
    image = faces.open_upright(SAMPLE)
    original = faces.detect(image)
    assert len(original) >= 2

    copy = ImageOps.mirror(image)
    copy = copy.resize((int(copy.width * 0.8), int(copy.height * 0.8)))
    mirrored = faces.detect(copy)

    def centre(face, flip=False):
        x, y, w, h = face.box
        return np.array([1 - x - w / 2 if flip else x + w / 2, y + h / 2])

    checked = 0
    for face in original:
        # The same face in the mirrored copy sits at the mirrored spot. Faces
        # near the size cut-off may be missed in the smaller copy: skip those.
        near = [m for m in mirrored if np.abs(centre(m, flip=True) - centre(face)).max() < face.box[2] / 2]
        if near:
            assert float(face.vector @ near[0].vector) >= faces.SAME_PERSON
            checked += 1
    assert checked >= 2
    # Different people in the same photo do not look alike.
    vectors = np.array([f.vector for f in original])
    similarity = vectors @ vectors.T
    np.fill_diagonal(similarity, 0)
    assert similarity.max() < faces.SAME_PERSON
