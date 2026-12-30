"""Вход в Студию выполняет сам владелец. Статьи в это окно не передаются."""

import argparse
import json
import sys
from pathlib import Path

from ..config import ROOT
from ..queue import Blocked
from .check import check_original
from .login import Access, login


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dzen.studio")
    commands = parser.add_subparsers(dest="command", required=True)
    auth = commands.add_parser("login", help="Открыть отдельное видимое окно Студии")
    auth.add_argument("--check", action="store_true", help="Закрыть окно после проверки доступа")
    check = commands.add_parser("check", help="Проверить оригинал в макете со ссылкой example.org")
    source = check.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", action="store_true", help="Готовая демонстрация")
    source.add_argument(
        "--source-home", type=Path, help="Папка с editor.sqlite3 и media, только чтение"
    )
    check.add_argument("--id", type=int, default=1, help="Номер статьи в исходной базе")
    check.add_argument(
        "--screenshots", action="store_true", help="Снимки только локального просмотра"
    )
    args = parser.parse_args()
    try:
        if args.command == "check":
            home = ROOT / "var" / "demo" if args.demo else args.source_home
            result = check_original(home, args.id, demo=args.demo, screenshots=args.screenshots)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        return 0 if login(check=args.check) == Access.READY else 1
    except Blocked as exc:
        print(str(exc), file=sys.stderr)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print("Ошибка проверки", type(exc).__name__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
