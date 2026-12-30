CREATE TABLE assets (
 id INTEGER PRIMARY KEY,
 article_id INTEGER NOT NULL REFERENCES articles(id),
 role TEXT NOT NULL CHECK(role IN ('cover','detail')),
 origin TEXT NOT NULL,
 license TEXT NOT NULL,
 prompt TEXT NOT NULL,
 alt TEXT NOT NULL,
 digest TEXT NOT NULL UNIQUE,
 dhash TEXT NOT NULL,
 width INTEGER NOT NULL,
 height INTEGER NOT NULL,
 UNIQUE(article_id,role)
);
