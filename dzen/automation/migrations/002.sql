CREATE TABLE control (
 id INTEGER PRIMARY KEY CHECK(id=1),
 revision INTEGER NOT NULL DEFAULT 1,
 mode TEXT NOT NULL DEFAULT 'paused' CHECK(mode IN ('paused','running','emergency')),
 daily INTEGER CHECK(daily IN (2,3)),
 disabled TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(disabled)),
 links TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(links)),
 reports INTEGER NOT NULL DEFAULT 1 CHECK(reports IN (0,1))
);
INSERT INTO control(id) VALUES(1);
CREATE TABLE telegram_panel (
 owner INTEGER PRIMARY KEY,
 message INTEGER,
 picture INTEGER,
 action TEXT,
 expires INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE telegram_updates (
 update_id INTEGER PRIMARY KEY,
 received INTEGER NOT NULL
);
CREATE TABLE notifications (
 event TEXT PRIMARY KEY,
 body TEXT NOT NULL,
 created INTEGER NOT NULL,
 due INTEGER NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0,
 state TEXT NOT NULL DEFAULT 'ready' CHECK(state IN ('ready','sending','sent','failed')),
 sent INTEGER
);
CREATE INDEX notifications_due ON notifications(state,due);
CREATE TABLE review_wait (
 article_id INTEGER PRIMARY KEY REFERENCES publications(article_id),
 revision INTEGER NOT NULL,
 due INTEGER NOT NULL,
 error TEXT NOT NULL,
 attempts INTEGER NOT NULL
);
CREATE TABLE control_errors (
 id INTEGER PRIMARY KEY,
 component TEXT NOT NULL,
 error TEXT NOT NULL,
 created INTEGER NOT NULL,
 repeats INTEGER NOT NULL DEFAULT 1
);
