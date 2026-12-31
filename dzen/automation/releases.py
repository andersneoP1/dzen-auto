"""Календарь ручных передач и реальных публикаций с подтверждением результата."""

import re
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection, Row

from ..config import Settings
from ..publishing import Publisher, Receipt
from ..queue import MOSCOW, Blocked
from ..studio import DzenPublisher, Mode
from ..studio.document import validate
from ..studio.live import LiveOptions, LivePublisher
from .adapters import TestPublisher, bundle
from .editions import expect, get, package, seconds, transition, verify_review
from .settings import control, effective

PENDING = {"handoff", "scheduled", "studio_draft", "processing"}
YEAR = 365 * 86400


def local(timestamp: int) -> datetime:
    return datetime.fromtimestamp(timestamp, MOSCOW)


def parse_date(value: str) -> int:
    try:
        dt = datetime.fromisoformat(value.strip())
        if not dt.tzinfo:
            dt = dt.replace(tzinfo=MOSCOW)
        if not 2000 <= dt.year <= 2100:
            raise ValueError
        return int(dt.timestamp())
    except (ValueError, OSError, OverflowError):
        raise Blocked("Используйте ГГГГ-ММ-ДД ЧЧ:ММ по Москве") from None


def parse_target(value: str, now: int) -> int:
    """Ближайшая передача. Фактическое время выхода всегда вводят явно."""
    return now if value.strip().casefold() in {"now", "сейчас"} else parse_date(value)


def calendar(db: Connection, start: int, end: int) -> list[Row]:
    return db.execute(
        """SELECT p.*,coalesce(p.published,p.due) moment,json_extract(e.draft,'$.title') title
        FROM publications p JOIN editions e ON e.article_id=p.article_id AND e.version=p.version
        WHERE coalesce(p.published,p.due)>=? AND coalesce(p.published,p.due)<?
        ORDER BY moment,p.article_id""",
        (start, end),
    ).fetchall()


def conflict(db: Connection, cfg: Settings, aid: int, moment: int) -> str:
    """Соседи по обе стороны новой даты. Подтверждённое время заменяет план."""
    cfg = effective(db, cfg)
    day = local(moment).date()
    count = 0
    for other in db.execute(
        """SELECT coalesce(published,due) stamp FROM publications
        WHERE article_id!=? AND demo=? AND state IN ('queued','sending','uncertain',
        'handoff','studio_draft','scheduled','processing','published','simulated')""",
        (aid, cfg.demo),
    ):
        stamp = other[0]
        if stamp is None:
            continue
        if abs(moment - stamp) < cfg.publication_interval:
            return "Нарушен минимальный интервал между выпусками"
        count += local(stamp).date() == day
    return "Исчерпан дневной лимит выпусков по Москве" if count >= cfg.publication_daily else ""


def validate_time(db: Connection, cfg: Settings, aid: int, moment: int, now: int) -> None:
    if not now <= moment <= now + YEAR:
        raise Blocked("Назначьте время от текущего момента до года вперёд")
    if problem := conflict(db, cfg, aid, moment):
        raise Blocked(problem)


def check_approval(db: Connection, cfg: Settings, row: Row) -> None:
    verify_review(db, cfg, row)
    if not row["author_note"] or package(db, cfg, row).fingerprint != row["approved_hash"]:
        raise Blocked("Нужно согласование именно этой версии")


def schedule_release(
    db: Connection,
    cfg: Settings,
    aid: int,
    expected: int,
    due: int | None,
    *,
    at: int | None = None,
) -> Row:
    now = seconds(at)
    row = get(db, aid)
    states = {"queued", "approved"} if due is not None else {"queued"}
    if due is not None and row["transport"] == "dzen":
        states.add("studio_draft")
    expect(row, expected, states)
    check_approval(db, cfg, row)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if due is None:
            return transition(db, row, "approved", now, "Снято с очереди", due=None)
        validate_time(db, cfg, aid, due, now)
        return transition(db, row, "queued", now, local(due).isoformat(), due=due)


def preview(db: Connection, cfg: Settings, aid: int) -> Path:
    return bundle(package(db, cfg, get(db, aid)), cfg.home) / "preview.html"


def finish(db: Connection, row: Row, receipt: Receipt, now: int) -> Row:
    if row["transport"] == "dzen":
        return finish_live(db, row, receipt, now)
    with db:
        if row["adapter"] == "manual" and receipt == Receipt("local:" + row["pub_key"], "draft"):
            return transition(db, row, "handoff", now, external_id=receipt.external_id)
        if (
            row["demo"]
            and row["adapter"] == "test"
            and receipt == Receipt("test:" + row["pub_key"], "published")
        ):
            recorded = db.execute(
                """SELECT delivered FROM test_receipts
                WHERE pub_key=? AND fingerprint=?""",
                (row["pub_key"], row["fingerprint"]),
            ).fetchone()
            if recorded:
                return transition(
                    db,
                    row,
                    "simulated",
                    now,
                    external_id=receipt.external_id,
                    published=recorded[0],
                    checked=now,
                )
        raise Blocked("Нужна сверка квитанции")


