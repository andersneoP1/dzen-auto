"""Контрольный выпуск. Только локальные файлы и разрешённые вызовы обычной редакции."""

import argparse
import logging
import sqlite3
import time
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection

import httpx

from .assignments import CONTROL, FOLDER, pin, series_accounts
from .config import ROOT, Settings, load, valid_routes
from .db import backup, connect
from .editorial import article
from .providers import InvalidReply, Router
from .quality import MAX_REVISIONS, process
from .queue import MOSCOW, Blocked, Deferred
from .runtime.instance import Instance, active, read_json, write_json
from .visuals import files, illustrate, inspect_images

SCOPE = "013"


def settings(owner: Settings, home: Path) -> Settings:
    if (
        owner.demo
        or home.resolve().is_relative_to(owner.home.resolve())
        or owner.home.resolve().is_relative_to(home.resolve())
    ):
        raise Blocked("Для проверки нужна отдельная папка")
    cfg = series_accounts(owner)
    return replace(
        cfg,
        home=home,
        scope=SCOPE,
        quota_history=owner.home / "editor.sqlite3",
        telegram_enabled=False,
        feeds=(),
        inspect_visuals=cfg.ollama,
    )


def waiting(exc: Deferred) -> str:
    due = datetime.fromtimestamp(exc.retry_at(int(time.time())), MOSCOW)
    return "Пауза провайдера или лимит до " + due.strftime("%d.%m %H:%M:%S МСК")


def run(db: Connection, cfg: Settings) -> dict[str, str]:
    if cfg.scope != SCOPE or cfg.demo or cfg.telegram_enabled or not cfg.quota_history:
        raise Blocked("Нужны изолированные настройки проверки")
    if db.execute(
        "SELECT 1 FROM topics WHERE slot IS NULL OR slot NOT IN (?,?,?)",
        tuple(x.slot for x in CONTROL),
    ).fetchone():
        raise Blocked("Посторонние задания в проверочной базе")
    reasons: dict[str, str] = {}
    pending = []
    with httpx.Client(timeout=18, trust_env=False) as client:
        for item in CONTROL:
            try:
                pin(db, cfg, item, client)
                pending.append(item)
                print(item.slot, "источники закреплены", flush=True)
            except (Blocked, ValueError, httpx.HTTPError, OSError) as exc:
                reasons[item.slot] = "Не удалось подтвердить первоисточники · " + type(exc).__name__
                print(item.slot, reasons[item.slot], flush=True)

    # При возобновлении после сбоя формата можно использовать уже полученное
    # сравнение 007.2. Порядок эксперимента не изменяет настройки очереди.
    order = None
    if db.execute(
        "SELECT 1 FROM usage WHERE scope=? AND outcome='invalid_schema'", (SCOPE,)
    ).fetchone():
        saved = read_json(cfg.quota_history.parent / FOLDER / "benchmark.json").get("order")
        if (
            isinstance(saved, list)
            and all(isinstance(n, str) for n in saved)
            and valid_routes(tuple(saved))
        ):
            selected = tuple(n for n in saved if n in cfg.confirmed)
            if len(selected) >= 2:
                order = selected
    writer = Router(db, cfg, order=order)
    for _ in range(MAX_REVISIONS + 1):
        if not pending:
            break
        # После первого круга ограниченную квоту прежде всего получают
        # незавершённые материалы с наименьшим объёмом текста.
        lengths = dict(
            db.execute(
                """SELECT t.slot,coalesce(length(a.draft),0) FROM topics t
                   JOIN articles a ON a.topic_id=t.id"""
            )
        )
        pending.sort(key=lambda item: lengths.get(item.slot, 0))
        next_pass = []
        for item in pending:
            step = "Текст"
            try:
                if not writer.can_pair():
                    raise Blocked("Нет независимой пары")
                aid = process(
                    db,
                    writer,
                    item.slot,
                    lt=cfg.languagetool,
                    semantic=cfg.semantic,
                    single_pass=True,
                )
                if article(db, aid)["state"] == "revision":
                    next_pass.append(item)
                    print(item.slot, "на доработке", flush=True)
                    continue
                step = "Иллюстрации"
                illustrate(db, cfg, aid)
                if len(files(db, cfg, aid)) != 2:
                    reasons[item.slot] = "Нет двух подтверждённых иллюстраций"
                elif not inspect_images(db, cfg, aid):
                    reasons[item.slot] = "Нет положительного заключения по обоим кадрам"
            except InvalidReply:
                reasons[item.slot] = step + " · неверная структура ответа"
            except Deferred as exc:
                reasons[item.slot] = step + " · " + waiting(exc)
            except Blocked as exc:
                reasons[item.slot] = step + " · " + str(exc)
            print(item.slot, reasons.get(item.slot, "готово к вычитке"), flush=True)
        pending = next_pass
    return reasons


def main() -> int:
    parser = argparse.ArgumentParser(description="Три статьи для локальной вычитки TASK-013")
    parser.add_argument(
        "--owner-root", type=Path, default=ROOT, help="Установка с сохранённым выбором аккаунтов"
    )
    parser.add_argument("--report-only", action="store_true", help="Пересобрать отчёт без сети")
    args = parser.parse_args()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    owner = load(root=args.owner_root)
    cfg = settings(owner, ROOT / "var" / "task-013")
    if not args.report_only and (active(owner.home) or active(owner.home / FOLDER, "worker")):
        raise Blocked("Работает другой обработчик")
    with Instance(cfg.home), closing(connect(cfg.home)) as db:
        path = cfg.home / "progress.json"
        if not args.report_only:
            backup(db, cfg.home)
            reasons = run(db, cfg)
            write_json(path, reasons)
        else:
            reasons = read_json(path)
        from .review013 import build

        print(build(db, cfg, owner.home / FOLDER, reasons))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, Blocked, OSError, sqlite3.Error) as exc:
        raise SystemExit(str(exc) if isinstance(exc, Blocked) else type(exc).__name__) from None
