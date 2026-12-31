-- Trips found in the library (app.trips): the base for vlogs and travel diaries.
-- Safe to run again:
--   docker compose exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < backend/db/init/008_trips.sql

CREATE TABLE IF NOT EXISTS trips (
  id           SERIAL PRIMARY KEY,
  name         TEXT NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 80),
  started_at   TIMESTAMP NOT NULL,      -- first photo, local time like taken_at
  ended_at     TIMESTAMP NOT NULL,      -- last photo
  region       TEXT,                    -- most common region, e.g. "Jeju-do"
  country_code CHAR(2),
  -- The user renamed, merged or split it: detection keeps it as it is and
  -- only adds new photos that fall inside its dates.
  locked       BOOLEAN NOT NULL DEFAULT FALSE,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE photos ADD COLUMN IF NOT EXISTS trip_id INT REFERENCES trips (id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS photos_trip_idx ON photos (trip_id);
