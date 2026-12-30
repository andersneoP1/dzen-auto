"""Запуск общего процесса с обязательной предварительной настройкой Telegram."""

import asyncio
import sys

from ..config import load
from ..queue import Blocked
from ..runtime.host import run

if __name__ == "__main__":
    try:
        asyncio.run(run(load(), require_bot=True))
    except KeyboardInterrupt:
        sys.exit(130)
    except Blocked as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit("Пульт остановлен · " + type(exc).__name__)
