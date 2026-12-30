ALTER TABLE sources ADD COLUMN priority INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sources ADD COLUMN published INTEGER;
ALTER TABLE articles ADD COLUMN source_ids TEXT CHECK(source_ids IS NULL OR json_valid(source_ids));
UPDATE articles SET source_ids=(
    SELECT json_group_array(id) FROM (
        SELECT id FROM sources WHERE topic_id=articles.topic_id ORDER BY id LIMIT 3
    )
);
