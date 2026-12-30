CREATE TABLE editorial_edits (
 article_id INTEGER NOT NULL REFERENCES articles(id),
 revision INTEGER NOT NULL,
 previous_draft TEXT NOT NULL,
 edited_hash TEXT NOT NULL,
 contributor TEXT NOT NULL,
 created INTEGER NOT NULL DEFAULT (unixepoch()),
 PRIMARY KEY(article_id,revision)
);
