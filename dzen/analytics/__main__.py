import argparse
import json
import sys
import time
from contextlib import closing
from pathlib import Path

from ..config import load
from ..db import connect
from ..queue import Blocked, Deferred
from . import metrika
from .reporting import report
from .traffic import adjust, import_rows, read_rows


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dzen.analytics")
    parser.add_argument("--demo", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    view = sub.add_parser("report", help="Отчёт по московскому календарю")
    view.add_argument("period", choices=("day", "week", "month"))
    view.add_argument("--previous", action="store_true")
    sub.add_parser("import", help="Агрегаты по UTM").add_argument("file", type=Path)
    sync = sub.add_parser("metrika", help="Прочитать завершённые сутки включительно")
    sync.add_argument("first")
    sync.add_argument("last")
    sub.add_parser("adjust", help="Пересчитать вклад конверсий в план")
    args = parser.parse_args()
    try:
        now = int(time.time())
        if args.demo and args.command != "report":
            raise Blocked("В демонстрации доступен только локальный отчёт")
        cfg = load(args.demo)
        with closing(connect(cfg.home)) as db:
            if args.command == "report":
                data = report(db, cfg, args.period, now, args.previous)
            else:
                changed = 0
                if args.command == "import":
                    changed = import_rows(db, cfg, read_rows(args.file), now)
                elif args.command == "metrika":
                    changed = metrika.sync(db, cfg, metrika.settings(), args.first, args.last)
                data = {"changed": changed, "adjustments": adjust(db, cfg, now)}
            print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    except (Blocked, Deferred) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print("Ошибка", type(exc).__name__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
