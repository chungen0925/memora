CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE photos (
  id             SERIAL PRIMARY KEY,
  file_path      TEXT NOT NULL UNIQUE,   -- lets ingestion skip known files
  taken_at       TIMESTAMP,              -- EXIF local time, no timezone
  latitude       DOUBLE PRECISION,
  longitude      DOUBLE PRECISION,
  country_code   CHAR(2),                -- ISO 3166-1, e.g. JP
  place_name     TEXT,
  camera         TEXT,
  ai_tags        TEXT,
  ai_description TEXT,
  embedding      VECTOR(384)             -- embedding of ai_description
);

CREATE INDEX photos_taken_at_idx ON photos (taken_at);
CREATE INDEX photos_country_code_idx ON photos (country_code);
-- No vector index on purpose: exact search is fast and has full recall
-- at this scale. Add HNSW if the library grows to tens of thousands.