def finish_live(db: Connection, row: Row, receipt: Receipt, now: int) -> Row:
    operation = db.execute(
        "SELECT * FROM studio_operations WHERE pub_key=?", (row["pub_key"],)
    ).fetchone()
    if (
        row["demo"]
        or row["adapter"] != "manual"
        or not operation
        or operation["fingerprint"] != row["fingerprint"]
        or operation["editor_url"] != receipt.external_id
    ):
        raise Blocked("Квитанция Студии не соответствует согласованному выпуску")
    values = {"external_id": receipt.external_id, "checked": now}
    state = receipt.state
    if state == "published":
        if (
            operation["phase"] != "published"
            or not receipt.published_at
            or receipt.url != operation["public_url"]
            or receipt.published_at != operation["published"]
        ):
            raise Blocked("Нет подтверждённых публичных данных статьи")
        values |= {"url": studio_url(receipt.url), "published": receipt.published_at}
    elif state == "processing" and operation["phase"] == "submitted":
        if not receipt.url or receipt.url != operation["public_url"]:
            raise Blocked("Нет ссылки для последующей сверки")
        values["url"] = studio_url(receipt.url)
    elif state == "draft" and operation["phase"] == "ready":
        state = "studio_draft"
    else:
        raise Blocked("Неизвестный результат реальной отправки")
    with db:
        return transition(db, row, state, now, "Сверено браузерным адаптером Студии", **values)


def live_publisher(db: Connection, cfg: Settings, row: Row) -> LivePublisher:
    def fresh_approval() -> None:
        current = get(db, row["article_id"])
        if current["revision"] != row["revision"] or control(db)["mode"] == "emergency":
            raise Blocked("Карточка изменилась или действует аварийный стоп")
        check_approval(db, cfg, current)

    return LivePublisher(db, LiveOptions.configured(cfg), row["approved_hash"], fresh_approval)


def dispatch(
    db: Connection,
    cfg: Settings,
    aid: int,
    expected: int,
    *,
    test: bool = False,
    live: bool = False,
    draft_only: bool = False,
    at: int | None = None,
) -> Row:
    row = get(db, aid)
    mode = "test" if test else "manual"
    transport = "dzen" if live else "local"
    if live and test or draft_only and not live:
        raise Blocked("Несовместимые режимы отправки")
    if live:
        LiveOptions.configured(cfg)
    if row["transport"] != transport and row["state"] not in {"queued", "approved"}:
        raise Blocked("У выпуска уже выбран другой способ доставки")
    if row["adapter"] == mode and row["state"] in PENDING | {"published", "simulated", "blocked"}:
        if not test and row["state"] == "handoff":
            # Повторный запрос выдачи сверяет все пять файлов с этой же версией.
            if control(db)["mode"] == "emergency":
                raise Blocked("Сначала снимите аварийную блокировку")
            check_approval(db, cfg, row)
            bundle(package(db, cfg, row), cfg.home, approved=True)
        return row
    states = {"queued", "approved"} if draft_only else {"queued"}
    expect(row, expected, states)
    now = seconds(at)
    if test and (not cfg.demo or row["due"] > now):
        raise Blocked("Тест доступен только в демо при наступлении срока")
    check_approval(db, cfg, row)
    current = package(db, cfg, row)
    if not test:
        # Отказ до начала передачи оставляет возможность исправить комплект в очереди.
        validate(current, cfg.home)
    when = max(row["due"] or now, now)
    if live and not draft_only and row["due"] > now:
        raise Blocked("Срок ещё не наступил. Очередь выполнит публикацию в назначенное время")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if control(db)["mode"] == "emergency":
            raise Blocked("Сначала снимите аварийную блокировку")
        validate_time(db, cfg, aid, when, now)
        if db.execute(
            """SELECT 1 FROM publications WHERE article_id!=? AND demo=?
                     AND (state IN ('sending','uncertain') OR
                      (state IN ('handoff','studio_draft','scheduled','processing') AND due<=?))""",
            (aid, cfg.demo, now),
        ).fetchone():
            raise Blocked("Сверьте предыдущий выпуск со Студией")
        sending = transition(db, row, "sending", now, adapter=mode, due=when, transport=transport)
    publisher: Publisher
    if live:
        publisher = live_publisher(db, cfg, sending)
    elif test:
        publisher = TestPublisher(db, row["approved_hash"], now)
    else:
        publisher = DzenPublisher(Mode.MANUAL, approved_hash=row["approved_hash"])
    try:
        if live:
            receipt = publisher.publish(
                current, media_root=cfg.home, scheduled_at=None, draft_only=draft_only
            )
        else:
            receipt = publisher.publish(current, media_root=cfg.home, scheduled_at=local(when))
        return finish(db, sending, receipt, seconds() if live else now)
    except Exception:
        with db:
            if get(db, aid)["revision"] == sending["revision"]:
                transition(db, sending, "uncertain", now, "Сверьте результат перед повтором")
        raise


