import argparse
import json
import logging
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime
from logging.handlers import RotatingFileHandler
from typing import Any

from .config import Settings, load
from .db import backup, connect
from .demo import SampleWriter, seed
from .editorial import article, prepare
from .providers import Router
from .quality import process
from .queue import Blocked, enqueue, schedule, work
from .research import collect, plan, scan


def handle(db: sqlite3.Connection, cfg: Settings, kind: str, data: dict[str, Any]) -> None:
    if kind == "check":
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise Blocked("Ошибка БД")
        return
    raise Blocked("Обработчик не зарегистрирован")


def run(args: argparse.Namespace, cfg: Settings, db: sqlite3.Connection) -> int:
    cmd = args.command
    if cmd == "quality":
        if cfg.demo:
            seed(db)
        aid = process(
            db,
            SampleWriter() if cfg.demo else Router(db, cfg),
            args.slot,
            demo=cfg.demo,
            lt=cfg.languagetool,
        )
        print(aid, "accepted")
    elif cmd == "draft":
        if cfg.demo:
            seed(db)
        aid = prepare(db, SampleWriter() if cfg.demo else Router(db, cfg), args.slot, demo=cfg.demo)
        print(aid, article(db, aid)["state"])
    elif cmd == "source":
        print(collect(db, args.title, args.url))
    elif cmd == "scan":
        results = scan(db, cfg.feeds)
        print(results)
        return int(not results.get("feeds"))
    elif cmd == "plan":
        print(json.dumps(plan(db), ensure_ascii=False, indent=2))
    elif cmd == "usage":
        for row in db.execute(
            "SELECT provider,model,outcome,count(*) AS calls,sum(tokens) AS tokens FROM usage GROUP BY provider,model,outcome"
        ):
            print(json.dumps(dict(row)))
    elif cmd == "qwen":
        print(
            Router(db, cfg)
            .ask(
                "notes",
                "Назови кратко по-русски два вопроса владельцу бизнеса перед внедрением CRM.",
            )
            .text
        )
    elif cmd == "init":
        print("Схема", db.execute("PRAGMA user_version").fetchone()[0])
    elif cmd == "backup":
        print(backup(db, cfg.home))
    elif cmd == "status":
        for row in db.execute(
            "SELECT id,kind,state,attempts,due,error FROM jobs ORDER BY id DESC LIMIT 50"
        ):
            print(json.dumps(dict(row)))
    elif cmd == "check":
        enqueue(db, "check", f"check-{time.time_ns()}", {})
    elif cmd == "retry":
        with db:
            if not db.execute(
                "UPDATE jobs SET state='ready',due=0,attempts=0,error=NULL WHERE id=? AND state='failed'",
                (args.id,),
            ).rowcount:
                raise Blocked("Нет такой остановленной задачи")
    elif cmd == "schedule":
        print(schedule(db, cfg.daily, datetime.now()))
    elif cmd in ("work", "serve"):
        while True:
            if cmd == "serve":
                schedule(db, cfg.daily, datetime.now())
            result = work(db, lambda k, p: handle(db, cfg, k, p))
            if cmd == "work":
                print(result or "Пусто")
                return int(result not in (None, "done"))
            if not result:
                time.sleep(20)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dzen", description="Локальная редакция")
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd in (
        "scan",
        "plan",
        "usage",
        "qwen",
        "init",
        "backup",
        "status",
        "check",
        "schedule",
        "work",
        "serve",
    ):
        sub.add_parser(cmd)
    quality = sub.add_parser("quality")
    quality.add_argument("slot")
    quality.add_argument("--demo", action="store_true")
    draft = sub.add_parser("draft")
    draft.add_argument("slot")
    draft.add_argument("--demo", action="store_true")
    source = sub.add_parser("source")
    source.add_argument("title")
    source.add_argument("url")
    sub.add_parser("retry").add_argument("id", type=int)
    args = parser.parse_args()
    try:
        cfg = load(getattr(args, "demo", False))
        with closing(connect(cfg.home)) as db:
            logging.basicConfig(
                level=logging.INFO,
                format="%(asctime)s %(message)s",
                handlers=[
                    RotatingFileHandler(
                        cfg.home / "editor.log", maxBytes=500000, backupCount=3, encoding="utf-8"
                    )
                ],
            )
            return run(args, cfg, db)
    except KeyboardInterrupt:
        return 130
    except Blocked as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print("Ошибка", type(exc).__name__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
