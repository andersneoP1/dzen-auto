ALTER TABLE jobs RENAME TO old_jobs;
CREATE TABLE jobs (
 id INTEGER PRIMARY KEY,
 unique_key TEXT NOT NULL UNIQUE,
 kind TEXT NOT NULL,
 payload TEXT NOT NULL CHECK(json_valid(payload)),
 state TEXT NOT NULL CHECK(state IN ('ready','running','waiting','done','failed','skipped')),
 due INTEGER NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0,
 lease INTEGER,
 error TEXT,
 scheduled INTEGER,
 completed INTEGER
);
INSERT INTO jobs(id, unique_key, kind, payload, state, due, attempts, lease, error, scheduled)
 SELECT id, unique_key, kind, payload, state, due, attempts, lease, error,
        CASE WHEN kind='produce' THEN due END FROM old_jobs;
DROP TABLE old_jobs;
CREATE INDEX jobs_ready ON jobs(state,due);
CREATE INDEX jobs_last ON jobs(kind,completed);
UPDATE jobs SET state='waiting', error='LegacyPackage', attempts=0, due=0
 WHERE kind='produce' AND state='done' AND EXISTS (
   SELECT 1 FROM topics t JOIN articles a ON a.topic_id=t.id
   WHERE t.slot=json_extract(jobs.payload,'$.slot') AND a.state='accepted'
 );
UPDATE jobs SET state='skipped', error='LegacyMissingArticle'
 WHERE kind='produce' AND state='done';
