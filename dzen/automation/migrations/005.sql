-- Пауза Telegram общая для уже поставленных и новых уведомлений.
ALTER TABLE control ADD COLUMN telegram_after INTEGER NOT NULL DEFAULT 0;
ALTER TABLE notifications ADD COLUMN retired INTEGER;
