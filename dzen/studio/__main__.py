"""Вход в Студию выполняет сам владелец. Статьи в это окно не передаются."""

import argparse
import sys

from ..queue import Blocked
from .login import Access, login


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dzen.studio")
    commands = parser.add_subparsers(dest="command", required=True)
    auth = commands.add_parser("login", help="Открыть отдельное видимое окно Студии")
    auth.add_argument("--check", action="store_true", help="Закрыть окно после проверки доступа")
    args = parser.parse_args()
    try:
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
