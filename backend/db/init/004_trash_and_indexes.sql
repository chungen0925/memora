-- Trash for approved cleanup, and vector indexes for large libraries.
-- Safe to run again on an existing database:
--   docker compose exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < backend/db/init/004_trash_and_indexes.sql

-- A trashed photo's file sits in photos/.trash/ until it is restored or
-- purged; it is left out of search, people and cleanup.
ALTER TABLE photos ADD COLUMN IF NOT EXISTS trashed_at TIMESTAMPTZ;
ALTER TABLE photos ADD COLUMN IF NOT EXISTS trash_path TEXT;

-- HNSW keeps vector search fast at tens of thousands of photos. Below a few
-- thousand rows Postgres still scans the table, which is exact anyway.
-- Queries that also filter set hnsw.iterative_scan so a filter cannot empty
-- the top-k (see repository.search_semantic).
CREATE INDEX IF NOT EXISTS photos_embedding_hnsw ON photos USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS faces_embedding_hnsw ON faces USING hnsw (embedding vector_cosine_ops);
