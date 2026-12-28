import psycopg
from pgvector.psycopg import register_vector

from app.config import settings


def connect() -> psycopg.Connection:
    conn = psycopg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        dbname=settings.postgres_db,
        # With an HNSW index, a filtered vector search keeps scanning until it
        # has enough rows, instead of filtering a fixed top-k down to nothing.
        options="-c hnsw.iterative_scan=strict_order",
    )
    register_vector(conn)
    return conn
