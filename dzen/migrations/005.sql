ALTER TABLE articles ADD COLUMN revisions INTEGER NOT NULL DEFAULT 0;
ALTER TABLE articles ADD COLUMN quality TEXT;
ALTER TABLE articles ADD COLUMN approved_hash TEXT;
CREATE TABLE checks (
 id INTEGER PRIMARY KEY,
 article_id INTEGER NOT NULL REFERENCES articles(id),
 revision INTEGER NOT NULL,
 report TEXT NOT NULL,
 checked INTEGER NOT NULL DEFAULT (unixepoch()),
 UNIQUE(article_id,revision)
);
