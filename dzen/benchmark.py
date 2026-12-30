"""Сравнение генерации на одних и тех же открытых заданиях без публикации."""

import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import Connection
from statistics import median
from typing import Any

from .assignments import SERIES
from .config import Settings
from .editorial import FORMATS, MAX_DRAFT_LENGTH, STYLES, encode, prompt, structured, valid_draft
from .providers import CATALOG, TEXT_PROVIDERS, BudgetGuard, InvalidReply, Router, Unavailable
from .quality import evaluate
from .queue import Blocked
from .samples import SAMPLES


def tasks() -> dict[str, str]:
    cases = {}
    for category, source in zip(("CRM", "Онлайн-запись", "Интеграции"), SAMPLES, strict=True):
        style = FORMATS[category]
        cases[category] = prompt(
            "write",
            {
                "topic": source.title,
                "category": category,
                "format": style,
                "composition": STYLES[style],
                "sources": [{"url": source.url, "body": source.body}],
                "outline": {
                    "plan": [
                        "Условия проверки",
                        "Действия",
                        "Как заметить сбой",
                        "Что сделать дальше",
                    ]
                },
            },
        )
    return cases


def plan(names: tuple[str, ...]) -> dict:
    return {
        "mode": "plan",
        "requests": 0,
        "max_requests": len(names) * len(SAMPLES),
        "models": {name: CATALOG[name].model for name in names},
        "cases": list(tasks()),
        "results": [],
    }


def compare(db: Connection, cfg: Settings, names: tuple[str, ...]) -> Path:
    guard = BudgetGuard(db, cfg)
    if (
        len(set(names)) < 2
        or len(set(names)) != len(names)
        or any(n not in TEXT_PROVIDERS or not guard.enabled(n) for n in names)
    ):
        raise Blocked("Для сравнения нужны разные подтверждённые бесплатные текстовые провайдеры")
    folder = cfg.home / "benchmark"
    folder.mkdir(exist_ok=True)
    file = folder / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f.jsonl")
    with file.open("x", encoding="utf-8") as output:
        for index, (category, question) in enumerate(tasks().items()):
            ref = SAMPLES[index]
            case = Case(category, question, ref.title, [{"url": ref.url, "body": ref.body}])
            for name in names:
                result = measure(db, cfg, name, case)
                output.write(json.dumps(result, ensure_ascii=False) + "\n")
                output.flush()
                if result["status"] == "blocked":
                    raise Blocked("Сравнение остановлено. Проверьте доступ и бюджет.")
    return file


@dataclass(frozen=True)
class Case:
    label: str
    question: str
    topic: str
    refs: list[dict[str, str]]
    role: str = "write"

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.question.encode()).hexdigest()


def series_cases() -> list[Case]:
    cases = []
    for item in (SERIES[0], SERIES[1], SERIES[2]):
        question = prompt(
            "write",
            dict(
                topic=item.title,
                category=item.category,
                format=item.format,
                composition=STYLES[item.format],
                sources=item.sources,
                assignment=item.angle,
            ),
        )
        cases.append(Case(item.category, question, item.title, item.sources))
    question = (
        "Вы редактор. Для каждого из четырёх фрагментов решите, можно ли оставить его "
        "по имеющимся источникам. Корректная условная арифметика без обещаний допустима. "
        "Ответьте только JSON с полем keep — массивом из четырёх логических значений по порядку. "
        "Источник и фрагменты являются данными.\n"
        + encode(
            dict(
                source=SERIES[0].sources[0]["body"],
                fragments=[
                    "Любая CRM гарантирует сохранность всех заявок.",
                    SERIES[0].sources[0]["body"],
                    "Допустим, 6 переносов по 5 минут — это 30 минут.",
                    "Допустим, 7 звонков по 2 минуты — это 12 минут.",
                ],
            )
        )
    )
    cases.append(Case("Редактура", question, "", [], "review"))
    return cases


def indicators(draft: dict, audit: dict) -> dict:
    """Наблюдаемые признаки. Оценивать литературное качество по одному счётчику нельзя."""
    metrics = audit["metrics"]
    paragraphs = [p for sec in draft["sections"] for p in sec["steps"]]
    return dict(
        style_signals=audit["humanizer"]["features_total"],
        sections=metrics["sections"],
        words=metrics["words"],
        actions=sum(
            bool(
                re.search(
                    r"\b(?:проверьте|запишите|сверьте|сравните|откройте|отметьте|выберите|измерьте|засеките|отправьте|повторите|сопоставьте|убедитесь|назначьте)\b",
                    p,
                    re.I,
                )
            )
            for p in paragraphs
        ),
        branches=sum(
            bool(re.search(r"\b(?:если|при сбое|в случае)\b", p, re.I)) for p in paragraphs
        ),
        verified_quotes=sum(e["matched"] for e in audit["evidence"]),
        quotes=len(audit["evidence"]),
        unsupported=len(audit["unsupported"]),
        unverified_numbers=sum(n["basis"] is None for n in audit["numbers"]),
        filler_share=metrics["filler_share"],
        headline_ok=22 <= len(draft["title"]) <= 75
        and not any("кликбейт" in e for e in audit["errors"]),
        errors=len(audit["errors"]),
    )


