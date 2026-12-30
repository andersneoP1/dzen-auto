"""Только чтение агрегатов Reports API. Ни установка счётчика, ни отправка событий."""

import os
import time
from dataclasses import dataclass, field
from sqlite3 import Connection
from typing import Any

import httpx
from dotenv import dotenv_values

from ..automation.releases import local
from ..config import ROOT, Settings
from ..providers import retry_delay
from ..queue import Blocked, Deferred
from .traffic import import_rows, parse_day

URL = "https://api-metrika.yandex.net/stat/v1/data"
DIMENSIONS = (
    "ym:s:date",
    "ym:s:lastUTMSource",
    "ym:s:lastUTMMedium",
    "ym:s:lastUTMCampaign",
    "ym:s:lastUTMContent",
)
FIELDS = ("date", "utm_source", "utm_medium", "utm_campaign", "utm_content")
LIMIT = 1000


@dataclass(frozen=True)
class Counter:
    number: int
    token: str = field(repr=False)
    goal: int | None = None

    def __post_init__(self) -> None:
        if (
            type(self.number) is not int
            or self.number <= 0
            or not self.token
            or not self.token.isascii()
            or not self.token.isprintable()
            or " " in self.token
            or (self.goal is not None and (type(self.goal) is not int or self.goal <= 0))
        ):
            raise Blocked("Проверьте счётчик, токен для чтения и идентификатор цели")


def settings() -> Counter:
    env = {**dotenv_values(ROOT / ".env", interpolate=False), **os.environ}
    if env.get("DA_METRIKA_READ_CONFIRMED") != "1":
        raise Blocked("Нет локального разрешения на чтение Метрики")
    try:
        return Counter(
            int(env.get("DA_METRIKA_COUNTER") or ""),
            env.get("METRIKA_TOKEN") or "",
            int(env.get("DA_METRIKA_GOAL") or "0") or None,
        )
    except ValueError:
        raise Blocked("Проверьте числовые параметры Метрики") from None


def reserve(db: Connection, now: int) -> int:
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM control WHERE mode='emergency'").fetchone():
            raise Blocked("Аварийная остановка")
        rows = db.execute(
            """SELECT count(*) FILTER(WHERE started>?), count(*) FILTER(WHERE started>?),
                    max(pause) FROM meter_requests""",
            (now - 300, now - 86400),
        ).fetchone()
        if rows[0] >= 12 or rows[1] >= 60 or (rows[2] or 0) > now:
            raise Deferred("Локальная квота или пауза API Метрики")
        return db.execute(
            "INSERT INTO meter_requests(started) VALUES(?) RETURNING id", (now,)
        ).fetchone()[0]


def fetch(db: Connection, client: httpx.Client, counter: Counter, params: dict[str, Any]) -> dict:
    now = int(time.time())
    request = reserve(db, now)
    result, pause = "error", now + 300
    try:
        response = client.get(
            URL, params=params, headers={"Authorization": "OAuth " + counter.token}
        )
        if response.status_code == 429:
            pause = now + retry_delay(response.headers.get("retry-after", ""), now)
            result = "429"
            raise Deferred("Квота чтения Метрики", until=pause)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError
        result, pause = "ok", 0
        return data
    except (httpx.HTTPError, ValueError):
        raise Blocked("Нет корректного ответа Метрики. Проверьте доступ и соединение") from None
    finally:
        with db:
            db.execute(
                "UPDATE meter_requests SET result=?,pause=? WHERE id=?", (result, pause, request)
            )


def sync(
    db: Connection,
    cfg: Settings,
    counter: Counter,
    first: str,
    last: str,
    *,
    transport: httpx.BaseTransport | None = None,
) -> int:
    start, end = parse_day(first), parse_day(last)
    now = int(time.time())
    if cfg.demo or not 0 <= (end - start).days < 90 or end >= local(now).date():
        raise Blocked("Укажите до 90 завершённых суток в рабочем режиме")
    metrics = ["ym:s:visits"]
    if counter.goal:
        metrics.append(f"ym:s:goal{counter.goal}visits")
    known = {
        r[0]
        for r in db.execute("SELECT pub_key FROM publications WHERE state='published' AND demo=0")
    }
    if not known:
        raise Blocked("Нет подтверждённых публикаций")
    params = {
        "ids": counter.number,
        "date1": first,
        "date2": last,
        "timezone": "+03:00",
        "dimensions": ",".join(DIMENSIONS),
        "metrics": ",".join(metrics),
        "accuracy": "full",
        "filters": "ym:s:lastUTMSource=='dzen' AND ym:s:lastUTMMedium=='article'",
        "sort": ",".join(DIMENSIONS),
        "limit": LIMIT,
    }
    rows = []
    total = None
    offset = 1
    with httpx.Client(
        transport=transport, timeout=30, follow_redirects=False, trust_env=False
    ) as client:
        while True:
            data = fetch(db, client, counter, params | {"offset": offset})
            page = data.get("data")
            count = data.get("total_rows")
            if (
                not isinstance(page, list)
                or type(count) is not int
                or not 0 <= count <= LIMIT * 10
                or (total is not None and total != count)
                or data.get("sampled") is not False
                or data.get("sample_share", 1) != 1
                or data.get("total_rows_rounded")
                or len(page) != min(LIMIT, count - offset + 1)
            ):
                raise Blocked("Неполный или семплированный отчёт Метрики. Уменьшите период")
            total = count
            for source in page:
                try:
                    record = dict(
                        zip(FIELDS, (d["name"] for d in source["dimensions"]), strict=True)
                    )
                    values = source["metrics"]
                    if (
                        not isinstance(values, list)
                        or len(values) != len(metrics)
                        or any(
                            type(n) not in (int, float) or not 0 <= n <= 10**12 or int(n) != n
                            for n in values
                        )
                        or not first <= record["date"] <= last
                    ):
                        raise ValueError
                    if record["utm_content"] not in known:
                        continue
                except (KeyError, ValueError, TypeError):
                    raise Blocked("Проверьте формат отчёта Метрики") from None
                record["visits"] = int(values[0])
                if counter.goal:
                    record["conversions"] = int(values[1])
                rows.append(record)
            offset += len(page)
            if offset > total:
                break
    if not rows:
        return 0
    return import_rows(db, cfg, rows, now, origin=f"metrika:{counter.number}", goal=counter.goal)
