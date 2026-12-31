-- A queue for Claude labelling thousands of photos: resumable, retried,
-- within a budget. Safe to run again:
--   docker compose exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < backend/db/init/007_tagging.sql

-- pending  -> waiting to be labelled
-- queued   -> sent in a Message Batch (tag_batch_id), result not collected yet
-- tagged   -> has ai_tags and ai_description
-- failed   -> gave up after 3 tries (tag_error says why); --retry-failed re-queues
-- skipped  -> not labelled on purpose: screenshots (found by their text) and videos
ALTER TABLE photos ADD COLUMN IF NOT EXISTS tag_status TEXT NOT NULL DEFAULT 'pending';
DO $$ BEGIN
  ALTER TABLE photos ADD CONSTRAINT photos_tag_status_check
    CHECK (tag_status IN ('pending', 'queued', 'tagged', 'failed', 'skipped'));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
ALTER TABLE photos ADD COLUMN IF NOT EXISTS tag_attempts INT NOT NULL DEFAULT 0;
ALTER TABLE photos ADD COLUMN IF NOT EXISTS tag_error TEXT;
ALTER TABLE photos ADD COLUMN IF NOT EXISTS tag_batch_id TEXT;
CREATE INDEX IF NOT EXISTS photos_tag_status_idx ON photos (tag_status);

UPDATE photos SET tag_status = 'tagged' WHERE ai_description IS NOT NULL AND tag_status <> 'tagged';

-- What each labelling run cost, so the total spend is known.
CREATE TABLE IF NOT EXISTS tag_usage (
  id            SERIAL PRIMARY KEY,
  ran_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  mode          TEXT NOT NULL CHECK (mode IN ('standard', 'batch')),
  model         TEXT NOT NULL,
  photos        INT NOT NULL,          -- labelled successfully
  input_tokens  BIGINT NOT NULL,
  output_tokens BIGINT NOT NULL,
  cost_usd      NUMERIC(10, 4) NOT NULL
);
