CREATE TABLE visual_checks (
 digest TEXT NOT NULL REFERENCES assets(digest),
 article_hash TEXT NOT NULL,
 model TEXT NOT NULL,
 matched INTEGER NOT NULL CHECK(matched IN (0,1)),
 artifacts INTEGER NOT NULL CHECK(artifacts IN (0,1)),
 checked INTEGER NOT NULL DEFAULT (unixepoch()),
 PRIMARY KEY(digest,article_hash)
);
