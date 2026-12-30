-- Прежний daily остаётся лимитом подготовки. Выпуск управляется независимо.
ALTER TABLE control ADD COLUMN publication_daily INTEGER CHECK(publication_daily IN (1,2,3));
ALTER TABLE control ADD COLUMN preparation_interval INTEGER CHECK(preparation_interval BETWEEN 60 AND 86400);
ALTER TABLE control ADD COLUMN publication_interval INTEGER CHECK(publication_interval BETWEEN 60 AND 86400);
