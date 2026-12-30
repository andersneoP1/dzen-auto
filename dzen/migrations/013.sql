CREATE TABLE rejected_editions (
 article_id INTEGER NOT NULL REFERENCES articles(id),
 last_revision INTEGER NOT NULL,
 snapshot TEXT NOT NULL CHECK(json_valid(snapshot)),
 new_brief TEXT NOT NULL,
 created INTEGER NOT NULL DEFAULT (unixepoch()),
 PRIMARY KEY(article_id,last_revision)
);
