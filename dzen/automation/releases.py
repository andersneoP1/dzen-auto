"""Календарь выпусков и сверка. Автопостинга в Студию нет."""

import re
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection, Row

from ..config import Settings
from ..publishing import Publisher, Receipt
from ..queue import MOSCOW, Blocked
from ..studio import DzenPublisher, Mode
from ..studio.document import validate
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
    expect(row, expected, {"queued", "approved"} if due is not None else {"queued"})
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


def dispatch(
    db: Connection,
    cfg: Settings,
    aid: int,
    expected: int,
    *,
    test: bool = False,
    at: int | None = None,
) -> Row:
    row = get(db, aid)
    mode = "test" if test else "manual"
    if row["adapter"] == mode and row["state"] in PENDING | {"published", "simulated", "blocked"}:
        if not test and row["state"] == "handoff":
            # Повторный запрос выдачи сверяет все пять файлов с этой же версией.
            if control(db)["mode"] == "emergency":
                raise Blocked("Сначала снимите аварийную блокировку")
            check_approval(db, cfg, row)
            bundle(package(db, cfg, row), cfg.home, approved=True)
        return row
    expect(row, expected, {"queued"})
    now = seconds(at)
    if test and (not cfg.demo or row["due"] > now):
        raise Blocked("Тест доступен только в демо при наступлении срока")
    check_approval(db, cfg, row)
    current = package(db, cfg, row)
    if not test:
        # Отказ до начала передачи оставляет возможность исправить комплект в очереди.
        validate(current, cfg.home)
    when = max(row["due"], now)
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
        sending = transition(db, row, "sending", now, adapter=mode, due=when)
    publisher: Publisher
    if test:
        publisher = TestPublisher(db, row["approved_hash"], now)
    else:
        publisher = DzenPublisher(Mode.MANUAL, approved_hash=row["approved_hash"])
    try:
        receipt = publisher.publish(current, media_root=cfg.home, scheduled_at=local(when))
        return finish(db, sending, receipt, now)
    except Exception:
        with db:
            if get(db, aid)["revision"] == sending["revision"]:
                transition(db, sending, "uncertain", now, "Сверьте результат перед повтором")
        raise


def reconcile(
    db: Connection, cfg: Settings, aid: int, expected: int, *, at: int | None = None
) -> Row:
    """Только локальные эффекты. Никогда не повторяем внешнюю отправку."""
    row = get(db, aid)
    expect(row, expected, {"sending", "uncertain"})
    if control(db)["mode"] == "emergency":
        raise Blocked("Сначала снимите аварийную блокировку")
    check_approval(db, cfg, row)
    now = seconds(at)
    current = package(db, cfg, row)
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
    if cfg.demo or row["demo"] or row["adapter"] != "manual" or not checked:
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
