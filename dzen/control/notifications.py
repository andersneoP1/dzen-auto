"""Короткие отчёты и очередь событий. Текст ответов провайдеров не пересылается."""

import json
from sqlite3 import Connection

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter

from ..analytics.reporting import digest, report, window
from ..automation.releases import local
from ..automation.settings import control, error, quota
from ..config import Settings
from .views import STATUS, Screen, date, excerpt, segment


def report_screen(
    db: Connection, cfg: Settings, period: str, now: int, previous: bool = False
) -> Screen:
    key = f"{period}:{int(previous)}"
    return Screen(
        digest(db, cfg, period, now, previous),
        [
            [
                (name, f"stats:{unit}:{int(previous)}")
                for name, unit in (("День", "day"), ("Неделя", "week"), ("Месяц", "month"))
            ],
            [
                (
                    "Текущий период" if previous else "Прошлый период",
                    f"stats:{period}:{int(not previous)}",
                )
            ],
            [("Рубрики и форматы", f"detail:{key}:groups:0"), ("Темы", f"detail:{key}:topics:0")],
            [("Качество", f"detail:{key}:quality:0"), ("Запросы", f"detail:{key}:models:0")],
        ],
    )


def detail_screen(
    db: Connection, cfg: Settings, period: str, now: int, previous: bool, group: str, index: int
) -> Screen:
    data = report(db, cfg, period, now, previous)
    start, end = window(period, now, previous)
    labels = {
        "groups": "Рубрики и форматы",
        "topics": "Темы",
        "quality": "Проверки качества",
        "models": "Запросы моделей",
    }
    lines = [labels[group], f"{local(start):%d.%m.%Y} — {local(end - 1):%d.%m.%Y} МСК"]
    if cfg.demo:
        lines.append("Учебные данные")

    def metric(row: dict, field: str) -> str:
        return "н/д" if row[field] is None else str(row[field])

    if group == "groups":
        for label, field in (("Рубрики", "by_category"), ("Форматы", "by_format")):
            lines.append("\n" + label)
            for name, total in data[field].items():
                lines.append(
                    f"{name} · создано {total['created']} · вышло {total['published']}\n"
                    f"Визиты {metric(total, 'visits')} · целевые {metric(total, 'conversions')} · заявки {metric(total, 'leads')}"
                )
            if not data[field]:
                lines.append("Нет материалов за период")
    if group == "topics":
        lines.append("Доля целевых визитов рассчитана по совпадающим дням наблюдения.")
        for row in data["topics"]:
            value = row["conversion_rate"]
            pct = "н/д" if value is None else f"{value:.1%}".replace(".", ",")
            lines.append(f"\n№{row['id']} · {excerpt(row['topic'], 94)}")
            lines.append(
                f"Визиты {metric(row, 'visits')} · целевые {metric(row, 'conversions')} ({pct}) · заявки {metric(row, 'leads')}"
            )
        if not data["topics"]:
            lines.append("Нет материалов за период")
    if group == "quality":
        for label, field in (
            ("Первичная проверка", "checks"),
            ("Версии автора", "edition_reviews"),
        ):
            quality = data["quality"][field]
            lines.append(
                f"\n{label}\nПринято {quality['approved']} · возвращено {quality['returned']}"
            )
            lines.extend(
                f"{count} × {excerpt(reason, 130)}" for reason, count in quality["reasons"].items()
            )
        lines.append(f"\nОтклонено автором {sum(data['quality']['author_rejections'].values())}")
    if group == "models":
        for row in data["requests"]:
            source = f" · {row['scope']}" if row["scope"] else ""
            if row["mock"]:
                source += " · тест"
            if row["reported_model"]:
                source += " → " + row["reported_model"]
            if row["reason"]:
                source += " · " + row["reason"]
            source += " · " + row["purpose"]
            lines.append(
                f"\n{row['provider']} · {row['model']}{source}\n"
                f"{row['task']} · {row['outcome']} · запросов {row['calls']} · токенов по ответам {row['tokens']}"
            )
        if not data["requests"]:
            lines.append("Запросов за период нет")
    key = f"{period}:{int(previous)}"
    return segment("\n".join(lines), index, f"detail:{key}:{group}", f"stats:{key}")


