"""Автор меняет только отдельную копию. Решения ядра и все версии неизменяемы."""

import hashlib
import json
import re
import time
from dataclasses import dataclass
from sqlite3 import Connection, Row

from ..config import Settings
from ..demo import SampleWriter
from ..editorial import STYLES, article, encode, prompt, sources, structured, valid_draft
from ..privacy import PRIVATE
from ..providers import TEXT_PROVIDERS, InvalidReply, Reply, Router, Writer
from ..publishing import PreparedArticle, assemble, compose
from ..quality import MAX_REVISIONS, evaluate, sources_hash
from ..queue import Blocked

EDITABLE = {"draft", "changes", "reviewed", "rejected", "approved", "queued"}
REVIEWABLE = {"draft", "changes", "reviewed", "rejected"}


def seconds(at: int | None = None) -> int:
    return int(time.time()) if at is None else at


def get(db: Connection, aid: int) -> Row:
    row = db.execute(
        """SELECT p.*,e.draft,e.target,e.fingerprint,e.writer,e.writer_model,
             r.note AS rewrite_note FROM publications p
           JOIN editions e ON e.article_id=p.article_id AND e.version=p.version
           LEFT JOIN rewrite_requests r ON r.article_id=p.article_id AND r.revision=p.revision
           WHERE p.article_id=?""",
        (aid,),
    ).fetchone()
    if not row:
        raise Blocked("Сначала подготовьте выпуск")
    return row


def expect(row: Row, revision: int, states: set[str]) -> None:
    if revision != row["revision"] or row["state"] not in states:
        raise Blocked("Состояние изменилось. Откройте свежую карточку")


def event(db: Connection, aid: int, detail: str = "") -> None:
    db.execute(
        """INSERT INTO publication_events(article_id,version,revision,state,at,detail)
        SELECT article_id,version,revision,state,updated,? FROM publications WHERE article_id=?""",
        (detail, aid),
    )


def transition(
    db: Connection, row: Row, state: str, now: int, detail: str = "", **values: int | str | None
) -> Row:
    """Вызывается внутри транзакции. Старый экран или запоздавший ответ не затирает решение."""
    if not set(values) <= {
        "version",
        "author_note",
        "approved_hash",
        "due",
        "adapter",
        "external_id",
        "url",
        "published",
        "checked",
        "base_hash",
    }:
        raise ValueError("Поле выпуска")
    updates = "".join(f",{name}=?" for name in values)
    aid = row["article_id"]
    if not db.execute(
        f"""UPDATE publications SET state=?,revision=revision+1,updated=?{updates}
            WHERE article_id=? AND revision=?""",
        (state, now, *values.values(), aid, row["revision"]),
    ).rowcount:
        raise Blocked("Версия изменилась во время операции")
    event(db, aid, detail)
    return get(db, aid)


def identity(base: PreparedArticle, source: Row, refs: list[dict]) -> str:
    # Целевая ссылка заморожена в конкретном выпуске. Новые настройки не меняют его молча.
    return hashlib.sha256(
        encode(
            [
                source["approved_hash"],
                source["model"],
                source["reviewer_model"],
                sources_hash(refs),
                base.category,
                base.key,
                base.created,
                [vars(img) for img in base.images],
            ]
        ).encode()
    ).hexdigest()


def named_model(name: str | None) -> str:
    """У бесплатного агрегатора может быть известно только имя маршрута."""
    model = (name or "").strip().casefold().removesuffix(":free").split("/")[-1]
    return "" if model in {"free", "auto", "unknown"} else model


def independent(author: str, model: str, reviewer: str, other: str, demo: bool) -> bool:
    if (
        not author
        or not reviewer
        or not model
        or not other
        or author.casefold() == reviewer.casefold()
    ):
        return False
    if demo:
        return True
    return (
        author in TEXT_PROVIDERS
        and reviewer in TEXT_PROVIDERS
        and bool(named_model(model))
        and bool(named_model(other))
        and named_model(model) != named_model(other)
    )


def clean_review(obj: dict) -> bool:
    return obj.get("approved") is True and obj.get("issues") == [] and obj.get("unsupported") == []


