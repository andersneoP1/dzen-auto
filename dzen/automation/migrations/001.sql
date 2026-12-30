-- Версия расширения не конкурирует с PRAGMA user_version редакционного ядра.
CREATE TABLE automation_schema (
 version INTEGER PRIMARY KEY,
 applied INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE TABLE publications (
 article_id INTEGER PRIMARY KEY REFERENCES articles(id),
 pub_key TEXT NOT NULL UNIQUE,
 demo INTEGER NOT NULL CHECK(demo IN (0,1)),
 base_hash TEXT NOT NULL,
 version INTEGER NOT NULL DEFAULT 1,
 revision INTEGER NOT NULL DEFAULT 1,
 state TEXT NOT NULL CHECK(state IN (
   'draft','review','changes','reviewed','approved','queued','sending','uncertain',
   'handoff','studio_draft','scheduled','processing','blocked','published','rejected','simulated'
 )),
 author_note TEXT,
 approved_hash TEXT,
 due INTEGER,
 adapter TEXT CHECK(adapter IN ('manual','test')),
 external_id TEXT UNIQUE,
 url TEXT UNIQUE,
 published INTEGER,
 checked INTEGER,
 updated INTEGER NOT NULL,
 CHECK(state!='published' OR (url IS NOT NULL AND published IS NOT NULL AND demo=0 AND adapter='manual')),
 CHECK(state!='simulated' OR (published IS NOT NULL AND demo=1 AND adapter='test'))
);
CREATE INDEX publications_due ON publications(state,due);
CREATE TABLE editions (
 article_id INTEGER NOT NULL REFERENCES publications(article_id),
 version INTEGER NOT NULL,
 draft TEXT NOT NULL CHECK(json_valid(draft)),
 target TEXT NOT NULL,
 fingerprint TEXT NOT NULL,
 contributor TEXT NOT NULL,
 created INTEGER NOT NULL,
 PRIMARY KEY(article_id, version)
);
CREATE TABLE edition_reviews (
 id INTEGER PRIMARY KEY,
 article_id INTEGER NOT NULL,
 version INTEGER NOT NULL,
 provider TEXT NOT NULL,
 model TEXT NOT NULL,
 report TEXT NOT NULL CHECK(json_valid(report)),
 checked INTEGER NOT NULL,
 FOREIGN KEY(article_id,version) REFERENCES editions(article_id,version)
);
CREATE INDEX edition_reviews_last ON edition_reviews(article_id, version, id);
CREATE TABLE publication_events (
 id INTEGER PRIMARY KEY,
 article_id INTEGER NOT NULL REFERENCES publications(article_id),
 version INTEGER NOT NULL,
 revision INTEGER NOT NULL,
 state TEXT NOT NULL,
 at INTEGER NOT NULL,
 detail TEXT NOT NULL DEFAULT '',
 UNIQUE(article_id,revision)
);
CREATE TABLE test_receipts (
 pub_key TEXT PRIMARY KEY,
 fingerprint TEXT NOT NULL,
 delivered INTEGER NOT NULL
);
