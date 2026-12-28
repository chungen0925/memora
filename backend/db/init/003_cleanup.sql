-- Smart cleanup: find duplicate and similar photos, suggest which to keep,
-- and record what the user approved. Nothing here deletes a file.
-- Safe to run again on an existing database:
--   docker compose exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < backend/db/init/003_cleanup.sql

ALTER TABLE photos ADD COLUMN IF NOT EXISTS phash      BIGINT;  -- 64-bit perceptual hash of the thumbnail
ALTER TABLE photos ADD COLUMN IF NOT EXISTS sharpness  REAL;    -- variance of the Laplacian: higher is sharper
ALTER TABLE photos ADD COLUMN IF NOT EXISTS width      INT;     -- of the original
ALTER TABLE photos ADD COLUMN IF NOT EXISTS height     INT;
ALTER TABLE photos ADD COLUMN IF NOT EXISTS file_bytes BIGINT;

-- Claude's suggestion for one group, cached by the group's photo ids ("12,40,41").
CREATE TABLE IF NOT EXISTS cleanup_reviews (
  group_key  TEXT PRIMARY KEY,
  keep_ids   INT[] NOT NULL,
  reasons    JSONB NOT NULL,          -- {"40": {"zh": "...", "en": "..."}}
  model      TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The user's decision per photo. 'remove' means "approved for the cleanup
-- list", not deleted: deleting files is a later, separate step.
CREATE TABLE IF NOT EXISTS cleanup_decisions (
  photo_id   INT PRIMARY KEY REFERENCES photos (id) ON DELETE CASCADE,
  decision   TEXT NOT NULL CHECK (decision IN ('remove', 'keep')),
  decided_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
