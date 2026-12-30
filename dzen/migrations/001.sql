CREATE TABLE jobs (
 id INTEGER PRIMARY KEY,
 unique_key TEXT NOT NULL UNIQUE,
 kind TEXT NOT NULL,
 payload TEXT NOT NULL CHECK(json_valid(payload)),
 state TEXT NOT NULL CHECK(state IN ('ready','running','done','failed')),
 due INTEGER NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0,
 lease INTEGER,
 error TEXT
);
CREATE INDEX jobs_ready ON jobs(state,due);
