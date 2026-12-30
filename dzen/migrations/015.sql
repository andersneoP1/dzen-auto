-- Исходная версия отклонённого текста остаётся только в рабочей БД.
ALTER TABLE checks ADD COLUMN reviewed_draft TEXT
 CHECK(reviewed_draft IS NULL OR json_valid(reviewed_draft));