def verify_review(db: Connection, row: Row) -> None:
    """Повторно проверяем последнее решение и фактическую пару перед допуском и передачей."""
    aid = row["article_id"]
    last = db.execute(
        """SELECT provider,model,report FROM edition_reviews
                     WHERE article_id=? AND version=? ORDER BY id DESC LIMIT 1""",
        (aid, row["version"]),
    ).fetchone()
    if last:
        details = json.loads(last["report"])
        verdict = details.get("review") or {}
        reviewer, other = last["provider"], last["model"]
        if details.get("approved") is not True or details.get("errors") != []:
            raise Blocked("Проверка этой версии не пройдена")
    elif row["version"] == 1:
        source = article(db, aid)
        reviewer, other = source["reviewer"], source["reviewer_model"]
        verdict = json.loads(source["review"] or "{}")
    else:
        raise Blocked("Для этой версии не найдена рецензия")
    if not clean_review(verdict) or not independent(
        row["writer"], row["writer_model"], reviewer, other, bool(row["demo"])
    ):
        raise Blocked("Нужна рецензия другой подтверждённой модели и провайдера")


def store_version(
    db: Connection,
    package: PreparedArticle,
    number: int,
    draft: str,
    contributor: str,
    now: int,
    writer: str,
    model: str,
    rewrite_revision: int | None = None,
) -> None:
    db.execute(
        """INSERT INTO editions(article_id,version,draft,target,fingerprint,contributor,
           created,writer,writer_model,rewrite_revision) VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            package.article_id,
            number,
            draft,
            package.blocks[-1].url,
            package.fingerprint,
            contributor,
            now,
            writer,
            model,
            rewrite_revision,
        ),
    )


def prepare(db: Connection, cfg: Settings, aid: int, *, at: int | None = None) -> Row:
    base = assemble(db, cfg, aid)
    source = article(db, aid)
    refs = sources(db, source["topic_id"])
    origin = identity(base, source, refs)
    now = seconds(at)
    review = json.loads(source["review"] or "{}")
    checked = independent(
        source["author"],
        source["model"],
        source["reviewer"],
        source["reviewer_model"],
        cfg.demo,
    ) and clean_review(review)
    with db:
        inserted = db.execute(
            """INSERT INTO publications(article_id,pub_key,demo,base_hash,state,updated)
            VALUES(?,?,?,?,?,?) ON CONFLICT(article_id) DO NOTHING""",
            (aid, base.key, cfg.demo, origin, "reviewed" if checked else "draft", now),
        ).rowcount
        if inserted:
            store_version(
                db,
                base,
                1,
                source["draft"],
                "Редакция",
                now,
                source["author"] or "",
                source["model"] or "",
            )
            event(db, aid)
        row = get(db, aid)
        if row["base_hash"] != origin:
            raise Blocked("Исходный комплект изменился")
        return row


def package(db: Connection, cfg: Settings, row: Row) -> PreparedArticle:
    aid = row["article_id"]
    base = assemble(db, cfg, aid)
    source = article(db, aid)
    if row["base_hash"] != identity(base, source, sources(db, source["topic_id"])):
        raise Blocked("Изменились оригинал, рецензия или источники")
    current = compose(source, json.loads(row["draft"]), base.images, base.key, row["target"])
    if current.fingerprint != row["fingerprint"] or current.key != row["pub_key"]:
        raise Blocked("Изменилось содержание рабочей версии")
    return current


def clean_input(value: str, limit: int = 600, minimum: int = 1) -> str:
    value = value.strip()
    if (
        not minimum <= len(value) <= limit
        or PRIVATE.search(value)
        or re.search(r"\b\d{5,}:[\w-]{25,}", value)
        or any(ord(c) < 32 for c in value)
    ):
        raise Blocked(f"Нужно от {minimum} до {limit} знаков без контактов, ключей и переносов")
    return value


def revised(draft: dict, field: str, value: str) -> dict:
    item = json.loads(encode(draft))
    text = clean_input(value)
    if field in ("title", "description", "cta"):
        item[field] = text
    elif field == "comment":
        # Комментарий — часть текста, проходит те же проверки, что и другие абзацы.
        item["sections"][-1]["steps"].append(text)
    elif match := re.fullmatch(r"([1-6])\.([0-6])", field):
        i, j = map(int, match.groups())
        try:
            section = item["sections"][i - 1]
            if j:
                section["steps"][j - 1] = text
            else:
                section["heading"] = text
        except IndexError:
            raise Blocked("Нет такого блока") from None
    else:
        raise Blocked("Неверное поле")
    return item


def edit_draft(
    db: Connection,
    cfg: Settings,
    aid: int,
    expected: int,
    draft: dict,
    *,
    at: int | None = None,
    rewrite: Reply | None = None,
    refresh_link: bool = False,
) -> Row:
    """Версии для выпуска поверх accepted. В отличие от черновика ядра оригинал уже принят."""
    row = get(db, aid)
    expect(row, expected, {"review"} if rewrite else EDITABLE)
    if rewrite and (
        not row["rewrite_note"]
        or cfg.demo
        or rewrite.provider not in TEXT_PROVIDERS
        or not named_model(rewrite.model)
        or draft != structured(rewrite)
    ):
        raise Blocked("Нет задания или подтверждённого маршрута редактуры")
    current = package(db, cfg, row)
    source = article(db, aid)
    text = encode(draft)
    previous = json.loads(row["draft"])
    target = row["target"]
    if refresh_link:
        if rewrite or draft != previous:
            raise Blocked("Обновите ссылку отдельной правкой")
        target = assemble(db, cfg, aid).blocks[-1].url
    if (
        not valid_draft(draft)
        or len(text) > 7500
        or PRIVATE.search(text)
        or draft["evidence"] != previous["evidence"]
    ):
        raise Blocked("Проверьте структуру, объём, источники и отсутствие частных данных")
    changed = compose(source, draft, current.images, current.key, target)
    if changed.fingerprint == current.fingerprint:
        raise Blocked("Нет изменений")
    now = seconds(at)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if get(db, aid)["revision"] != expected:
            raise Blocked("Карточка устарела")
        store_version(
            db,
            changed,
            row["version"] + 1,
            text,
            "Облачная редактура" if rewrite else "Автор",
            now,
            rewrite.provider if rewrite else row["writer"],
            rewrite.model if rewrite else row["writer_model"],
            expected if rewrite else None,
        )
        return transition(
            db,
            row,
            "review" if rewrite else "draft",
            now,
            version=row["version"] + 1,
            author_note=None,
            approved_hash=None,
            due=None,
        )


def request_review(db: Connection, aid: int, expected: int, *, at: int | None = None) -> Row:
    row = get(db, aid)
    expect(row, expected, REVIEWABLE)
    if not row["demo"] and (
        row["writer"] not in TEXT_PROVIDERS or not named_model(row["writer_model"])
    ):
        raise Blocked("Не установлена модель автора. Запросите доработку с известной моделью")
    with db:
        return transition(db, row, "review", seconds(at))


def remaining_rewrites(db: Connection, aid: int) -> int:
    used = db.execute(
        """SELECT count(*) FROM editions
            WHERE article_id=? AND rewrite_revision IS NOT NULL""",
        (aid,),
    ).fetchone()[0]
    return max(0, MAX_REVISIONS - article(db, aid)["revisions"] - used)


def request_rewrite(
    db: Connection, aid: int, expected: int, note: str, *, at: int | None = None
) -> Row:
    """Поручение автора отдельно от рецензии. Один запрос привязан к одной карточке."""
    row = get(db, aid)
    expect(row, expected, REVIEWABLE)
    if row["demo"]:
        raise Blocked("В демо доступны ручные правки и учебная рецензия")
    if not remaining_rewrites(db, aid):
        raise Blocked("Лимит облачных доработок исчерпан. Доступна авторская правка")
    note = clean_input(note, 500, 3)
    with db:
        pending = transition(db, row, "review", seconds(at), "Запрошена редактура")
        db.execute("INSERT INTO rewrite_requests VALUES(?,?,?)", (aid, pending["revision"], note))
        return get(db, aid)


def rewrite_copy(db: Connection, cfg: Settings, row: Row, writer: Writer, at: int | None) -> Row:
    aid = row["article_id"]
    source = article(db, aid)
    if cfg.demo or row["demo"] or not remaining_rewrites(db, aid):
        raise Blocked("Редактура недоступна")
    context = {
        "topic": source["topic"],
        "category": source["category"],
        "format": source["format"],
        "composition": STYLES[source["format"]],
        "sources": sources(db, source["topic_id"]),
        "previous": json.loads(row["draft"]),
        "feedback": {
            "issues": [row["rewrite_note"]],
            "unsupported": [],
            "constraint": "Сохрани массив evidence без изменений.",
        },
    }
    reply = writer.ask("revise", prompt("revise", context))
    return edit_draft(db, cfg, aid, row["revision"], structured(reply), at=at, rewrite=reply)


@dataclass(frozen=True)
class Review:
    provider: str
    model: str
    report: dict


def assess_copy(db: Connection, cfg: Settings, row: Row, writer: Writer) -> Review:
    aid = row["article_id"]
    source = article(db, aid)
    draft = json.loads(row["draft"])
    refs = sources(db, source["topic_id"])
    history = [
        json.loads(r["draft"]) | {"id": r["id"]}
        for r in db.execute(
            """SELECT a.id,coalesce(e.draft,a.draft) draft FROM articles a
        LEFT JOIN publications p ON a.id=p.article_id
        LEFT JOIN editions e ON p.article_id=e.article_id AND e.version=p.version
        AND p.state IN ('reviewed','approved','queued','sending','uncertain','handoff',
                        'studio_draft','scheduled','processing','published','simulated')
        WHERE a.state='accepted' AND a.demo=? AND a.id!=?""",
            (cfg.demo, aid),
        )
    ]
    details = evaluate(
        draft,
        refs,
        None,
        history,
        topic=source["topic"],
        lt=cfg.languagetool,
        semantic=cfg.semantic,
    )
    if details["errors"]:
        return Review("local", "rules", details)
    reply = writer.ask(
        "review",
        prompt(
            "review",
            {
                "topic": source["topic"],
                "format": source["format"],
                "sources": refs,
                "article": draft,
            },
        ),
        exclude=row["writer"],
    )
    if not independent(row["writer"], row["writer_model"], reply.provider, reply.model, cfg.demo):
        raise Blocked("Нужны другой провайдер и другая модель")
    obj = structured(reply)
    if (
        len(encode(obj)) > 2200
        or type(obj.get("approved")) is not bool
        or PRIVATE.search(encode(obj))
    ):
        raise InvalidReply("Неполная рецензия")
    for key in ("issues", "unsupported"):
        remarks = obj.get(key)
        if not isinstance(remarks, list):
            raise InvalidReply("Неполная рецензия")
        for i, remark in enumerate(remarks):
            if isinstance(remark, str) and remark.strip():
                continue
            if (
                isinstance(remark, dict)
                and set(remark) == {"fragment", "reason"}
                and all(isinstance(s, str) and s.strip() for s in remark.values())
            ):
                remarks[i] = f"«{remark['fragment']}» — {remark['reason']}"
            else:
                raise InvalidReply("Неясное замечание редактора")
    details["review"] = obj
    if not obj["approved"] or obj["issues"] or obj["unsupported"]:
        details["errors"].append("Нет одобрения независимого редактора")
    details["approved"] = not details["errors"]
    return Review(reply.provider, reply.model, details)


def review_copy(
    db: Connection,
    cfg: Settings,
    aid: int,
    expected: int,
    *,
    at: int | None = None,
    writer: Writer | None = None,
) -> Row:
    row = get(db, aid)
    expect(row, expected, {"review"})
    package(db, cfg, row)
    if writer is None:
        writer = SampleWriter() if cfg.demo else Router(db, cfg)
    if row["rewrite_note"]:
        return rewrite_copy(db, cfg, row, writer, at)
    result = assess_copy(db, cfg, row, writer)
    package(db, cfg, row)
    now = seconds(at)
    with db:
        db.execute(
            """INSERT INTO edition_reviews(article_id,version,provider,model,report,checked)
           VALUES(?,?,?,?,?,?)""",
            (aid, row["version"], result.provider, result.model, encode(result.report), now),
        )
        return transition(db, row, "reviewed" if result.report["approved"] else "changes", now)


def decide(
    db: Connection,
    cfg: Settings,
    aid: int,
    expected: int,
    approve: bool,
    reason: str,
    *,
    at: int | None = None,
) -> Row:
    row = get(db, aid)
    expect(row, expected, {"reviewed"} if approve else EDITABLE | {"review"})
    note = clean_input(reason, 500, 12 if approve else 3)
    if approve:
        verify_review(db, row)
    current = package(db, cfg, row) if approve else None
    with db:
        return transition(
            db,
            row,
            "approved" if approve else "rejected",
            seconds(at),
            note,
            author_note=note if approve else None,
            approved_hash=current.fingerprint if current else None,
            due=None,
        )
