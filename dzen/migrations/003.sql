CREATE TABLE topics (
 id INTEGER PRIMARY KEY,
 title TEXT NOT NULL,
 signature TEXT NOT NULL UNIQUE,
 category TEXT NOT NULL,
 score INTEGER NOT NULL,
 state TEXT NOT NULL DEFAULT 'planned',
 slot TEXT UNIQUE,
 created INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE TABLE sources (
 id INTEGER PRIMARY KEY,
 topic_id INTEGER NOT NULL REFERENCES topics(id),
 url TEXT NOT NULL UNIQUE,
 title TEXT NOT NULL,
 body TEXT NOT NULL,
 collected INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE INDEX sources_topic ON sources(topic_id);
CREATE INDEX topics_plan ON topics(state, score DESC);
