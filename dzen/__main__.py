import argparse
import json
import logging
import sqlite3
import sys
import time
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from . import benchmark
from .config import Settings, load
from .db import backup, connect
from .demo import SampleWriter, seed
from .editorial import article, prepare
from .pipeline import demo, produce
from .providers import TEXT_PROVIDERS, Router, Unavailable
from .publishing import export
from .quality import process, report
from .queue import MOSCOW, Blocked, enqueue, schedule, work
from .research import collect, plan, scan
from .visuals import attach, concepts, files, illustrate


def handle(db: sqlite3.Connection, cfg: Settings, kind: str, data: dict[str, Any]) -> None:
    if kind == "produce":
        produce(db, cfg, data["slot"])
        return
    if kind == "check":
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise Blocked("Ошибка БД")
        return
    raise Blocked("Обработчик не зарегистрирован")


def run(args: argparse.Namespace, cfg: Settings, db: sqlite3.Connection) -> int:
    cmd = args.command
    if cmd == "benchmark":
        print(benchmark.compare(db, cfg, tuple(args.providers)))
    elif cmd == "articles":
        for row in db.execute("""SELECT a.id,t.slot,t.title,a.state,a.revisions,a.quality,
            count(m.id) AS images,case when a.state='accepted' and count(m.id)<2 then 'visual'
            when a.state='accepted' then 'export' else null end AS next
            FROM articles a JOIN topics t ON t.id=a.topic_id LEFT JOIN assets m ON m.article_id=a.id
            GROUP BY a.id ORDER BY a.id DESC LIMIT 50"""):
            print(json.dumps(dict(row), ensure_ascii=False))
    elif cmd == "demo":
        print(demo(db, cfg))
    elif cmd == "report":
        print(json.dumps(report(db, args.id), ensure_ascii=False, indent=2))
    elif cmd == "export":
        print(export(db, cfg, args.id))
    elif cmd in ("preview", "build"):
        from .preview import build

        folder = build(db, cfg)
        if cmd == "build":
            print(folder / "index.html")
            return 0
        handler = partial(SimpleHTTPRequestHandler, directory=str(folder))
        with ThreadingHTTPServer(("127.0.0.1", 8765), handler) as server:
            print("http://127.0.0.1:8765/", flush=True)
            server.serve_forever()
    elif cmd == "visual":
        print(illustrate(db, cfg, args.id))
        print("Готово", len(files(db, cfg, args.id)), "из 2")
    elif cmd == "import-image":
        brief = next(b for b in concepts(article(db, args.id)) if b.role == args.role)
        print(
            attach(
                db,
                cfg,
                args.id,
                replace(brief, alt=args.alt),
                args.path.read_bytes(),
                "codex",
                rights=args.rights_confirmed,
            )
        )
    elif cmd == "quality":
        if cfg.demo:
            seed(db)
        aid = process(
            db,
            SampleWriter() if cfg.demo else Router(db, cfg),
            args.slot,
            demo=cfg.demo,
            lt=cfg.languagetool,
            semantic=cfg.semantic,
        )
        print(aid, "accepted")
    elif cmd == "draft":
        if cfg.demo:
            seed(db)
        aid = prepare(db, SampleWriter() if cfg.demo else Router(db, cfg), args.slot, demo=cfg.demo)
        print(aid, article(db, aid)["state"])
    elif cmd == "source":
        print(collect(db, args.title, args.url, cfg))
    elif cmd == "scan":
        results = scan(db, cfg.feeds, cfg)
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
            "SELECT id,unique_key,kind,state,attempts,scheduled,due,completed,error FROM jobs ORDER BY id DESC LIMIT 50"
        ):
            item = dict(row)
            for field in ("scheduled", "due", "completed"):
                if item[field]:
                    item[field] = datetime.fromtimestamp(item[field], MOSCOW).isoformat()
            print(json.dumps(item))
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
        print(schedule(db, cfg.daily, datetime.now(MOSCOW)))
    elif cmd in ("work", "serve"):
        while True:
            if cmd == "serve":
                schedule(db, cfg.daily, datetime.now(MOSCOW))
            result = work(db, lambda k, p: handle(db, cfg, k, p), interval=cfg.interval)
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
    sub.add_parser("demo")
    compare = sub.add_parser("benchmark", help="Сравнить генерацию на общих заданиях")
    compare.add_argument("--providers", choices=TEXT_PROVIDERS, nargs="+", default=TEXT_PROVIDERS)
    compare.add_argument(
        "--run", action="store_true", help="Использовать подтверждённые бесплатные квоты"
    )
    for command in ("export", "report"):
        package = sub.add_parser(command)
        package.add_argument("id", type=int)
        package.add_argument("--demo", action="store_true")
    for route in ("preview", "build", "articles"):
        sub.add_parser(route).add_argument("--demo", action="store_true")
    visual = sub.add_parser("visual")
    visual.add_argument("id", type=int)
    visual.add_argument("--demo", action="store_true")
    intake = sub.add_parser("import-image")
    intake.add_argument("id", type=int)
    intake.add_argument("role", choices=("cover", "detail"))
    intake.add_argument("path", type=Path)
    intake.add_argument("--alt", required=True)
    intake.add_argument("--rights-confirmed", action="store_true", required=True)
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
    if args.command == "benchmark" and not args.run:
        print(json.dumps(benchmark.plan(tuple(args.providers)), ensure_ascii=False, indent=2))
        return 0
    try:
        cfg = load(args.command == "demo" or getattr(args, "demo", False))
        if args.command == "backup":
            uri = (cfg.home / "editor.sqlite3").as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                return run(args, cfg, db)
        with closing(connect(cfg.home)) as db:
            logging.getLogger("httpx").setLevel(logging.WARNING)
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
    except Unavailable as exc:
        print(str(exc) or "Внешний сервис временно недоступен", file=sys.stderr)
    except Blocked as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print("Ошибка", type(exc).__name__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
