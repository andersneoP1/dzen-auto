"""Независимые команды выпуска. Ни одна не отправляет статью в Дзен."""

import argparse
import json
import sys
import time
from contextlib import closing, nullcontext
from sqlite3 import Connection, Row

from ..config import Settings, load
from ..db import connect
from ..queue import Blocked, Deferred
from ..runtime.instance import Instance
from . import editions as ed
from . import releases as rel
from .settings import effective


def arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m dzen.automation", description="Пульт автора")
    parser.add_argument("--demo", action="store_true", help="Только локальные примеры")
    commands = parser.add_subparsers(dest="command", required=True)
    view = commands.add_parser("calendar")
    view.add_argument("--start", default="2000-01-01")
    view.add_argument("--end", default="2100-01-01")
    for action in (
        "prepare",
        "show",
        "preview",
        "history",
        "edit",
        "rewrite",
        "review",
        "approve",
        "reject",
        "queue",
        "unqueue",
        "handoff",
        "simulate",
        "recover",
        "studio",
    ):
        sub = commands.add_parser(action)
        sub.add_argument("id", type=int)
        if action in ("prepare", "show", "preview", "history"):
            continue
        sub.add_argument("revision", type=int, help="Номер состояния из show")
        if action == "edit":
            sub.add_argument(
                "field", help="title, description, cta, comment, ссылка (link) или 1.0, 1.1…"
            )
            sub.add_argument("text", nargs="?", default="")
        elif action in ("approve", "reject", "rewrite"):
            sub.add_argument("note", help="Авторский вклад, причина отказа или задание редактору")
        elif action == "queue":
            sub.add_argument("when", help="ГГГГ-ММ-ДД ЧЧ:ММ МСК или now")
        elif action == "studio":
            sub.add_argument(
                "state", choices=["studio_draft", "processing", "scheduled", "blocked", "published"]
            )
            sub.add_argument("--checked", action="store_true", required=True)
            sub.add_argument("--url", default="")
            sub.add_argument("--when", help="Время в Студии, по умолчанию МСК")
    return parser


def output(row: Row) -> dict:
    item = dict(row)
    if "draft" in item:
        item["draft"] = json.loads(item["draft"])
    for k in ("at", "moment", "due", "published", "updated", "checked"):
        if item.get(k):
            item[k] = rel.local(item[k]).isoformat()
    return item


def execute(args: argparse.Namespace, db: Connection, cfg: Settings) -> object:
    cmd = args.command
    if cmd == "calendar":
        return [
            output(row)
            for row in rel.calendar(db, rel.parse_date(args.start), rel.parse_date(args.end))
        ]
    aid = args.id
    if cmd == "prepare":
        return output(ed.prepare(db, cfg, aid))
    if cmd == "show":
        return output(ed.get(db, aid))
    if cmd == "history":
        return {
            name: [
                output(r)
                for r in db.execute(
                    f"SELECT * FROM {name} WHERE article_id=? ORDER BY rowid", (aid,)
                )
            ]
            for name in ("publication_events", "editions", "edition_reviews", "rewrite_requests")
        }
    if cmd == "preview":
        return str(rel.preview(db, cfg, aid))
    rev = args.revision
    if cmd == "edit":
        draft = json.loads(ed.get(db, aid)["draft"])
        if args.field != "link":
            draft = ed.revised(draft, args.field, args.text)
        row = ed.edit_draft(db, cfg, aid, rev, draft, refresh_link=args.field == "link")
    elif cmd == "rewrite":
        row = ed.request_rewrite(db, aid, rev, args.note)
    elif cmd == "review":
        if ed.get(db, aid)["state"] != "review":
            rev = ed.request_review(db, aid, rev)["revision"]
        row = ed.review_copy(db, cfg, aid, rev)
    elif cmd in ("approve", "reject"):
        row = ed.decide(db, cfg, aid, rev, cmd == "approve", args.note)
    elif cmd in ("queue", "unqueue"):
        due = None
        if cmd == "queue":
            due = int(time.time()) if args.when == "now" else rel.parse_date(args.when)
        row = rel.schedule_release(db, cfg, aid, rev, due)
    elif cmd in ("handoff", "simulate"):
        row = rel.dispatch(db, cfg, aid, rev, test=cmd == "simulate")
        if row["state"] == "handoff":
            return {
                **output(row),
                "folder": str(cfg.home / "handoff" / str(aid) / row["fingerprint"]),
            }
    elif cmd == "recover":
        row = rel.reconcile(db, cfg, aid, rev)
    elif cmd == "studio":
        row = rel.verify_studio(
            db,
            cfg,
            aid,
            rev,
            args.state,
            checked=args.checked,
            url=args.url,
            moment=rel.parse_date(args.when) if args.when else None,
        )
    else:
        raise Blocked("Неизвестная команда")
    return output(row)


def main() -> int:
    args = arguments().parse_args()
    try:
        cfg = load(args.demo)
        lock = Instance(cfg.home) if args.command == "review" else nullcontext()
        with lock, closing(connect(cfg.home)) as db:
            result = execute(args, db, effective(db, cfg))
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (Blocked, Deferred) as exc:
        print(str(exc) or "Повторите позже", file=sys.stderr)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print("Ошибка", type(exc).__name__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
