-- Keyword search over the same chunks. Stemming ("webhooks" matches "webhook") is what a pure
-- vector search with a weak embedder misses. Row-level security already covers the whole table,
-- so the new column and index add no new way to read a row.
ALTER TABLE chunks ADD COLUMN tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED;
CREATE INDEX chunks_tsv_idx ON chunks USING gin (tsv);
