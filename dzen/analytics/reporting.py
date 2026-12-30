"""Период создания, дата выхода и дата наблюдения измеряются независимо."""

import json
from collections import Counter
from datetime import timedelta
from sqlite3 import Connection
from typing import Any

from ..automation.releases import local
from ..automation.settings import quota
from ..config import Settings
from .traffic import METRICS


def window(period: str, now: int, previous: bool = False) -> tuple[int, int]:
    start = local(now).replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "week":
        start -= timedelta(days=start.weekday())
    elif period == "month":
        start = start.replace(day=1)
    elif period != "day":
        raise ValueError("Период")
    end = now + 1
    if previous:
        end = int(start.timestamp())
        if period == "month":
            start = (start - timedelta(days=1)).replace(day=1)
        else:
            start -= timedelta(days=7 if period == "week" else 1)
    return int(start.timestamp()), end


def totals(items: list[dict]) -> dict:
    summary = {
        name: sum(row[name] for row in items)
        for name in ("created", "accepted", "rejected", "published", "simulated")
    }
    for metric in METRICS:
        values = [row[metric] for row in items if row[metric] is not None]
        summary[metric] = sum(values) if values else None
        summary[metric + "_days"] = sum(row[metric + "_days"] for row in items)
    return summary


def grouped(items: list[dict], column: str) -> dict:
    return {
        key: totals([r for r in items if r[column] == key])
        for key in sorted({r[column] for r in items})
    }


def activity(db: Connection, cfg: Settings, start: int, end: int) -> list[dict]:
    first = local(start).date().isoformat()
    last = local(end - 1).date().isoformat()
    observed: dict[int, dict] = {}
    for record in db.execute(
        """SELECT article_id,metric,sum(value) value,count(*) n
            FROM traffic WHERE day BETWEEN ? AND ? GROUP BY article_id,metric""",
        (first, last),
    ):
        item = observed.setdefault(record["article_id"], {})
        item[record["metric"]] = record["value"]
        item[record["metric"] + "_days"] = record["n"]
    items = []
    for row in db.execute(
        """SELECT a.id,a.created,a.format,a.author,a.model,a.reviewer,a.reviewer_model,
            a.state accepted_state,t.category,t.title topic,p.state,p.published,p.pub_key,p.url,
            e.version,e.contributor,e.writer,e.writer_model,r.provider AS copy_reviewer,
            r.model AS copy_reviewer_model
            FROM articles a JOIN topics t ON a.topic_id=t.id LEFT JOIN publications p ON a.id=p.article_id
            LEFT JOIN editions e ON e.article_id=p.article_id AND e.version=p.version
            LEFT JOIN edition_reviews r ON r.id=(
               SELECT max(rr.id) FROM edition_reviews rr
               WHERE rr.article_id=e.article_id AND rr.version=e.version)
            WHERE a.demo=? ORDER BY a.id""",
        (cfg.demo,),
    ):
        created = start <= row["created"] < end
        released = row["published"] is not None and start <= row["published"] < end
        if not (created or released or row["id"] in observed):
            continue
        data = observed.get(row["id"], {})
        item = {
            k: row[k]
            for k in (
                "id",
                "topic",
                "category",
                "format",
                "pub_key",
                "url",
                "author",
                "model",
                "reviewer",
                "reviewer_model",
            )
        }
        item.update(
            edition=(
                dict(
                    version=row["version"],
                    contributor=row["contributor"],
                    author=row["writer"],
                    model=row["writer_model"],
                    reviewer=row["copy_reviewer"]
                    or (row["reviewer"] if row["version"] == 1 else None),
                    reviewer_model=row["copy_reviewer_model"]
                    or (row["reviewer_model"] if row["version"] == 1 else None),
                )
                if row["version"]
                else None
            ),
            created=int(created),
            accepted=int(created and row["accepted_state"] == "accepted"),
            rejected=int(created and row["accepted_state"] == "rejected"),
            published=int(released and row["state"] == "published"),
            simulated=int(released and row["state"] == "simulated"),
        )
        for name in METRICS:
            item[name] = data.get(name)
            item[name + "_days"] = data.get(name + "_days", 0)
        visits = data.get("visits")
        item["conversion_rate"] = (
            round(data["conversions"] / visits, 5)
            if visits and item["conversions_days"] == item["visits_days"]
            else None
        )
        items.append(item)
    return sorted(
        items,
        key=lambda r: (
            r["conversion_rate"] is None,
            -(r["conversion_rate"] or 0),
            -(r["visits"] or 0),
            r["id"],
        ),
    )


