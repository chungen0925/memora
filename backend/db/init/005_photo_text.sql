-- Text found in photos (signs, menus, tickets, screenshots), for search.
-- Safe to run more than once.
CREATE EXTENSION IF NOT EXISTS pg_trgm;

ALTER TABLE photos ADD COLUMN IF NOT EXISTS text_scanned BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE photos ADD COLUMN IF NOT EXISTS ocr_text TEXT;     -- every line, newline separated
ALTER TABLE photos ADD COLUMN IF NOT EXISTS ocr_engine TEXT;   -- azure-document-intelligence | claude
-- Lower case without spaces, so "江爸 豆花" and "Bosco Verde" match "江爸豆花" and "BOSCOVERDE".
ALTER TABLE photos ADD COLUMN IF NOT EXISTS ocr_norm TEXT
    GENERATED ALWAYS AS (lower(regexp_replace(ocr_text, '\s+', '', 'g'))) STORED;
CREATE INDEX IF NOT EXISTS photos_ocr_norm_trgm ON photos USING gin (ocr_norm gin_trgm_ops);

CREATE TABLE IF NOT EXISTS photo_text_lines (
    id SERIAL PRIMARY KEY,
    photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    line_no INTEGER NOT NULL,
    content TEXT NOT NULL,
    -- Polygon x1,y1,x2,y2,... as fractions of the image (0-1); NULL when the engine gives none.
    polygon REAL[],
    confidence REAL,  -- lowest word confidence in the line; NULL when the engine gives none
    UNIQUE (photo_id, line_no)
);
