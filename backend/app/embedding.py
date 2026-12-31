"""Turn photo descriptions and search questions into vectors, locally.

The model runs on this computer: no text leaves it and nothing is billed.
e5 models expect "passage: " on stored text and "query: " on questions.

Usage: uv run python -m app.embedding
"""

from functools import lru_cache

import numpy as np
import psycopg

from app.db import connect

MODEL_NAME = "intfloat/multilingual-e5-small"
DIMENSIONS = 384  # must match VECTOR(384) in 001_photos.sql


@lru_cache(maxsize=1)
def _model():
    from sentence_transformers import SentenceTransformer  # slow import, load once

    model = SentenceTransformer(MODEL_NAME)
    assert model.get_embedding_dimension() == DIMENSIONS
    return model


def photo_text(description: str, tags: str | None, ocr_text: str | None = None) -> str:
    text = f"{description} 標籤：{tags}" if tags else description
    if ocr_text:
        # Text on signs and menus, so "the 江爸豆花 stall" finds it by meaning too.
        text += " 照片中的文字：" + " ".join(ocr_text.split())[:300]
    return text


def embed_passages(texts: list[str]) -> np.ndarray:
    # Normalized, so cosine distance in pgvector equals 1 - dot product.
    return _model().encode([f"passage: {t}" for t in texts], normalize_embeddings=True)


def embed_query(question: str) -> np.ndarray:
    return _model().encode(f"query: {question}", normalize_embeddings=True)


def embed_pending(conn: psycopg.Connection) -> int:
    rows = conn.execute(
        "SELECT id, ai_description, ai_tags, ocr_text FROM photos WHERE embedding IS NULL"
        # Screenshots are not labelled (app.tagging): their text is what describes them.
        " AND (ai_description IS NOT NULL OR (media_type = 'screenshot' AND ocr_text IS NOT NULL))"
        " ORDER BY id"
    ).fetchall()
    if not rows:
        return 0
    vectors = embed_passages([photo_text(desc or "螢幕截圖", tags, text) for _, desc, tags, text in rows])
    with conn.transaction():
        for (photo_id, *_), vector in zip(rows, vectors):
            conn.execute("UPDATE photos SET embedding = %s WHERE id = %s", (vector, photo_id))
    return len(rows)


def main() -> None:
    with connect() as conn:
        conn.autocommit = True
        print(f"embedded {embed_pending(conn)} photos with {MODEL_NAME}")


if __name__ == "__main__":
    main()
