"""Команды выпуска; publish-dzen явно отправляет согласованную статью в Студию."""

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
from ..runtime.snapshots import readonly
from ..studio import Mode
from ..studio.live import LiveOptions
from ..studio.publisher import permitted
from . import editions as ed
from . import releases as rel
from . import studio
from .settings import effective


def arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m dzen.automation", description="Пульт автора")
    parser.add_argument("--demo", action="store_true", help="Только локальные примеры")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "studio-work", help="Выполнить одну локальную проверку из очереди без генерации"
    )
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
        "publisher",
        "simulate",
        "recover",
        "studio",
        "draft-dzen",
        "publish-dzen",
        "attach-draft",
        "forget-empty-creation",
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
        elif action == "publisher":
            sub.add_argument("--mode", type=Mode, choices=list(Mode), default=Mode.DRY_RUN)
            sub.add_argument("--local-editor", action="store_true", help="DRAFT только в макете")
            sub.add_argument(
                "--enqueue", metavar="WHEN", help="Срок локальной проверки, МСК или now"
            )
            sub.add_argument("--simulate-at", metavar="WHEN", help="Имитация времени выхода, МСК")
        elif action == "attach-draft":
            sub.add_argument("url", help="URL существующего черновика нужного канала")
            sub.add_argument("--public-url", default="", help="Ссылка после отправки/модерации")
            sub.add_argument(
                "--checked",
                action="store_true",
                required=True,
                help="Владелец лично сверил принадлежность черновика",
            )
        elif action == "forget-empty-creation":
            sub.add_argument(
                "--checked-no-draft",
                action="store_true",
                required=True,
                help="Владелец проверил Студию: материал не был создан",
            )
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
    if cmd == "studio-work":
        return {"local_check": studio.work_one(db, cfg) or "idle", "external_changes": False}
    if cmd == "calendar":
        return [
            output(row)
            for row in rel.calendar(db, rel.parse_date(args.start), rel.parse_date(args.end))
        ]
    aid = args.id
    if cmd == "prepare":
        return output(ed.prepare(db, cfg, aid))
    if cmd == "show":
        row = ed.get(db, aid)
        return {
            **output(row),
            "local_checks": [
                {**output(check), "preview": studio.saved_preview(cfg, row, check)}
                for check in studio.checks(db, aid, row["revision"])
            ],
        }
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
        now = int(time.time())
        due = rel.parse_target(args.when, now) if cmd == "queue" else None
        row = rel.schedule_release(db, cfg, aid, rev, due, at=now)
    elif cmd == "publisher":
        now = int(time.time())
        simulate_at = rel.parse_date(args.simulate_at) if args.simulate_at is not None else None
        if args.enqueue is not None:
            job = studio.plan(
                db,
                cfg,
                aid,
                rev,
                args.mode,
                local_editor=args.local_editor,
                now=now,
                due=rel.parse_target(args.enqueue, now),
                simulate_at=simulate_at,
            )
            return {
                "job": job["id"],
                "state": job["state"],
                "due": rel.local(job["due"]).isoformat(),
            }
        return studio.run(
            db,
            cfg,
            aid,
            rev,
            args.mode,
            local_editor=args.local_editor,
            now=now,
            simulate_at=simulate_at,
        )
    elif cmd in ("handoff", "simulate"):
        row = rel.dispatch(db, cfg, aid, rev, test=cmd == "simulate")
        if row["state"] == "handoff":
            return {
                **output(row),
                "folder": str(cfg.home / "handoff" / str(aid) / row["fingerprint"]),
            }
    elif cmd in ("draft-dzen", "publish-dzen"):
        row = rel.dispatch(db, cfg, aid, rev, live=True, draft_only=cmd == "draft-dzen")
    elif cmd == "attach-draft":
        row = ed.get(db, aid)
        ed.expect(row, rev, {"sending", "uncertain", "processing"})
        if row["transport"] != "dzen":
            raise Blocked("Карточка не относится к реальной отправке")
        rel.check_approval(db, cfg, row)
        rel.live_publisher(db, cfg, row).attach(
            ed.package(db, cfg, row), args.url, link=args.public_url
        )
    elif cmd == "forget-empty-creation":
        row = ed.get(db, aid)
        ed.expect(row, rev, {"sending", "uncertain"})
        if row["transport"] != "dzen":
            raise Blocked("Нет браузерной операции для сброса")
        publisher = rel.live_publisher(db, cfg, row)
        publisher.before_submit()
        previous = row
        row = publisher.forget_empty_creation(
            ed.package(db, cfg, row),
            lambda: ed.transition(
                db,
                previous,
                "approved",
                int(time.time()),
                "Автор проверил отсутствие черновика",
                due=None,
                adapter=None,
                transport="local",
            ),
        )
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
        if args.command == "publisher":
            permitted(args.mode, local_editor=args.local_editor)
        cfg = load(args.demo)
        if args.command in ("draft-dzen", "publish-dzen", "attach-draft", "forget-empty-creation"):
            LiveOptions.configured(cfg)
        lock = Instance(cfg.home) if args.command in ("review", "studio-work") else nullcontext()
        read_only = (
            args.command == "publisher" and args.mode in studio.LOCAL and args.enqueue is None
        )
        with (
            lock,
            closing(
                readonly(cfg.home / "editor.sqlite3") if read_only else connect(cfg.home)
            ) as db,
        ):
            result = execute(args, db, effective(db, cfg))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if args.command == "studio-work" and result["local_check"] not in ("done", "idle"):
                return 1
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