def decisions(db: Connection, cfg: Settings, start: int, end: int) -> dict:
    results = {}
    for table in ("checks", "edition_reviews"):
        reasons: Counter[str] = Counter()
        passed = failed = 0
        for row in db.execute(
            f"""SELECT c.report FROM {table} c JOIN articles a ON c.article_id=a.id
                   WHERE c.checked>=? AND c.checked<? AND a.demo=?""",
            (start, end, cfg.demo),
        ):
            report = json.loads(row[0])
            errors = report if isinstance(report, list) else report.get("errors", [])
            ok = not errors if isinstance(report, list) else report.get("approved") is True
            passed += int(ok)
            failed += int(not ok)
            reasons.update(str(msg)[:200] for msg in errors)
        results[table] = {"approved": passed, "returned": failed, "reasons": dict(reasons)}
    notes = Counter(
        r[0]
        for r in db.execute(
            """SELECT e.detail FROM publication_events e
        JOIN publications p ON e.article_id=p.article_id
        WHERE p.demo=? AND e.state='rejected' AND e.at>=? AND e.at<?""",
            (cfg.demo, start, end),
        )
    )
    results["author_rejections"] = dict(notes)
    return results


def report(
    db: Connection, cfg: Settings, period: str, now: int, previous: bool = False
) -> dict[str, Any]:
    start, end = window(period, now, previous)
    items = activity(db, cfg, start, end)
    scoped = any(r[1] == "scope" for r in db.execute("PRAGMA table_info(usage)"))
    scope = "scope" if scoped else "''"
    usage = [
        dict(r)
        for r in db.execute(
            f"""SELECT provider,model,task,outcome,{scope} AS scope,
        count(*) calls,sum(tokens) tokens FROM usage WHERE started>=? AND started<?
        GROUP BY provider,model,task,outcome,scope ORDER BY provider,task,model,outcome""",
            (start, end),
        )
    ]
    return dict(
        period=period,
        start=local(start).isoformat(),
        end_exclusive=local(end).isoformat(),
        demo=cfg.demo,
        totals=totals(items),
        by_category=grouped(items, "category"),
        by_format=grouped(items, "format"),
        topics=items,
        quality=decisions(db, cfg, start, end),
        requests=usage,
        quota_as_of=local(now).isoformat(),
        quotas=quota(db, cfg, now),
        adjustments=[dict(r) for r in db.execute("SELECT * FROM plan_bias ORDER BY category")],
        traffic_origins=[
            r[0]
            for r in db.execute(
                "SELECT DISTINCT origin FROM traffic WHERE day BETWEEN ? AND ? ORDER BY origin",
                (local(start).date().isoformat(), local(end - 1).date().isoformat()),
            )
        ],
    )


def digest(db: Connection, cfg: Settings, period: str, now: int, previous: bool = False) -> str:
    data = report(db, cfg, period, now, previous)
    total = data["totals"]

    def fmt(metric: str) -> str:
        value = total[metric]
        return "н/д" if value is None else str(value)

    title = {"day": "День", "week": "Неделя", "month": "Месяц"}[period]
    start, end = window(period, now, previous)
    lines = [f"{title} · {local(start):%d.%m.%Y} — {local(end - 1):%d.%m.%Y} МСК"]
    if cfg.demo:
        lines.append("Учебные данные · имитаций выхода " + fmt("simulated"))
    lines += [
        f"Создано {fmt('created')} · принято {fmt('accepted')} · отклонено {fmt('rejected')}",
        "Подтверждено в Дзене " + fmt("published"),
        f"Клики {fmt('clicks')} · визиты {fmt('visits')}",
        f"Целевые визиты {fmt('conversions')} · заявки {fmt('leads')}",
        f"Запросы к моделям {sum(r['calls'] for r in data['requests'])}",
        f"Возвраты редакции {sum(data['quality'][k]['returned'] for k in ('checks', 'edition_reviews'))}",
        f"Отказы автора {sum(data['quality']['author_rejections'].values())}",
    ]
    for category, d in data["by_category"].items():
        lines.append(f"{category} · создано {d['created']}, вышло {d['published']}")
    return "\n".join(lines)
