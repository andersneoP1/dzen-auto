"""Запуск серии 007.2 после мастера. Никаких действий на площадке."""

import argparse
import json
import logging
import sqlite3
import sys
import time
import webbrowser
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection

import httpx

from .assignments import SERIES, pin
from .benchmark import ranking, trials
from .config import Settings, load
from .db import backup, connect
from .editorial import prepare
from .providers import CATALOG, TEXT_PROVIDERS, BudgetGuard, InvalidReply, Router, Unavailable
from .quality import process
from .queue import MOSCOW, Blocked, Deferred
from .review import FOLDER, SCOPE, build
from .runtime.instance import Instance
from .visuals import files, illustrate, inspect_images


def settings(cfg: Settings) -> Settings:
    handoff = cfg.home / FOLDER / "setup.json"
    if cfg.demo or not handoff.is_file():
        raise Blocked("Для запуска завершите настройку через setup_keys.bat")
    data = json.loads(handoff.read_text(encoding="utf-8"))
    names = data["selected"]
    if not isinstance(names, list) or any(n not in (*TEXT_PROVIDERS, "cloudflare") for n in names):
        raise Blocked("Ошибка настроек серии")
    return replace(cfg, scope=SCOPE, confirmed=cfg.confirmed.intersection(names))


@contextmanager
def worker(folder: Path) -> Iterator[None]:
    """Блокировка освобождается ОС даже при аварийном завершении процесса."""
    folder.mkdir(exist_ok=True, parents=True)
    with (folder / "worker.lock").open("a+b") as lock:
        try:
            if sys.platform == "win32":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Blocked("Серия уже выполняется") from None
        yield


def run_once(db: Connection, cfg: Settings) -> tuple[Path, int | None]:
    if cfg.demo or cfg.scope != SCOPE:
        raise Blocked("Серия требует подтверждений мастера")
    guard = BudgetGuard(db, cfg)
    names = tuple(n for n in TEXT_PROVIDERS if guard.enabled(n))
    reasons: list[str] = []
    waits: list[int] = []
    active = []
    with httpx.Client(timeout=18, trust_env=False) as client:
        for item in SERIES:
            try:
                pin(db, cfg, item, client)
                prepare(db, Router(db, cfg), item.slot, notes_only=True)
                active.append(item)
            except (Blocked, ValueError):
                reasons.append(f"Проверьте источники материала {item.slot[-2:]}.")
            except (httpx.HTTPError, OSError):
                reasons.append(f"Не удалось загрузить источник материала {item.slot[-2:]}.")
    if len(names) < 2:
        reasons.append(
            "Для независимой редакции нужны два подтверждённых облачных текстовых провайдера."
        )
    valid_cases = all(item in active for item in SERIES[:3])
    records = trials(db, cfg, names, run=valid_cases)
    if valid_cases:
        waits.extend(r["retry_at"] for r in records if r["status"] == "unavailable")
    _, order = ranking(records)
    if not order and len(names) >= 2:
        reasons.append(
            "Для выбора пары не хватает сопоставимых ответов. См. результаты эксперимента."
        )
    if not (cfg.cf_rights and guard.enabled("cloudflare")):
        reasons.append(
            "Автоматическая генерация иллюстраций выключена. Нужны Workers AI Free и подтверждение прав."
        )
    elif not db.execute(
        """SELECT 1 FROM usage WHERE scope=? AND provider='cloudflare'
           AND outcome='ok' AND task IN ('discover','cover','detail')""",
        (SCOPE,),
    ).fetchone():
        try:
            if CATALOG["cloudflare"].model not in guard.discover("cloudflare"):
                reasons.append("В каталоге Workers AI не найдена модель FLUX.1 schnell.")
                cfg = replace(cfg, cf_rights=False)
        except InvalidReply:
            reasons.append("Не удалось разобрать каталог Workers AI.")
            cfg = replace(cfg, cf_rights=False)
        except Unavailable as exc:
            waits.append(exc.retry_at(int(time.time())))
            cfg = replace(cfg, cf_rights=False)
        except Blocked:
            reasons.append("Проверьте разрешения Workers AI.")
            cfg = replace(cfg, cf_rights=False)
    if db.execute("SELECT 1 FROM usage WHERE outcome='budget_violation'").fetchone():
        reasons.append("Budget Guard остановил запросы. Проверьте стоимость и аккаунт.")
        order = ()
        waits.clear()
    writer = Router(db, cfg, order=order)
    for item in active:
        state = db.execute(
            """SELECT a.state FROM articles a JOIN topics t ON t.id=a.topic_id
                            WHERE t.slot=?""",
            (item.slot,),
        ).fetchone()
        if state["state"] != "accepted" and (not order or not valid_cases):
            continue
        try:
            aid = process(db, writer, item.slot, lt=cfg.languagetool, semantic=cfg.semantic)
            illustrate(db, cfg, aid)
            if len(files(db, cfg, aid)) == 2 and not inspect_images(db, cfg, aid):
                reasons.append(
                    f"Материал {item.slot[-2:]} — проверьте соответствие кадра теме и дефекты."
                )
            if len(files(db, cfg, aid)) != 2 and cfg.cf_rights and guard.enabled("cloudflare"):
                reasons.append(f"Материал {item.slot[-2:]} ожидает обе иллюстрации.")
        except InvalidReply:
            reasons.append(f"Материал {item.slot[-2:]} — неверная структура ответа. Этап сохранён.")
        except Deferred as exc:
            waits.append(exc.retry_at(int(time.time())))
        except Blocked:
            reasons.append(f"Материал {item.slot[-2:]} требует проверки допуска, прав или доступа.")
    if db.execute("SELECT 1 FROM usage WHERE outcome='budget_violation'").fetchone():
        waits.clear()
        if not any("Budget Guard" in message for message in reasons):
            reasons.append("Budget Guard остановил запросы. Проверьте стоимость и аккаунт.")
    due = min(waits, default=None)
    retry = datetime.fromtimestamp(due, MOSCOW).strftime("%H:%M:%S %d.%m.%Y") if due else None
    return build(db, cfg, reasons=reasons, retry=retry), due


