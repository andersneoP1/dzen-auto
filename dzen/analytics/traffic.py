"""Идемпотентный импорт агрегатов. Персональные события и неизвестные поля не принимаются."""

import json
from datetime import date, timedelta
from pathlib import Path
from sqlite3 import Connection

from ..automation.releases import local
from ..config import SERVICES, Settings
from ..queue import Blocked

METRICS = ("clicks", "visits", "conversions", "leads")
FIELDS = {"date", "utm_source", "utm_medium", "utm_campaign", "utm_content"}


def parse_day(value: str) -> date:
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError
        return day
    except (TypeError, ValueError):
        raise Blocked("Дата должна иметь вид ГГГГ-ММ-ДД") from None


def read_rows(path: Path) -> list[dict]:
    if not path.is_file() or path.stat().st_size > 8_000_000:
        raise Blocked("Нужен JSON не более 8 МБ")
    try:
        rows = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError:
        raise Blocked("Неверный JSON со статистикой") from None
    if not isinstance(rows, list) or not rows:
        raise Blocked("Ожидается непустой список агрегатов")
    return rows


def import_rows(
    db: Connection,
    cfg: Settings,
    rows: list[dict],
    now: int,
    *,
    origin: str = "manual",
    goal: int | None = None,
) -> int:
    if cfg.demo or not rows:
        raise Blocked("Для импорта нужны рабочая база и наблюдения")
    values = []
    keys = set()
    for data in rows:
        if (
            not isinstance(data, dict)
            or not FIELDS <= data.keys()
            or data.keys() - FIELDS - set(METRICS)
            or not all(isinstance(data[k], str) for k in FIELDS)
            or data["utm_source"] != "dzen"
            or data["utm_medium"] != "article"
        ):
            raise Blocked("Проверьте UTM и допустимые поля агрегата")
        day = parse_day(data["date"])
        row = db.execute(
            """SELECT p.article_id,p.published,t.category
                FROM publications p JOIN articles a ON a.id=p.article_id JOIN topics t ON t.id=a.topic_id
                WHERE p.pub_key=? AND p.state='published' AND p.demo=0""",
            (data["utm_content"],),
        ).fetchone()
        if (
            not row
            or data["utm_campaign"] != SERVICES[row["category"]]
            or not local(row["published"]).date() <= day <= local(now).date()
        ):
            raise Blocked("Нет подтверждённой публикации для этих меток и даты")
        aid = row["article_id"]
        observed = {k: data[k] for k in METRICS if data.get(k) is not None}
        if not observed or any(
            type(v) is not int or not 0 <= v <= 10**12 for v in observed.values()
        ):
            raise Blocked("Нужны целые неотрицательные значения показателей")
        if "conversions" in observed and observed["conversions"] > observed.get("visits", -1):
            raise Blocked("Для целевых визитов нужны визиты за тот же день")
        for metric, value in observed.items():
            key = (aid, day.isoformat(), metric)
            if key in keys:
                raise Blocked("Повтор агрегата в одном файле")
            keys.add(key)
            source = f"{origin}:goal{goal}" if goal and metric == "conversions" else origin
            values.append((*key, value, source, now))
    changed = 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        if (
            goal
            and db.execute(
                """SELECT 1 FROM traffic WHERE metric='conversions' AND origin LIKE 'metrika:%'
            AND origin!=? LIMIT 1""",
                (f"{origin}:goal{goal}",),
            ).fetchone()
        ):
            raise Blocked("В базе уже есть другая цель Метрики")
        for aid, stamp, metric, value, source, at in values:
            old = db.execute(
                """SELECT origin,value FROM traffic WHERE article_id=? AND day=? AND metric=?""",
                (aid, stamp, metric),
            ).fetchone()
            if old and old["origin"] != source:
                raise Blocked("Показатель уже поступил из другого источника")
            if old and old["value"] == value:
                continue
            db.execute(
                """INSERT INTO traffic VALUES(?,?,?,?,?,?)
                ON CONFLICT(article_id,day,metric) DO UPDATE SET value=excluded.value,imported=excluded.imported""",
                (aid, stamp, metric, value, source, at),
            )
            changed += 1
        if db.execute("""SELECT 1 FROM traffic c LEFT JOIN traffic v
              ON v.day=c.day AND v.article_id=c.article_id AND v.metric='visits'
              WHERE c.metric='conversions' AND (v.value IS NULL OR c.value>v.value) LIMIT 1""").fetchone():
            raise Blocked("Целевых визитов больше общего числа")
    return changed


def adjust(db: Connection, cfg: Settings, now: int) -> list[dict]:
    """Сравниваем семь полных дней после выхода, без пропусков и изменения исходных баллов тем."""
    if cfg.demo:
        return []
    today = local(now).date()
    groups: dict[str, list[int]] = {}
    if db.execute("SELECT adaptive FROM control").fetchone()[0]:
        for item in db.execute("""SELECT p.article_id,p.published,t.category FROM publications p
               JOIN articles a ON a.id=p.article_id JOIN topics t ON t.id=a.topic_id
               WHERE p.state='published' AND p.demo=0"""):
            first = local(item["published"]).date() + timedelta(days=1)
            end = first + timedelta(days=7)
            if end > today or first < today - timedelta(days=90):
                continue
            result = db.execute(
                """SELECT count(*) n,sum(v.value) visits,sum(c.value) conversions
                FROM traffic v JOIN traffic c ON c.day=v.day AND c.article_id=v.article_id
                WHERE v.metric='visits' AND c.metric='conversions' AND v.article_id=?
                  AND v.day>=? AND v.day<?""",
                (item["article_id"], first.isoformat(), end.isoformat()),
            ).fetchone()
            if result["n"] == 7:
                stat = groups.setdefault(item["category"], [0, 0, 0])
                stat[0] += 1
                stat[1] += result["visits"]
                stat[2] += result["conversions"]
    usable = {k: v for k, v in groups.items() if v[0] >= 3 and v[1] >= 50}
    rows = []
    if len(usable) >= 2:
        average = sum(v[2] for v in usable.values()) / sum(v[1] for v in usable.values())
        for category, (sample, visits, conversions) in usable.items():
            rate = (conversions + 20 * average) / (visits + 20)
            boost = max(-2, min(2, int((rate - average) * 50)))
            rows.append((category, boost, sample, visits, conversions, today.isoformat()))
    with db:
        db.execute("DELETE FROM plan_bias")
        db.executemany("INSERT INTO plan_bias VALUES(?,?,?,?,?,?)", rows)
    return [dict(row) for row in db.execute("SELECT * FROM plan_bias ORDER BY category")]
