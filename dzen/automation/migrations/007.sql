-- adapter сохраняет прежний контракт календаря (manual/test).
-- transport отделяет реальную браузерную доставку от выдачи локального комплекта.
ALTER TABLE publications ADD COLUMN transport TEXT NOT NULL DEFAULT 'local'
 CHECK(transport IN ('local','dzen'));
CREATE TABLE studio_operations (
 pub_key TEXT PRIMARY KEY REFERENCES publications(pub_key),
 fingerprint TEXT NOT NULL,
 channel_id TEXT NOT NULL,
 phase TEXT NOT NULL CHECK(phase IN (
   'creating','editing','ready','submitting','submitted','published'
 )),
 editor_url TEXT NOT NULL DEFAULT '',
 public_url TEXT NOT NULL DEFAULT '',
 submitted INTEGER,
 published INTEGER,
 updated INTEGER NOT NULL
);
