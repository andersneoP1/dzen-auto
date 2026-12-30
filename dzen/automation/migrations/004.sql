-- Сохраняем автора каждой редакции, в том числе после правки человеком.
ALTER TABLE editions ADD COLUMN writer TEXT NOT NULL DEFAULT '';
ALTER TABLE editions ADD COLUMN writer_model TEXT NOT NULL DEFAULT '';
ALTER TABLE editions ADD COLUMN rewrite_revision INTEGER;
UPDATE editions SET
 writer=coalesce((SELECT author FROM articles WHERE id=editions.article_id),''),
 writer_model=coalesce((SELECT model FROM articles WHERE id=editions.article_id),'');
CREATE TABLE rewrite_requests (
 article_id INTEGER NOT NULL,
 revision INTEGER NOT NULL,
 note TEXT NOT NULL CHECK(length(note) BETWEEN 3 AND 500),
 PRIMARY KEY(article_id,revision),
 FOREIGN KEY(article_id,revision) REFERENCES publication_events(article_id,revision)
);
