"""Сравнение генерации на одних и тех же открытых заданиях без публикации."""

import hashlib
import json
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import Connection
from typing import Any

from .config import Settings
from .editorial import FORMATS, STYLES, encode, prompt, structured, valid_draft
from .privacy import PRIVATE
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
            for name in names:
                router = Router(db, replace(cfg, confirmed=frozenset({name})))
                result: dict[str, Any] = {
                    "case": category,
                    "prompt_sha256": hashlib.sha256(question.encode()).hexdigest(),
                    "provider": name,
                    "route": CATALOG[name].model,
                    "model": None,
                    "tokens": None,
                    "status": "unavailable",
                }
                start = time.monotonic()
                try:
                    reply = router.ask("write", question)
                    result.update(
                        latency_ms=round((time.monotonic() - start) * 1000),
                        tokens=reply.tokens,
                        model=reply.reported_model,
                    )
                    if PRIVATE.search(reply.text):
                        raise InvalidReply()
                    data = structured(reply)
                    if not valid_draft(data) or len(encode(data)) > 7500:
                        raise InvalidReply()
                    audit = evaluate(
                        data, [{"url": ref.url, "body": ref.body}], None, [], topic=ref.title
                    )
                    result.update(status="evaluated", diagnostics=audit, draft=data)
                except InvalidReply:
                    result["status"] = "invalid"
                except Unavailable as exc:
                    result["retry_at"] = exc.retry_at(int(time.time()))
                except Blocked:
                    result["status"] = "blocked"
                    raise
                finally:
                    output.write(json.dumps(result, ensure_ascii=False) + "\n")
                    output.flush()
    return file
