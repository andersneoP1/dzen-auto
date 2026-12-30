-- Имя маршрута и фактическую модель учитываем раздельно.
-- Для старых попыток нельзя восстановить недостающие данные из итогового статуса.
ALTER TABLE usage ADD COLUMN reported_model TEXT;
ALTER TABLE usage ADD COLUMN reason TEXT NOT NULL DEFAULT '';
ALTER TABLE usage ADD COLUMN purpose TEXT NOT NULL DEFAULT 'legacy';
ALTER TABLE usage ADD COLUMN mock INTEGER NOT NULL DEFAULT 0 CHECK(mock IN (0,1));
