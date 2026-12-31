-- Vlogs made from a trip (app.vlog). Safe to run again:
--   docker compose exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < backend/db/init/009_vlogs.sql

CREATE TABLE IF NOT EXISTS vlogs (
  id               SERIAL PRIMARY KEY,
  trip_id          INT REFERENCES trips (id) ON DELETE SET NULL,
  status           TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed')),
  orientation      TEXT NOT NULL CHECK (orientation IN ('vertical', 'horizontal')),
  title            TEXT,
  music            TEXT,                -- file name inside the music folder
  max_clips        INT NOT NULL,
  photo_ids        INT[],               -- the clips used, in order
  duration_seconds REAL,
  output_path      TEXT,
  error            TEXT,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at      TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS vlogs_trip_idx ON vlogs (trip_id);
