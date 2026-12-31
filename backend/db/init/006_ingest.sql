-- Large imports from an iPhone export: duplicates by content, media types,
-- Live Photos and videos. Safe to run again on an existing database:
--   docker compose exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < backend/db/init/006_ingest.sql
-- Then fill content_hash for photos imported before this: uv run python -m app.ingest --backfill-hash

-- sha256 of the original. NULL only for rows imported before this migration
-- (and test rows); UNIQUE still allows many NULLs.
ALTER TABLE photos ADD COLUMN IF NOT EXISTS content_hash TEXT;
ALTER TABLE photos ADD COLUMN IF NOT EXISTS media_type TEXT NOT NULL DEFAULT 'photo';
DO $$ BEGIN
  ALTER TABLE photos ADD CONSTRAINT photos_media_type_check
    CHECK (media_type IN ('photo', 'screenshot', 'video', 'live_photo'));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
ALTER TABLE photos ADD COLUMN IF NOT EXISTS live_video_path TEXT;       -- the MOV half of a Live Photo
ALTER TABLE photos ADD COLUMN IF NOT EXISTS duration_seconds REAL;      -- videos only
ALTER TABLE photos ADD COLUMN IF NOT EXISTS imported_at TIMESTAMPTZ DEFAULT now();

CREATE UNIQUE INDEX IF NOT EXISTS photos_content_hash_idx ON photos (content_hash);
CREATE INDEX IF NOT EXISTS photos_media_type_idx ON photos (media_type);

-- Photos the user purged from the trash, so the next export of the same
-- phone does not bring them back.
CREATE TABLE IF NOT EXISTS purged_hashes (
  content_hash TEXT PRIMARY KEY,
  purged_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Existing PNGs are screenshots, as new imports will be.
UPDATE photos SET media_type = 'screenshot'
 WHERE media_type = 'photo' AND (file_path ILIKE '%.png' OR file_path ILIKE '%screenshot%');
