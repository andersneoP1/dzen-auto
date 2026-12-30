"""Сбор открытых RSS и Atom, выделение коммерческих задач и хранение истории."""

import ipaddress
import re
import socket
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from sqlite3 import Connection, Row
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from xml.etree.ElementTree import ParseError

import feedparser
import httpx
from bs4 import BeautifulSoup
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring
from pymorphy3 import MorphAnalyzer
from rapidfuzz import fuzz

from .queue import Blocked

RULES = {
    "CRM": ("crm", "срм", "сделк", "воронк", "лид ", "заявк"),
    "Онлайн-запись": ("онлайн-запис", "бронир", "расписани", "календар", "слот"),
    "Интеграции": ("интеграц", " api", "вебхук", "webhook", "синхрониз", "идемпотент"),
    "Процессы": ("автоматизац", "бизнес-процесс", "обработк заказ", "рассылк"),
}
STOP = set(
    "как и где что почему кто в по свой на мы при это с из или к по для о не ли за у ваш".split()
)


@dataclass(frozen=True)
class Source:
    url: str
    title: str
    body: str


@lru_cache(maxsize=1)
def morph() -> MorphAnalyzer:
    return MorphAnalyzer()


@lru_cache(maxsize=20000)
def lemma(word: str) -> str:
    return morph().parse(word)[0].normal_form


def signature(text: str) -> str:
    return " ".join(
        sorted(
            {
                lemma(w)
                for w in re.findall("[а-яa-z0-9]+", text.lower().replace("ё", "е"))
                if len(w) > 1 and w not in STOP
            }
        )
    )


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
    return urlunsplit(("https", host, parts.path or "/", urlencode(args), ""))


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


def collect(db: Connection, title: str, url: str) -> str:
    """Ручной выбор разрешённого документа с постановкой конкретной задачи."""
    with httpx.Client(timeout=15, trust_env=False) as client:
        content = fetch(url, client)
    doc = BeautifulSoup(content, "html.parser")
    return ingest(
        db,
        Source(url, title, clean(str(doc.select_one("article,main,[role=main],.article") or doc))),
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
        if title and body:
            result.append(Source(url, title, body))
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
    intent = sum(
        w in title.lower()
        for w in (
            "как ",
            "провер",
            "настро",
            "ошиб",
            "внедр",
            "выбр",
            "заяв",
            "заказ",
            "продаж",
            "клиент",
            "отмен",
        )
    )
    return category, weight + intent * 2 if weight >= 2 else 0


def ingest(db: Connection, source: Source) -> str:
    url = public_url(source.url)
    title, body = source.title.strip()[:180], source.body.strip()[:5500]
    key = signature(title)
    category, score = classify(title, body)
    if not key or score < 4 or len(body) < 60:
        return "skipped"
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM sources WHERE url=?", (url,)).fetchone():
            return "duplicate"
        match = None
        for row in db.execute(
            "SELECT id,signature FROM topics WHERE category=? OR signature=?", (category, key)
        ):
            if fuzz.ratio(key, row["signature"]) >= 82 or (
                len(key.split()) >= 4 and fuzz.token_set_ratio(key, row["signature"]) >= 93
            ):
                match = row["id"]
                break
        if not match:
            tid = db.execute(
                "INSERT INTO topics(title,signature,category,score) VALUES(?,?,?,?) RETURNING id",
                (title, key, category, score),
            ).fetchone()[0]
        else:
            tid = match
            db.execute("UPDATE topics SET score=MAX(score,?) WHERE id=?", (score, tid))
        db.execute(
            "INSERT INTO sources(topic_id,url,title,body) VALUES(?,?,?,?)", (tid, url, title, body)
        )
        return "clustered" if match else "planned"


def scan(db: Connection, feeds: tuple[str, ...]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    if not feeds:
        raise Blocked("Укажите разрешённые RSS в DA_FEEDS")
    with httpx.Client(
        timeout=12, trust_env=False, headers={"User-Agent": "DzenAuto/1.0 RSS reader"}
    ) as client:
        for feed in feeds[:10]:
            try:
                for source in parse_feed(fetch(feed, client)):
                    counts[ingest(db, source)] += 1
                counts["feeds"] += 1
            except (ValueError, OSError, httpx.HTTPError, ParseError, DefusedXmlException):
                counts["errors"] += 1
    return dict(counts)


def take(db: Connection, slot: str) -> Row:
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM topics WHERE slot=?", (slot,)).fetchone()
        if row:
            return row
        row = db.execute(
            """UPDATE topics SET slot=?,state='assigned' WHERE id=(
             SELECT id FROM topics WHERE state='planned' ORDER BY score DESC,created DESC,id LIMIT 1)
             RETURNING *""",
            (slot,),
        ).fetchone()
        if not row:
            raise Blocked("План пуст")
        return row


def plan(db: Connection) -> list[dict]:
    return [
        dict(row)
        for row in db.execute("""SELECT t.id,t.title,t.category,t.score,t.state,t.slot,count(s.id) AS sources
        FROM topics t JOIN sources s ON t.id=s.topic_id GROUP BY t.id
        ORDER BY t.state='planned' DESC,t.score DESC,t.id LIMIT 100""")
    ]
