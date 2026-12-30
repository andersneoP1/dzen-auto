"""Захват и отложенное возобновление работы. В БД время хранится в секундах Unix."""

import json
import logging
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo("Europe/Moscow")
MAX_TRIES = 3
LEASE = 3600
GRACE = 3600
MIN_INTERVAL = 3 * 3600
Handler = Callable[[str, dict[str, Any]], None]


class Blocked(Exception):
    """Требуется исправление условий, повтор не поможет."""


class Deferred(Exception):
    """Ожидание внешнего условия не расходует попытки обработки."""

    wait = True

    def __init__(self, message: str = "", *, until: int = 0, delay: int = 300):
        super().__init__(message)
        self.until = until
        self.delay = delay

    def retry_at(self, now: int) -> int:
        return max(now + 1, self.until or now + self.delay)


class AwaitingImages(Deferred):
    """Второй импорт разбудит задание раньше планового опроса."""


def enqueue(
    db: sqlite3.Connection, kind: str, key: str, payload: dict[str, Any], due: int = 0
) -> bool:
    with db:
        return bool(
            db.execute(
                """INSERT INTO jobs(kind,unique_key,payload,due,scheduled,state)
            VALUES(?,?,?,?,?,'ready') ON CONFLICT(unique_key) DO NOTHING""",
                (
                    kind,
                    key,
                    json.dumps(payload, ensure_ascii=False),
                    due,
                    due if kind == "produce" else None,
                ),
            ).rowcount
        )


def retry(
    db: sqlite3.Connection, job_id: int, now: int, *, expected: tuple[int, int] | None = None
) -> None:
    """Возвращаем в работу тот же слот. Устаревший экран не сбрасывает новую ошибку."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT attempts,due FROM jobs WHERE id=? AND state='failed'", (job_id,)
        ).fetchone()
        if not row or (expected is not None and tuple(row) != expected):
            raise Blocked("Задание уже изменилось или не остановлено")
        # Новое окно старта только у просроченного задания без выбранной темы.
        db.execute(
            """UPDATE jobs SET state='ready',due=?,attempts=0,error=NULL,
               scheduled=CASE WHEN kind='produce' AND scheduled<=?
               AND NOT EXISTS (SELECT 1 FROM topics WHERE slot=json_extract(jobs.payload,'$.slot'))
               THEN ? ELSE scheduled END
               WHERE id=?""",
            (now, now - GRACE, now, job_id),
        )


def schedule(db: sqlite3.Connection, daily: int, at: datetime) -> int:
    local = at.astimezone(MOSCOW) if at.tzinfo else at.replace(tzinfo=MOSCOW)
    count = 0
    for slot, hour in enumerate((9, 14, 18)[:daily], 1):
        instant = local.replace(hour=hour, minute=0, second=0, microsecond=0)
        if (local - instant).total_seconds() >= GRACE:
            continue
        key = f"{local.date()}-{slot}"
        count += enqueue(db, "produce", key, {"slot": key}, int(instant.timestamp()))
    return count


def next_release(now: int, completed: list[int], daily: int, interval: int) -> int:
    """Общий расчёт для локальной очереди и будущей проверки подтверждённых публикаций."""
    if daily not in (2, 3) or interval <= 0:
        raise ValueError("Недопустимый лимит или интервал")
    midnight = datetime.fromtimestamp(now, MOSCOW).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    earliest = max(now, max(completed) + interval) if completed else now
    if sum(t >= midnight.timestamp() for t in completed) >= daily:
        earliest = max(earliest, int((midnight + timedelta(days=1)).timestamp()))
    return earliest


def _take_ready(db: sqlite3.Connection, now: int, only_kind: str | None) -> sqlite3.Row | None:
    return db.execute(
        """UPDATE jobs SET state='running',attempts=attempts+1,lease=?
       WHERE id=(SELECT id FROM jobs WHERE state IN ('ready','waiting') AND due<=?
       AND (? IS NULL OR kind=?)
       AND (kind!='produce' OR NOT EXISTS (
           SELECT 1 FROM jobs WHERE kind='produce' AND state='running'))
       ORDER BY due,id LIMIT 1) RETURNING *""",
        (now + LEASE, now, only_kind, only_kind),
    ).fetchone()


def claim(
    db: sqlite3.Connection,
    now: int,
    interval: int = MIN_INTERVAL,
    daily: int = 2,
    *,
    only_kind: str | None = None,
) -> sqlite3.Row | None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """UPDATE jobs SET state=CASE WHEN attempts>=? THEN 'failed' ELSE 'ready' END,
           error='Interrupted',lease=NULL WHERE state='running' AND lease<=?
           AND (? IS NULL OR kind=?)""",
            (MAX_TRIES, now, only_kind, only_kind),
        )
        if only_kind is not None and only_kind != "produce":
            # Локальная проверка не сдвигает и не захватывает задания подготовки.
            return _take_ready(db, now, only_kind)
        # Пропускаем только неначатые слоты. У сохранённой темы может идти доработка.
        db.execute(
            """UPDATE jobs SET state='skipped',error='MissedSlot'
               WHERE kind='produce' AND state IN ('ready','waiting') AND scheduled<=?
               AND NOT EXISTS (SELECT 1 FROM topics WHERE slot=json_extract(jobs.payload,'$.slot'))""",
            (now - GRACE,),
        )
        completed = [
            r[0]
            for r in db.execute("""SELECT completed FROM jobs
            WHERE kind='produce' AND completed IS NOT NULL ORDER BY completed DESC LIMIT 3""")
        ]
        earliest = next_release(now, completed, daily, interval)
        if earliest > now:
            db.execute(
                """UPDATE jobs SET state='waiting',error='Interval',due=?
               WHERE kind='produce' AND state IN ('ready','waiting') AND due<=?""",
                (earliest, now),
            )
        return _take_ready(db, now, only_kind)


def work(
    db: sqlite3.Connection,
    handler: Handler,
    now: int | None = None,
    *,
    interval: int = MIN_INTERVAL,
    daily: int = 2,
    only_kind: str | None = None,
) -> str | None:
    def clock() -> int:
        return int(time.time()) if now is None else now

    job = claim(db, clock(), interval, daily, only_kind=only_kind)
    if job is None:
        return None
    state, error, due = "done", None, job["due"]
    try:
        handler(job["kind"], json.loads(job["payload"]))
    except Exception as exc:
        db.rollback()
        error = type(exc).__name__
        if isinstance(exc, Deferred) and exc.wait:
            state, due = "waiting", exc.retry_at(clock())
        else:
            state = (
                "failed" if job["attempts"] >= MAX_TRIES or isinstance(exc, Blocked) else "ready"
            )
            due = clock() + 60 * 2 ** (job["attempts"] - 1)
    with db:
        changed = db.execute(
            """UPDATE jobs SET state=?,error=?,due=?,lease=NULL,
               completed=?, attempts=attempts-?
               WHERE id=? AND attempts=? AND lease=? AND state='running'""",
            (
                state,
                error,
                due,
                clock() if state == "done" else None,
                int(state == "waiting"),
                job["id"],
                job["attempts"],
                job["lease"],
            ),
        ).rowcount
    logging.info("job=%s state=%s error=%s", job["id"], state, error)
    return state if changed else "expired"
