"""Короткие отчёты и очередь событий. Текст ответов провайдеров не пересылается."""

from datetime import timedelta
from sqlite3 import Connection

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter

from ..automation.releases import local
from ..automation.settings import control, error, quota
from ..config import Settings
from .views import STATUS, Screen, date


def window(period: str, now: int, previous: bool = False) -> tuple[int, int]:
    start = local(now).replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "week":
        start -= timedelta(days=start.weekday())
    elif period == "month":
        start = start.replace(day=1)
    elif period != "day":
        raise ValueError("Период")
    end = now + 1
    if previous:
        end = int(start.timestamp())
        if period == "month":
            start = (start - timedelta(days=1)).replace(day=1)
        else:
            start -= timedelta(days=7 if period == "week" else 1)
    return int(start.timestamp()), end


def digest(db: Connection, cfg: Settings, period: str, now: int, previous: bool = False) -> str:
    start, end = window(period, now, previous)
    a = db.execute(
        """SELECT count(*),count(*) FILTER(WHERE state='accepted'),
             count(*) FILTER(WHERE state='rejected') FROM articles WHERE demo=? AND created>=? AND created<?""",
        (cfg.demo, start, end),
    ).fetchone()
    live = db.execute(
        """SELECT count(*) FROM publications WHERE demo=0 AND state='published'
                  AND published>=? AND published<?""",
        (start, end),
    ).fetchone()[0]
    requests = db.execute(
        "SELECT count(*) FROM usage WHERE started>=? AND started<?", (start, end)
    ).fetchone()[0]
    label = {"day": "День", "week": "Неделя", "month": "Месяц"}[period]
    return (
        f"{label} · {date(start)} — {date(end - 1)} МСК\n"
        f"Создано статей {a[0]} · из них принято {a[1]}, отклонено {a[2]}\n"
        f"Опубликовано в Дзене {live}\nПопыток запросов {requests}"
    )


def report_screen(db: Connection, cfg: Settings, period: str, now: int) -> Screen:
    return Screen(
        digest(db, cfg, period, now),
        [[("День", "stats:day"), ("Неделя", "stats:week"), ("Месяц", "stats:month")]],
    )


def notify(db: Connection, key: str, body: str, now: int) -> None:
    with db:
        db.execute(
            """INSERT INTO notifications(event,body,created,due) VALUES(?,?,?,?)
                 ON CONFLICT(event) DO NOTHING""",
            (key, body, now, now),
        )


def collect(db: Connection, cfg: Settings, now: int) -> None:
    day = local(now)
    if day.hour >= 9 and control(db)["reports"]:
        periods = ["day"]
        if day.weekday() == 0:
            periods.append("week")
        if day.day == 1:
            periods.append("month")
        for period in periods:
            key = f"report:{period}:{day.date()}"
            if not db.execute("SELECT 1 FROM notifications WHERE event=?", (key,)).fetchone():
                notify(db, key, digest(db, cfg, period, now, True), now)
    for q in quota(db, cfg, now):
        if q["enabled"] and (not q["left"] or not q["left_minute"] or q["pause"]):
            extra = (
                "Пауза до " + date(q["pause"]) + " МСК"
                if q["pause"]
                else ("Лимит за 24 часа исчерпан" if not q["left"] else "Минутный лимит исчерпан")
            )
            notify(db, f"quota:{q['provider']}:{day.date()}", f"{q['provider']} · {extra}", now)
    if db.execute("SELECT 1 FROM usage WHERE outcome='budget_violation'").fetchone():
        notify(
            db,
            "cost",
            "Запросы остановлены. Провайдер сообщил о ненулевой стоимости. Проверьте тариф.",
            now,
        )
    for row in db.execute("""SELECT * FROM jobs WHERE state IN ('failed','waiting')
                   AND error IS NOT NULL AND error!='Interval' ORDER BY id DESC LIMIT 10""").fetchall():
        notify(
            db,
            f"job:{row['id']}:{row['error']}",
            f"Задание №{row['id']} · {STATUS[row['state']]}\n{row['error']}",
            now,
        )
    for row in db.execute(
        """SELECT * FROM publications WHERE
                        state IN ('uncertain','changes','reviewed','handoff') OR
                        (state IN ('queued','scheduled','processing') AND due<=?)
                        ORDER BY updated DESC LIMIT 15""",
        (now,),
    ).fetchall():
        notify(
            db,
            f"release:{row['article_id']}:{row['revision']}",
            f"Статья №{row['article_id']} · {STATUS[row['state']]}\nОткройте раздел «Публикации».",
            now,
        )
    for row in db.execute(
        "SELECT * FROM control_errors WHERE created>? ORDER BY id DESC LIMIT 5", (now - 86400,)
    ).fetchall():
        notify(db, f"error:{row['id']}", f"Ошибка · {row['component']} · {row['error']}", now)


async def deliver(db: Connection, bot: Bot, owner: int, now: int) -> bool:
    """Сетевой вызов вне транзакции. Не повторяем отправку после падения с неизвестным исходом."""
    with db:
        item = db.execute(
            """UPDATE notifications SET state='sending',attempts=attempts+1
            WHERE event=(SELECT event FROM notifications WHERE state='ready' AND due<=?
              ORDER BY (event='cost') DESC,due,created,event LIMIT 1) RETURNING *""",
            (now,),
        ).fetchone()
    if not item:
        return False
    state, due = "sent", now
    try:
        await bot.send_message(owner, item["body"], protect_content=True)
    except (TelegramNetworkError, TelegramRetryAfter, TimeoutError) as exc:
        wait = (
            exc.retry_after
            if isinstance(exc, TelegramRetryAfter)
            else 60 * 2 ** min(6, item["attempts"] - 1)
        )
        state = "failed" if item["attempts"] >= 5 else "ready"
        due = now + max(1, wait)
        if isinstance(exc, TelegramRetryAfter):
            with db:
                db.execute("UPDATE notifications SET due=max(?,due) WHERE state='ready'", (due,))
    except TelegramAPIError as exc:
        if not item["event"].startswith("error:"):
            error(db, "Telegram", exc, now)
        state = "failed"
    with db:
        db.execute(
            "UPDATE notifications SET state=?,due=?,sent=? WHERE event=?",
            (state, due, now if state == "sent" else None, item["event"]),
        )
    return state == "sent"