def pause_telegram(db: Connection, now: int, retry_after: int) -> None:
    """Retry-After действует и на события, появившиеся после ответа 429."""
    with db:
        db.execute(
            "UPDATE control SET telegram_after=max(telegram_after,?) WHERE id=1",
            (now + max(1, retry_after),),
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
    # При длинной паузе Telegram лимит нередко успевает восстановиться.
    active = {}
    for q in quota(db, cfg, now):
        key = f"quota:{q['provider']}:{day.date()}"
        if q["enabled"] and (not q["left"] or not q["left_minute"] or q["pause"]):
            extra = (
                "Пауза до " + date(q["pause"]) + " МСК"
                if q["pause"]
                else ("Лимит за 24 часа исчерпан" if not q["left"] else "Минутный лимит исчерпан")
            )
            active[key] = f"{q['provider']} · {extra}"
    with db:
        db.executemany(
            """INSERT INTO notifications(event,body,created,due) VALUES(?,?,?,?)
               ON CONFLICT(event) DO UPDATE SET body=excluded.body,retired=NULL
               WHERE state='ready' AND (body!=excluded.body OR retired IS NOT NULL)""",
            [(key, body, now, now) for key, body in active.items()],
        )
        db.execute(
            """UPDATE notifications SET retired=? WHERE state='ready' AND retired IS NULL
               AND event LIKE 'quota:%' AND event NOT IN (SELECT value FROM json_each(?))""",
            (now, json.dumps(list(active))),
        )
    if db.execute("SELECT 1 FROM usage WHERE outcome='budget_violation'").fetchone():
        notify(
            db,
            "cost",
            "Запросы остановлены. Провайдер сообщил о ненулевой стоимости. Проверьте тариф.",
            now,
        )
    for row in db.execute("""SELECT * FROM jobs WHERE state IN ('failed','waiting')
                   AND error IS NOT NULL AND error!='Interval' AND NOT EXISTS (SELECT 1 FROM notifications n WHERE n.event='job:'||jobs.id||':'||jobs.error) ORDER BY id DESC LIMIT 10""").fetchall():
        notify(
            db,
            f"job:{row['id']}:{row['error']}",
            f"Задание №{row['id']} · {STATUS[row['state']]}\n{row['error']}",
            now,
        )
    for row in db.execute(
        """SELECT * FROM publications WHERE demo=? AND
                        (state IN ('uncertain','changes','reviewed','handoff') OR
                        (state IN ('queued','scheduled','processing','studio_draft') AND due<=?))
                        AND NOT EXISTS (SELECT 1 FROM notifications n
                            WHERE n.event='release:'||publications.article_id||':'||publications.revision)
                        ORDER BY updated DESC LIMIT 15""",
        (cfg.demo, now),
    ).fetchall():
        notify(
            db,
            f"release:{row['article_id']}:{row['revision']}",
            f"Статья №{row['article_id']} · {STATUS[row['state']]}\nОткройте раздел «Публикации».",
            now,
        )
    for row in db.execute(
        """SELECT * FROM control_errors WHERE created>? AND NOT EXISTS
          (SELECT 1 FROM notifications n WHERE n.event='error:'||control_errors.id)
          ORDER BY id DESC LIMIT 5""",
        (now - 86400,),
    ).fetchall():
        notify(db, f"error:{row['id']}", f"Ошибка · {row['component']} · {row['error']}", now)


async def deliver(db: Connection, bot: Bot, owner: int, now: int) -> bool:
    """Сетевой вызов вне транзакции. Не повторяем отправку после падения с неизвестным исходом."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        opts = control(db)
        if opts["telegram_after"] > now:
            return False
        # После паузы старые карточки, снятые задания и выключенные отчёты не рассылаем.
        db.execute(
            """UPDATE notifications SET retired=? WHERE state='ready' AND retired IS NULL AND (
            (event LIKE 'report:%' AND ?=0) OR
            (event LIKE 'release:%' AND NOT EXISTS (
              SELECT 1 FROM publications WHERE event='release:'||article_id||':'||revision)) OR
            (event LIKE 'job:%' AND NOT EXISTS (
              SELECT 1 FROM jobs WHERE state IN ('failed','waiting') AND event='job:'||id||':'||error))
            )""",
            (now, opts["reports"]),
        )
        item = db.execute(
            """UPDATE notifications SET state='sending',attempts=attempts+1
            WHERE event=(SELECT event FROM notifications WHERE state='ready' AND retired IS NULL AND due<=?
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
            pause_telegram(db, now, wait)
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