def main() -> int:
    parser = argparse.ArgumentParser(description="Сравнить модели и подготовить пять материалов")
    parser.add_argument("--watch", action="store_true", help="Возобновлять по окончании паузы")
    parser.add_argument("--open", action="store_true", help="Открыть локальный отчёт")
    parser.add_argument(
        "--report-only", action="store_true", help="Пересобрать отчёт без сетевых вызовов"
    )
    args = parser.parse_args()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        cfg = load()
        folder = cfg.home / FOLDER
        with Instance(cfg.home), worker(folder), closing(connect(cfg.home)) as db:
            if not args.report_only:
                backup(db, cfg.home)
            opened = False
            while True:
                if args.report_only:
                    path = build(
                        db, settings(cfg) if (folder / "setup.json").is_file() else cfg, reasons=[]
                    )
                    due = None
                else:
                    current = settings(load())
                    if current.home != cfg.home:
                        raise Blocked("Рабочий каталог изменился. Перезапустите мастер.")
                    changed = (folder / "setup.json").stat().st_mtime_ns
                    path, due = run_once(db, current)
                print(path, flush=True)
                if args.open and (not opened or due is None):
                    webbrowser.open_new_tab(path.as_uri())
                    opened = True
                if due is None or not args.watch:
                    break
                while time.time() < due:
                    time.sleep(max(0.1, min(15, due - time.time())))
                    if (folder / "setup.json").stat().st_mtime_ns != changed:
                        break
        return 0
    except KeyboardInterrupt:
        return 130
    except (Blocked, ValueError, KeyError, OSError, sqlite3.Error) as exc:
        print(
            "Серия остановлена.",
            str(exc) if isinstance(exc, Blocked) else type(exc).__name__,
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
