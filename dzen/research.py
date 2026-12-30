"""Сбор открытых RSS и Atom, выделение коммерческих задач и хранение истории."""

import calendar
import ipaddress
import re
import socket
import time
from collections import Counter
from dataclasses import dataclass
from sqlite3 import Connection, Row
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from xml.etree.ElementTree import ParseError

import feedparser
import httpx
from bs4 import BeautifulSoup
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from .config import Settings
from .privacy import PRIVATE
from .queue import Blocked
from .semantics import same_topic, signature

RULES = {
    "CRM": ("crm", "срм", "сделк", "воронк", "лид ", "заявк"),
    "Онлайн-запись": ("онлайн-запис", "бронир", "расписани", "календар", "слот"),
    "Интеграции": ("интеграц", " api", "вебхук", "webhook", "синхрониз", "идемпотент"),
    "Процессы": ("автоматизац", "бизнес-процесс", "обработк заказ", "рассылк"),
}


@dataclass(frozen=True)
class Source:
    url: str
    title: str
    body: str
    published: int | None = None


def clean(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.select("script,style,footer,nav,aside,form,iframe,noscript,svg"):
        tag.decompose()
    base = soup.select_one("article,main") or soup
    return " ".join(base.stripped_strings).replace("\xa0", " ").strip()


def public_url(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname
    if (
        parts.scheme != "https"
        or PRIVATE.search(url)
        or not host
        or parts.username is not None
        or parts.port not in (None, 443)
        or "\\" in url
        or any(c.isspace() for c in url)
    ):
        raise ValueError("Нужен открытый HTTPS")
    if "." not in host or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("Локальный источник")
    args = [
        (k, v)
        for k, v in parse_qsl(parts.query)
        if not k.lower().startswith(("utm_", "fbclid", "gclid"))
    ]
    return urlunsplit(("https", host, parts.path or "/", urlencode(sorted(args)), ""))


def fetch(url: str, client: httpx.Client) -> bytes:
    url = public_url(url)
    host = urlsplit(url).hostname
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise ValueError("Непубличный адрес")
    with client.stream("GET", url, follow_redirects=False) as response:
        response.raise_for_status()
        data = bytearray()
        for block in response.iter_bytes(65536):
            data.extend(block)
            if len(data) > 2_000_000:
                raise ValueError("Большой документ")
        return bytes(data)


def collect(db: Connection, title: str, url: str, cfg: Settings | None = None) -> str:
    """Ручной выбор разрешённого документа с постановкой конкретной задачи."""
    with httpx.Client(timeout=15, trust_env=False) as client:
        content = fetch(url, client)
    doc = BeautifulSoup(content, "html.parser")
    return ingest(
        db,
        Source(url, title, clean(str(doc.select_one("article,main,[role=main],.article") or doc))),
        cfg,
    )


def parse_feed(content: bytes) -> list[Source]:
    fromstring(content, forbid_dtd=True)
    parsed = feedparser.parse(content)
    result = []
    for item in parsed.entries[:40]:
        try:
            url = public_url(item.get("link", ""))
        except ValueError:
            continue
        title = clean(item.get("title", ""))
        body = clean((item.get("content") or [{}])[0].get("value") or item.get("summary", ""))
        if title:
            date = item.get("published_parsed") or item.get("updated_parsed")
            result.append(Source(url, title, body, calendar.timegm(date) if date else None))
    return result


def classify(title: str, body: str) -> tuple[str, int]:
    score = Counter()
    for category, words in RULES.items():
        for word in words:
            if word in " " + title.lower():
                score[category] += 5
            elif word in " " + body[:700].lower():
                score[category] += 1
    category, weight = score.most_common(1)[0] if score else ("", 0)
    intent = potential(title)
    return category, weight + sum(intent.values()) if weight >= 2 else 0


def potential(title: str) -> dict[str, int]:
    """Ранжирование по задаче, боли и объекту внедрения без прогноза выручки."""
    return {
        label: points
        for label, points, pattern in (
            ("внедрение", 4, "внедр|настро|подключ|интегрир|перенос|выбр"),
            ("сбой", 3, "сбой|пропад|теря|ошиб|дубл|отмен|потер|не приход"),
            ("проверка", 2, "провер|свер|диагност|контрол"),
            ("обращение", 4, "заяв|лид\\b|клиент|продаж|заказ|оплат|покупател"),
        )
        if re.search(pattern, title, re.I)
    }


def ingest(db: Connection, source: Source, cfg: Settings | None = None) -> str:
    url = public_url(source.url)
    title, body = source.title.strip()[:180], source.body.strip()[:5500]
    key = signature(title)
    category, score = classify(title, body)
    if not key or score < 4 or len(body) < 60 or PRIVATE.search(title + " " + body):
        return "skipped"
    primary = cfg and urlsplit(url).hostname in cfg.primary_domains
    priority = (5 if primary else 0) + min(3, len(body) // 500)
    published = (
        source.published if source.published and 0 < source.published <= time.time() else None
    )
    # Долгий расчёт векторов выполняется без блокировки записи SQLite.
    if db.execute("SELECT 1 FROM sources WHERE url=?", (url,)).fetchone():
        return "duplicate"
    rows = db.execute("SELECT id,title,signature FROM topics ORDER BY id").fetchall()

    def matching(candidates: list[Row]) -> int | None:
        for row in candidates:
            if key == row["signature"] or same_topic(
                title, row["title"], semantic=bool(cfg and cfg.semantic)
            ):
                return row["id"]
        return None

    match = matching(rows)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM sources WHERE url=?", (url,)).fetchone():
            return "duplicate"
        if not match:
            match = matching(
                db.execute(
                    "SELECT id,title,signature FROM topics WHERE id>?",
                    (rows[-1]["id"] if rows else 0,),
                ).fetchall()
            )
        if not match:
            tid = db.execute(
                "INSERT INTO topics(title,signature,category,score) VALUES(?,?,?,?) RETURNING id",
                (title, key, category, score),
            ).fetchone()[0]
        else:
            tid = match
            db.execute("UPDATE topics SET score=MAX(score,?) WHERE id=?", (score, tid))
        db.execute(
            "INSERT INTO sources(topic_id,url,title,body,priority,published) VALUES(?,?,?,?,?,?)",
            (tid, url, title, body, priority, published),
        )
        return "clustered" if match else "planned"


def scan(db: Connection, feeds: tuple[str, ...], cfg: Settings | None = None) -> dict[str, int]:
    counts: Counter[str] = Counter()
    if not feeds:
        raise Blocked("Укажите разрешённые RSS в DA_FEEDS")
    remaining = 8
    with httpx.Client(
        timeout=12, trust_env=False, headers={"User-Agent": "DzenAuto/1.0 RSS reader"}
    ) as client:
        for feed in feeds[:10]:
            try:
                for source in parse_feed(fetch(feed, client)):
                    if (
                        cfg
                        and cfg.enrich
                        and remaining
                        and len(source.body) < 300
                        and urlsplit(source.url).hostname == urlsplit(feed).hostname
                        and not db.execute(
                            "SELECT 1 FROM sources WHERE url=?", (source.url,)
                        ).fetchone()
                    ):
                        remaining -= 1
                        try:
                            doc = BeautifulSoup(fetch(source.url, client), "html.parser")
                            main = doc.select_one("article,main,[role=main],.article")
                            if main and len(body := clean(str(main))) > len(source.body):
                                source = Source(source.url, source.title, body, source.published)
                                counts["enriched"] += 1
                        except (OSError, ValueError, httpx.HTTPError):
                            counts["document_errors"] += 1
                    counts[ingest(db, source, cfg)] += 1
                counts["feeds"] += 1
            except (ValueError, OSError, httpx.HTTPError, ParseError, DefusedXmlException):
                counts["errors"] += 1
    return dict(counts)


def _ranked(db: Connection) -> list[dict]:
    boosts = dict(
        db.execute("SELECT category,boost FROM plan_bias WHERE (SELECT adaptive FROM control)=1")
    )
    recent = db.execute("""SELECT t.category FROM topics t JOIN articles a ON a.topic_id=t.id
        ORDER BY a.id DESC LIMIT 1""").fetchone()
    output = []
    for row in db.execute("""SELECT t.*,count(s.id) AS sources,max(s.priority) AS priority,
               max(s.published) AS published
        FROM topics t JOIN sources s ON t.id=s.topic_id GROUP BY t.id"""):
        item = dict(row)
        fresh = int((row["published"] or 0) >= time.time() - 30 * 86400)
        same = int(bool(recent and recent[0] == row["category"]))
        factors = {
            "источники": min(3, row["sources"] - 1),
            "домен_и_объём": row["priority"],
            "свежесть": fresh * 2,
            "смена_рубрики": -same * 4,
        }
        if row["state"] == "planned" and row["category"] in boosts:
            factors["результаты_выпуска"] = boosts[row["category"]]
        item.update(
            intent=potential(row["title"]),
            factors=factors,
            rank=row["score"] + sum(factors.values()),
        )
        output.append(item)
    return sorted(
        output, key=lambda t: (t["state"] != "planned", -t["rank"], -t["created"], t["id"])
    )


def take(db: Connection, slot: str) -> Row:
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM topics WHERE slot=?", (slot,)).fetchone()
        if row:
            return row
        candidates = _ranked(db)
        if not candidates or candidates[0]["state"] != "planned":
            raise Blocked("План пуст")
        return db.execute(
            """UPDATE topics SET slot=?,state='assigned' WHERE id=? RETURNING *""",
            (slot, candidates[0]["id"]),
        ).fetchone()


def plan(db: Connection, limit: int | None = 100) -> list[dict]:
    return _ranked(db)[:limit]
