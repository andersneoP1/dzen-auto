ALTER TABLE articles ADD COLUMN reviewer_model TEXT;
ALTER TABLE articles ADD COLUMN sources_hash TEXT;
CREATE INDEX articles_archive ON articles(state,demo,id);
