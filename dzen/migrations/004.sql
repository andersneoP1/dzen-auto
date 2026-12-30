CREATE TABLE articles (
 id INTEGER PRIMARY KEY,
 topic_id INTEGER NOT NULL UNIQUE REFERENCES topics(id),
 format TEXT NOT NULL,
 notes TEXT NOT NULL DEFAULT '',
 outline TEXT,
 draft TEXT,
 author TEXT,
 model TEXT,
 reviewer TEXT,
 review TEXT,
 state TEXT NOT NULL DEFAULT 'research',
 created INTEGER NOT NULL DEFAULT (unixepoch()),
 demo INTEGER NOT NULL CHECK(demo IN (0,1))
);
