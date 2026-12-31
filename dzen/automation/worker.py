"""Один шаг фоновой редакции. Для Telegram используется отдельное соединение SQLite."""

from sqlite3 import Connection

from ..config import Settings
from ..pipeline import produce
from ..queue import Blocked, Deferred, schedule, work
from . import editions as ed
from . import releases as rel
from . import studio
from .settings import control, effective, error


def recheck(db: Connection, cfg: Settings, now: int) -> bool:
    pending = db.execute(
        """SELECT p.article_id,p.revision,coalesce(w.attempts,0) attempts
        FROM publications p LEFT JOIN review_wait w ON p.article_id=w.article_id AND p.revision=w.revision
        WHERE p.state='review' AND p.demo=? AND coalesce(w.due,0)<=? ORDER BY updated LIMIT 1""",
        (cfg.demo, now),
    ).fetchone()
    if not pending:
        return False
    aid, rev, tries = pending
    try:
        ed.review_copy(db, cfg, aid, rev, at=now)
    except Exception as exc:
        db.rollback()
        row = ed.get(db, aid)
        if row["revision"] != rev:
            return True
        temporary = isinstance(exc, Deferred) and exc.wait
        attempts = tries + int(not temporary)
        if isinstance(exc, Blocked) or attempts >= 3:
            with db:
                ed.transition(
                    db,
                    row,
                    "changes",
                    now,
                    "Проверьте рецензию и разрешения · " + type(exc).__name__,
                )
            error(db, "Рецензия", exc, now)
        else:
            due = exc.retry_at(now) if temporary else now + 60 * 2**tries
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO review_wait VALUES(?,?,?,?,?)",
                    (aid, rev, due, type(exc).__name__, attempts),
                )
            return True
    with db:
        db.execute("DELETE FROM review_wait WHERE article_id=? AND revision=?", (aid, rev))
    return True


def handle(db: Connection, cfg: Settings, kind: str, data: dict, *, at: int | None = None) -> None:
    if control(db)["mode"] != "running":
        raise Deferred("Обработка остановлена", delay=60)
    if kind == studio.JOB:
        studio.handle(db, cfg, data, at=at)
    elif kind == "produce" and not cfg.demo:
        produce(db, cfg, data["slot"])
    elif kind == "check":
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise Blocked("Ошибка БД")
    else:
        raise Blocked("Нет обработчика")


def resume_local(db: Connection, cfg: Settings, now: int) -> bool:
    """После аварии сверяем результат, не повторяя нажатие публикации."""
    row = db.execute(
        """SELECT article_id,revision FROM publications p WHERE demo=? AND (
          (transport='local' AND state='sending' AND updated<=?) OR
          (? AND transport='dzen' AND
            (state IN ('sending','uncertain','processing') OR (state='studio_draft' AND
              EXISTS(SELECT 1 FROM studio_operations s WHERE s.pub_key=p.pub_key AND s.updated=0))) AND
            EXISTS(SELECT 1 FROM studio_operations s WHERE s.pub_key=p.pub_key
                   AND s.editor_url!='' AND s.updated<=?))) ORDER BY updated LIMIT 1""",
        (cfg.demo, now - 120, cfg.dzen_publish_enabled, now - 300),
    ).fetchone()
    if not row:
        return False
    aid, rev = row
    try:
        rel.reconcile(db, cfg, aid, rev, at=now)
    except Exception as exc:
        db.rollback()
        with db:
            db.execute("BEGIN IMMEDIATE")
            current = ed.get(db, aid)
            if current["revision"] != rev:
                return True
            ed.transition(db, current, "uncertain", now, "Нужна сверка каталога или квитанции")
        error(db, "Сверка передачи", exc, now)
    return True


def step(db: Connection, base: Settings, *, at: int | None = None) -> str:
    now = ed.seconds(at)
    cfg = effective(db, base)
    if control(db)["mode"] != "running":
        return "paused"
    with db:
        db.execute("""DELETE FROM review_wait WHERE NOT EXISTS (
          SELECT 1 FROM publications p WHERE p.article_id=review_wait.article_id
          AND p.state='review' AND p.revision=review_wait.revision)""")
    if resume_local(db, cfg, now):
        return "recovery"
    if recheck(db, cfg, now):
        return "review"
    for row in db.execute(
        """SELECT article_id,revision,adapter FROM publications WHERE state='queued'
            AND due<=? AND demo=? ORDER BY due,article_id LIMIT 5""",
        (now, cfg.demo),
    ).fetchall():
        if control(db)["mode"] != "running":
            return "paused"
        try:
            rel.dispatch(
                db,
                cfg,
                row["article_id"],
                row["revision"],
                test=row["adapter"] == "test",
                live=cfg.dzen_publish_enabled and not cfg.demo and row["adapter"] != "test",
                at=now,
            )
            return (
                "publication" if ed.get(db, row["article_id"])["transport"] == "dzen" else "handoff"
            )
        except Exception as exc:
            # До разрешения конфликта материал остаётся в календаре. Напоминание идёт автору.
            if cfg.dzen_publish_enabled and not cfg.demo:
                error(db, "Выпуск", exc, now)
            elif not isinstance(exc, Blocked):
                raise
            continue
    # Наступивший срок согласованной передачи важнее дополнительного запуска Chromium.
    if db.execute(
        """SELECT 1 FROM jobs WHERE kind=? AND
           ((state IN ('ready','waiting') AND due<=?) OR (state='running' AND lease<=?))""",
        (studio.JOB, now, now),
    ).fetchone():
        result = work(
            db,
            lambda kind, data: handle(db, cfg, kind, data, at=at),
            at,
            only_kind=studio.JOB,
        )
        if result:
            return result
    if cfg.demo:
        return "idle"
    schedule(db, cfg.daily, rel.local(now))
    result = work(
        db,
        lambda kind, data: handle(db, cfg, kind, data, at=at),
        at,
        interval=cfg.interval,
        daily=cfg.daily,
    )
    # Отдельный проход восстанавливает передачу, даже если процесс завершился сразу после export.
    for row in db.execute(
        """SELECT a.id FROM articles a JOIN topics t ON t.id=a.topic_id
        LEFT JOIN publications p ON a.id=p.article_id
        WHERE a.state='accepted' AND a.demo=? AND p.article_id IS NULL
          AND t.slot NOT LIKE 'task-007.2-%'
          AND EXISTS (SELECT 1 FROM jobs j WHERE j.kind='produce' AND j.state='done'
                      AND json_extract(j.payload,'$.slot')=t.slot)
          AND (SELECT count(*) FROM assets WHERE article_id=a.id)=2 ORDER BY a.id""",
        (cfg.demo,),
    ).fetchall():
        if control(db)["mode"] != "running":
            break
        try:
            ed.prepare(db, cfg, row[0], at=ed.seconds(at))
        except Blocked as exc:
            error(db, "Передача", exc, now)
    return result or "idle"
