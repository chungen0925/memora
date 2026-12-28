-- Faces found in photos, and the names the user gives them.
-- Safe to run again on an existing database:
--   docker compose exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < backend/db/init/002_faces.sql

ALTER TABLE photos ADD COLUMN IF NOT EXISTS faces_scanned BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS persons (
  id   SERIAL PRIMARY KEY,
  name TEXT NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 50)
);
CREATE UNIQUE INDEX IF NOT EXISTS persons_name_idx ON persons (lower(name));

CREATE TABLE IF NOT EXISTS faces (
  id        SERIAL PRIMARY KEY,
  photo_id  INT NOT NULL REFERENCES photos (id) ON DELETE CASCADE,
  -- Box as fractions of the upright image, so it fits the thumbnail too.
  box_x     REAL NOT NULL,
  box_y     REAL NOT NULL,
  box_w     REAL NOT NULL,
  box_h     REAL NOT NULL,
  score     REAL NOT NULL,                 -- detector confidence
  embedding VECTOR(128) NOT NULL,          -- SFace face vector, unit length
  person_id INT REFERENCES persons (id) ON DELETE SET NULL,
  manual    BOOLEAN NOT NULL DEFAULT FALSE, -- the user named or unnamed it: never auto-assign
  cluster   INT                             -- group of unnamed look-alike faces
);
CREATE INDEX IF NOT EXISTS faces_photo_idx ON faces (photo_id);
CREATE INDEX IF NOT EXISTS faces_person_idx ON faces (person_id);
