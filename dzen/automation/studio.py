"""Проверка конкретной редакции. Задание никогда не даёт разрешения на выпуск."""

import json
from sqlite3 import Connection, Row

from ..config import Settings
from ..publishing import Receipt
from ..queue import Blocked, enqueue, work
from ..studio import DzenPublisher, Mode
from ..studio.document import schedule_text
from ..studio.publisher import draft_folder, permitted, relative_draft
from . import editions as ed
from . import releases as rel
from .settings import control

JOB = "studio_check"
CHECKABLE = {"reviewed", "approved", "queued", "handoff"}
LOCAL = {Mode.DRY_RUN, Mode.DRAFT}


def current(db: Connection, cfg: Settings, aid: int, revision: int) -> Row:
    row = ed.get(db, aid)
    ed.expect(row, revision, CHECKABLE)
    if row["demo"] != cfg.demo:
        raise Blocked("Проверьте режим выпуска")
    if control(db)["mode"] == "emergency":
        raise Blocked("Сначала снимите аварийную блокировку")
    return row


def checks(db: Connection, aid: int, revision: int) -> list[Row]:
    return db.execute(
        """SELECT id, state, due, error, json_extract(payload,'$.mode') mode,
                  json_extract(payload,'$.fingerprint') fingerprint
           FROM jobs WHERE kind=? AND json_extract(payload,'$.id')=?
           AND json_extract(payload,'$.revision')=? ORDER BY id DESC""",
        (JOB, aid, revision),
    ).fetchall()


def saved_preview(cfg: Settings, row: Row, job: Row) -> str | None:
    """В личный пульт выводим только относительный путь к проверенной редакции."""
    if (
        job["mode"] != Mode.DRAFT
        or job["state"] != "done"
        or job["fingerprint"] != row["fingerprint"]
    ):
        return None
    relative = relative_draft(row["pub_key"], row["fingerprint"]) / "preview.html"
    root = cfg.home.resolve()
    path = root / relative
    if relative.anchor or ".." in relative.parts or path.resolve() != path or not path.is_file():
        return None
    return relative.as_posix()


def check_time(db: Connection, cfg: Settings, aid: int, when: int | None, start: int) -> None:
    if when is not None:
        schedule_text(rel.local(when), start)
        rel.validate_time(db, cfg, aid, when, start)


def plan(
    db: Connection,
    cfg: Settings,
    aid: int,
    revision: int,
    mode: Mode,
    *,
    local_editor: bool,
    due: int,
    now: int,
    simulate_at: int | None = None,
) -> Row:
    permitted(mode, local_editor=local_editor)
    if mode not in LOCAL or not now <= due <= now + rel.YEAR:
        raise Blocked("Назначьте локальную проверку от текущего момента до года вперёд")
    row = current(db, cfg, aid, revision)
    check_time(db, cfg, aid, simulate_at, due)
    key = f"studio:{aid}:{revision}:{mode.value}"
    payload = {
        "id": aid,
        "revision": revision,
        "fingerprint": row["fingerprint"],
        "demo": cfg.demo,
        "mode": mode.value,
        "local_editor": local_editor,
        "simulate_at": simulate_at,
    }
    enqueue(db, JOB, key, payload, due)
    job = db.execute("SELECT * FROM jobs WHERE unique_key=? AND kind=?", (key, JOB)).fetchone()
    if not job or json.loads(job["payload"]) != payload:
        raise Blocked("Уже есть задание с другими параметрами. Сверьте очередь")
    return job


def run(
    db: Connection,
    cfg: Settings,
    aid: int,
    revision: int,
    mode: Mode,
    *,
    local_editor: bool,
    now: int,
    simulate_at: int | None = None,
) -> dict:
    permitted(mode, local_editor=local_editor)
    if mode == Mode.MANUAL:
        if simulate_at is not None:
            raise Blocked("Для ручного переноса используйте календарь выпуска")
        row = rel.dispatch(db, cfg, aid, revision, at=now)
        if row["state"] != "handoff":
            raise Blocked("Выпуск уже сверяли со Студией. Проверьте текущее состояние")
        return {
            "state": row["state"],
            "revision": row["revision"],
            "external_changes": False,
            "folder": str(cfg.home / "handoff" / str(aid) / row["fingerprint"]),
        }
    row = current(db, cfg, aid, revision)
    ed.verify_review(db, cfg, row)
    article = ed.package(db, cfg, row)
    if mode != Mode.DRAFT or not draft_folder(cfg.home, article).exists():
        check_time(db, cfg, aid, simulate_at, now)
    when = rel.local(simulate_at) if simulate_at is not None else None
    publisher = DzenPublisher(mode, local_editor=local_editor, now=now)
    receipt = publisher.publish(article, media_root=cfg.home, scheduled_at=when)
    # Правка или аварийная остановка во время долгой проверки аннулирует результат.
    latest = current(db, cfg, aid, revision)
    ed.verify_review(db, cfg, latest)
    if ed.package(db, cfg, latest).fingerprint != article.fingerprint:
        raise Blocked("Комплект изменился во время проверки")
    expected = (
        Receipt("dry-run:" + article.key, "dry_run")
        if mode == Mode.DRY_RUN
        else Receipt(f"mock:{article.key}:{article.fingerprint}", "local_draft")
    )
    if receipt != expected:
        raise Blocked("Неожиданный результат локальной проверки")
    return {
        "state": receipt.state,
        "revision": revision,
        "external_changes": False,
        "simulated_time": when.isoformat() if when else None,
        "preview": str(draft_folder(cfg.home, article) / "preview.html")
        if mode == Mode.DRAFT
        else None,
    }


def handle(db: Connection, cfg: Settings, data: dict, *, at: int | None = None) -> None:
    mode = Mode(data["mode"])
    if mode not in LOCAL or data["demo"] is not cfg.demo:
        raise Blocked("В очереди проверки возможен только локальный макет")
    row = current(db, cfg, data["id"], data["revision"])
    if row["fingerprint"] != data["fingerprint"]:
        raise Blocked("Изменилась редакция для проверки")
    run(
        db,
        cfg,
        data["id"],
        data["revision"],
        mode,
        local_editor=data["local_editor"],
        now=ed.seconds(at),
        simulate_at=data["simulate_at"],
    )


def work_one(db: Connection, cfg: Settings, *, at: int | None = None) -> str | None:
    """По явной команде можно проверить готовый материал и при паузе генерации."""
    if control(db)["mode"] == "emergency":
        raise Blocked("Сначала снимите аварийную блокировку")
    return work(db, lambda kind, data: handle(db, cfg, data, at=at), at, only_kind=JOB)