def reconcile(
    db: Connection, cfg: Settings, aid: int, expected: int, *, at: int | None = None
) -> Row:
    """Сверка результата. Реальный адаптер читает Студию и никогда не повторяет submit."""
    row = get(db, aid)
    states = {"sending", "uncertain"}
    if row["transport"] == "dzen":
        states |= {"processing", "studio_draft"}
    expect(row, expected, states)
    if control(db)["mode"] == "emergency":
        raise Blocked("Сначала снимите аварийную блокировку")
    check_approval(db, cfg, row)
    now = seconds(at)
    current = package(db, cfg, row)
    if row["transport"] == "dzen":
        receipt = live_publisher(db, cfg, row).lookup(current, media_root=cfg.home)
        return finish(db, row, receipt, seconds())
    if row["adapter"] == "test" and cfg.demo:
        if not db.execute(
            "SELECT 1 FROM test_receipts WHERE pub_key=?", (row["pub_key"],)
        ).fetchone():
            with db:
                return transition(
                    db, row, "queued", now, "В тестовом журнале нет операции", adapter="test"
                )
        receipt = TestPublisher(db, row["approved_hash"]).lookup(current)
    elif row["adapter"] == "manual":
        receipt = DzenPublisher(Mode.MANUAL, approved_hash=row["approved_hash"]).publish(
            current, media_root=cfg.home, scheduled_at=local(row["due"]) if row["due"] else None
        )
    else:
        raise Blocked("Неизвестный адаптер. Нужна ручная сверка")
    return finish(db, row, receipt, now)


def request_recovery(db: Connection, cfg: Settings, aid: int, expected: int) -> Row:
    """Telegram запрашивает сверку у фонового процесса, не открывая sync Playwright в asyncio."""
    row = get(db, aid)
    expect(row, expected, {"sending", "uncertain", "processing", "studio_draft"})
    if row["transport"] != "dzen" or control(db)["mode"] == "emergency":
        raise Blocked("Сверка браузером сейчас недоступна")
    LiveOptions.configured(cfg)
    with db:
        if not db.execute(
            "UPDATE studio_operations SET updated=0 WHERE pub_key=? AND editor_url!=''",
            (row["pub_key"],),
        ).rowcount:
            raise Blocked("Нет адреса черновика. Используйте attach-draft на рабочем ПК")
    return row


def studio_url(value: str) -> str:
    match = re.fullmatch(
        r"https://(?:www\.)?dzen\.ru/a/([A-Za-z0-9_-]{6,128})/?(?:\?[^#\s]*)?(?:#[^\s]*)?",
        value.strip(),
    )
    if not match:
        raise Blocked("Скопируйте публичную ссылку вида https://dzen.ru/a/…")
    return "https://dzen.ru/a/" + match[1]


def verify_studio(
    db: Connection,
    cfg: Settings,
    aid: int,
    expected: int,
    state: str,
    *,
    checked: bool,
    url: str = "",
    moment: int | None = None,
    at: int | None = None,
) -> Row:
    """Автор сверил карточку Студии и саму статью. URL не является доказательством."""
    row = get(db, aid)
    now = seconds(at)
    if (
        cfg.demo
        or row["demo"]
        or row["adapter"] != "manual"
        or row["transport"] != "local"
        or not checked
    ):
        raise Blocked("Нужна явная сверка автором в рабочей Студии")
    if state == "published" and row["state"] == "published" and studio_url(url) == row["url"]:
        return row
    expect(row, expected, PENDING | {"blocked"})
    if state not in {"studio_draft", "scheduled", "processing", "blocked", "published"}:
        raise Blocked("Неизвестный статус Студии")
    with db:
        db.execute("BEGIN IMMEDIATE")
        detail = "Сверено автором в Студии"
        if state == "published":
            # Студия и пульт показывают точность до минуты.
            if moment is None or moment > now or moment // 60 < article_created(db, aid) // 60:
                raise Blocked("Нужно фактическое время выхода статьи")
            link = studio_url(url)
            if db.execute("SELECT 1 FROM publications WHERE url=?", (link,)).fetchone():
                raise Blocked("Этот URL уже закреплён за другим выпуском")
            problem = conflict(db, cfg, aid, moment)
            if problem:
                detail += ". Фактическое отклонение. " + problem
            return transition(db, row, state, now, detail, checked=now, published=moment, url=link)
        if state == "scheduled":
            if moment is None or moment < now + 3600:
                raise Blocked("Для нового отложенного выпуска Студии нужен минимум час")
            validate_time(db, cfg, aid, moment, now)
            return transition(db, row, state, now, detail, checked=now, due=moment)
        return transition(
            db,
            row,
            state,
            now,
            detail,
            checked=now,
            due=None if state == "blocked" else row["due"] or now,
        )


def article_created(db: Connection, aid: int) -> int:
    return db.execute("SELECT created FROM articles WHERE id=?", (aid,)).fetchone()[0]