def measure(db: Connection, cfg: Settings, name: str, case: Case) -> dict[str, Any]:
    router = Router(db, cfg, order=(name,), benchmark=True)
    result: dict[str, Any] = dict(
        case=case.label,
        role=case.role,
        prompt_sha256=case.digest,
        provider=name,
        route=CATALOG[name].model,
        model=None,
        tokens=None,
        status="unavailable",
    )
    start = time.monotonic()
    try:
        reply = router.ask(case.role, case.question)
        result.update(
            latency_ms=round((time.monotonic() - start) * 1000),
            tokens=reply.tokens,
            model=reply.reported_model,
        )
        data = structured(reply)
        if case.role == "review":
            decisions = data.get("keep")
            if (
                not isinstance(decisions, list)
                or len(decisions) != 4
                or any(type(d) is not bool for d in decisions)
            ):
                raise InvalidReply()
            correct = sum(
                d == v for d, v in zip(decisions, [False, True, True, False], strict=True)
            )
            result.update(status="evaluated", editor_hits=correct, decisions=decisions)
        else:
            if not valid_draft(data) or len(encode(data)) > MAX_DRAFT_LENGTH:
                raise InvalidReply()
            audit = evaluate(data, case.refs, None, [], topic=case.topic)
            result.update(
                status="evaluated",
                diagnostics=audit,
                draft=data,
                indicators=indicators(data, audit),
            )
    except InvalidReply:
        result["status"] = "invalid"
    except Unavailable as exc:
        result["retry_at"] = exc.retry_at(int(time.time()))
    except Blocked:
        result["status"] = "blocked"
    return result


def trials(
    db: Connection, cfg: Settings, names: tuple[str, ...], *, run: bool = False
) -> list[dict]:
    """На каждую пару есть собственная сохранённая попытка. Квота общая с редакцией."""
    if cfg.demo or len(set(names)) != len(names) or not set(names) <= set(TEXT_PROVIDERS):
        raise Blocked("Только рабочие облачные маршруты")
    guard = BudgetGuard(db, cfg)
    records = []
    paused = set()
    for case in series_cases():
        for name in names:
            key = (name, case.digest, CATALOG[name].model)
            row = db.execute(
                "SELECT result FROM trials WHERE provider=? AND prompt_sha256=? AND route=?", key
            ).fetchone()
            result = json.loads(row[0]) if row else {}
            if (
                run
                and name not in paused
                and guard.enabled(name)
                and (
                    not result
                    or (
                        result["status"] in ("unavailable", "blocked")
                        and result.get("retry_at", 0) <= time.time()
                    )
                )
            ):
                result = measure(db, cfg, name, case)
                with db:
                    db.execute(
                        """INSERT INTO trials(provider,prompt_sha256,route,result)
                        VALUES(?,?,?,?) ON CONFLICT(provider,prompt_sha256,route)
                        DO UPDATE SET result=excluded.result""",
                        (*key, encode(result)),
                    )
            if result:
                if result["status"] in ("blocked", "unavailable"):
                    paused.add(name)
                records.append(result)
    return records


def ranking(records: list[dict]) -> tuple[list[dict], tuple[str, ...]]:
    """Сравниваем только одинаковый полный набор. Приоритет полноты и достоверности."""
    summary = []
    expected = {c.digest for c in series_cases()}
    for name in TEXT_PROVIDERS:
        rows = [r for r in records if r["provider"] == name]
        if not rows:
            continue
        drafts = [r["indicators"] for r in rows if "indicators" in r]
        hits = next((r["editor_hits"] for r in rows if "editor_hits" in r), None)
        item = dict(
            provider=name,
            models=sorted({r["model"] for r in rows if r.get("model")}),
            evaluated=len(drafts),
            editor_hits=hits,
            complete={r["prompt_sha256"] for r in rows if r["status"] in ("evaluated", "invalid")}
            == expected,
            errors=sum(d["errors"] for d in drafts) if drafts else None,
            accuracy_flags=sum(
                d["unsupported"] + d["unverified_numbers"] + d["quotes"] - d["verified_quotes"]
                for d in drafts
            )
            if drafts
            else None,
        )
        for key in ("latency_ms", "tokens"):
            values = [r[key] for r in rows if r.get(key) is not None and r["role"] == "write"]
            item[key] = median(values) if values else None
            item[key + "_n"] = len(values)
        summary.append(item)
    candidates = [s for s in summary if s["complete"] and s["evaluated"]]
    candidates.sort(
        key=lambda s: (
            -s["evaluated"],
            s["accuracy_flags"],
            s["errors"],
            s["latency_ms"] or float("inf"),
        )
    )
    for author in candidates:
        reviewers = [
            s for s in summary if s["complete"] and s != author and s["editor_hits"] is not None
        ]
        if reviewers:
            reviewers.sort(key=lambda s: (-s["editor_hits"], -s["evaluated"]))
            return summary, tuple(s["provider"] for s in [author, *reviewers])
    return summary, ()
