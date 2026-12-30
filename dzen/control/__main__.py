"""Запуск пульта вручную. В тестах используется только Dispatcher с подставным транспортом."""

import asyncio
import logging
import sys
import time
from contextlib import closing

from aiogram import Bot

from ..automation.settings import error
from ..automation.worker import step
from ..config import Settings, load
from ..db import connect
from ..queue import Blocked
from .bot import dispatcher
from .notifications import collect, deliver
from .setup import Credentials, credentials


def process_once(cfg: Settings) -> str:
    with closing(connect(cfg.home)) as worker:
        return step(worker, cfg)


async def run(cfg: Settings, identity: Credentials) -> None:
    with closing(connect(cfg.home)) as db:
        async with Bot(identity.token) as bot:
            dp = dispatcher(db, cfg, identity.owner)

            async def background() -> None:
                while True:
                    try:
                        await asyncio.to_thread(process_once, cfg)
                        now = int(time.time())
                        collect(db, cfg, now)
                        await deliver(db, bot, identity.owner, now)
                    except Exception as exc:
                        error(db, "Фоновая обработка", exc, int(time.time()))
                    await asyncio.sleep(10)

            worker = asyncio.create_task(background())
            try:
                await dp.start_polling(
                    bot,
                    handle_as_tasks=False,
                    close_bot_session=False,
                    allowed_updates=["message", "callback_query"],
                )
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)


if __name__ == "__main__":
    logging.getLogger("aiogram").disabled = True
    logging.getLogger("aiogram").setLevel(logging.CRITICAL)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        asyncio.run(run(load(), credentials()))
    except KeyboardInterrupt:
        sys.exit(130)
    except Blocked as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit("Пульт остановлен · " + type(exc).__name__)
