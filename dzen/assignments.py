"""Закреплённые задания 007.2 и 013 без готовых текстов."""

import json
import re
from dataclasses import dataclass, replace
from pathlib import Path
from sqlite3 import Connection

import httpx
from bs4 import BeautifulSoup

from .config import TEXT_PROVIDERS, Settings
from .privacy import PRIVATE
from .queue import Blocked
from .research import clean, fetch, public_url
from .semantics import signature

SCOPE = "007.2"
FOLDER = "review-" + SCOPE
PREFIX = "task-" + SCOPE + "-"


def series_accounts(cfg: Settings) -> Settings:
    """Выбор владельца действует и для единичных команд и правок копии выпуска."""
    handoff = cfg.home / FOLDER / "setup.json"
    if cfg.demo or not handoff.is_file() or handoff.is_symlink():
        raise Blocked("Для запуска серии завершите настройку через setup_keys.bat")
    try:
        data = json.loads(handoff.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Blocked("Ошибка настроек серии") from exc
    names = data.get("selected") if isinstance(data, dict) else None
    if not isinstance(names, list) or any(n not in (*TEXT_PROVIDERS, "cloudflare") for n in names):
        raise Blocked("Ошибка настроек серии")
    return replace(cfg, confirmed=cfg.confirmed.intersection(names))


def article_accounts(db: Connection, cfg: Settings, aid: int) -> Settings:
    row = db.execute(
        """SELECT t.slot FROM articles a JOIN topics t ON t.id=a.topic_id WHERE a.id=?""",
        (aid,),
    ).fetchone()
    if not cfg.demo and row and (row[0] or "").startswith(PREFIX):
        return series_accounts(cfg)
    return cfg


@dataclass(frozen=True)
class Assignment:
    slot: str
    title: str
    category: str
    format: str
    angle: str
    cover: list[str]
    detail: list[str]
    sources: list[dict[str, str]]


SERIES = tuple(
    Assignment(**item)
    for item in json.loads(
        Path(__file__).with_name("content").joinpath("series.json").read_text(encoding="utf-8")
    )
)


# Те же пары первоисточников, новый замысел. Тексты 007.2 сюда не попадают.
CONTROL = tuple(
    replace(original, slot=f"task-013-{number:02}", **brief)
    for number, (original, brief) in enumerate(
        zip(
            SERIES[:3],
            json.loads(
                Path(__file__)
                .with_name("content")
                .joinpath("control013.json")
                .read_text(encoding="utf-8")
            ),
            strict=True,
        ),
        1,
    )
)


def matches(raw: bytes, quote: str) -> bool:
    doc = BeautifulSoup(raw, "html.parser")
    for tag in doc.select("p,li"):
        if tag.find("li"):
            continue
        text = " ".join(clean(str(tag)).split())
        if quote in re.split(r"(?<=[.!?])\s+", text):
            return True
    return False


def pin(db: Connection, cfg: Settings, item: Assignment, client: httpx.Client) -> int:
    """Сетевое чтение только до транзакции. Не переназначаем чужие темы и URL."""
    if cfg.demo or item not in (CONTROL if cfg.scope == "013" else SERIES):
        raise Blocked("Для серии нужны рабочие задания")
    row = db.execute("SELECT id,title,category FROM topics WHERE slot=?", (item.slot,)).fetchone()
    if row:
        saved = [
            dict(r)
            for r in db.execute(
                "SELECT url, body FROM sources WHERE topic_id=? ORDER BY id", (row["id"],)
            )
        ]
        if item in SERIES:
            # В снимках 007.2 к теме могли добавить другие документы.
            # Статья по-прежнему использует только закреплённые source_ids.
            saved = saved[: len(item.sources)]
        if (row["title"], row["category"], saved) != (item.title, item.category, item.sources):
            raise Blocked("Проверьте закреплённые источники")
        return row["id"]
    for ref in item.sources:
        url = public_url(ref["url"])
        if (
            url != ref["url"]
            or PRIVATE.search(ref["body"])
            or not matches(fetch(url, client), ref["body"])
        ):
            raise Blocked("Изменился исходный документ")
    key = signature(item.title)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute(
            "SELECT 1 FROM topics WHERE signature=? OR slot=?", (key, item.slot)
        ).fetchone() or any(
            db.execute("SELECT 1 FROM sources WHERE url=?", (ref["url"],)).fetchone()
            for ref in item.sources
        ):
            raise Blocked("Тема или URL уже закреплены в другом задании")
        tid = db.execute(
            """INSERT INTO topics(title,signature,category,score,state,slot)
            VALUES(?,?,?,0,'assigned',?) RETURNING id""",
            (item.title, key, item.category, item.slot),
        ).fetchone()[0]
        ids = [
            db.execute(
                "INSERT INTO sources(topic_id,url,title,body,priority) VALUES(?,?,?,?,5) RETURNING id",
                (tid, ref["url"], item.title, ref["body"]),
            ).fetchone()[0]
            for ref in item.sources
        ]
        db.execute(
            "INSERT INTO articles(topic_id,format,demo,source_ids) VALUES(?,?,0,?)",
            (tid, item.format, json.dumps(ids)),
        )
    return tid
