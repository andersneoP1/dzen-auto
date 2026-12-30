"""Мастер запускается только вручную. Не трогает .env, не проверяет токен в сети."""

import getpass
import json
import os
import re
import sys
import warnings
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..config import ROOT
from ..queue import Blocked

SETTINGS = ROOT / "local" / "telegram.json"
BOT_FATHER = "https://t.me/BotFather"


@dataclass(frozen=True)
class Credentials:
    owner: int
    token: str = field(repr=False)

    def __post_init__(self) -> None:
        if (
            type(self.owner) is not int
            or not 0 < self.owner < 2**52
            or not isinstance(self.token, str)
            or not re.fullmatch(r"[1-9][0-9]{4,15}:[A-Za-z0-9_-]{30,100}", self.token)
        ):
            raise Blocked("Проверьте числовой User ID владельца и токен BotFather")


def credentials(path: Path = SETTINGS) -> Credentials:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Credentials(data["owner"], data["token"])
    except (OSError, ValueError, KeyError, TypeError):
        raise Blocked("Пройдите локальный мастер Telegram") from None


def save(value: Credentials, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
    try:
        os.chmod(tmp, 0o600)
        tmp.write_text(json.dumps({"owner": value.owner, "token": value.token}), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def setup(path: Path = SETTINGS) -> None:
    if not sys.stdin.isatty():
        raise Blocked("Нужна интерактивная консоль со скрытым вводом")
    if (
        path.exists()
        and input("Заменить существующие настройки? Введите ДА для замены. ").strip() != "ДА"
    ):
        return
    print("Откройте https://t.me/BotFather и создайте отдельного бота командой /newbot.")
    webbrowser.open(BOT_FATHER)
    print("Укажите собственный числовой Telegram User ID. Не используйте имя или ID группы.")
    owner = int(input("User ID владельца → ").strip())
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        token = getpass.getpass("Токен (ввод скрыт) → ").strip()
    save(Credentials(owner, token), path)
    print(
        "Настройки сохранены локально. Откройте своего бота и нажмите /start после запуска пульта."
    )


if __name__ == "__main__":
    try:
        setup()
    except (KeyboardInterrupt, EOFError):
        sys.exit(130)
    except Blocked as exc:
        sys.exit(str(exc))
    except Exception:
        sys.exit("Не удалось сохранить настройки. Проверьте консоль, данные и права доступа.")
