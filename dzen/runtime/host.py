"""Пульт и наблюдение продолжают работать, пока редакция ждёт сеть."""

import asyncio
import logging
import multiprocessing
import os
import signal
import time
from contextlib import closing
from logging.handlers import RotatingFileHandler
from pathlib import Path
from sqlite3 import Connection
from uuid import uuid4

from ..analytics.traffic import adjust
from ..automation.releases import local
from ..automation.settings import control, error
from ..config import Settings
from ..control.setup import SETTINGS, Credentials, credentials
from ..db import connect
from ..queue import LEASE, Blocked
from .cycle import process_step
from .instance import Instance, active, read_json, write_json
from .snapshots import snapshot

MAX_STEP = min(1800, LEASE - 120)


def logger(home: Path) -> logging.Logger:
    log = logging.getLogger("dzen.runtime")
    log.propagate = False
    log.setLevel(logging.INFO)
    for h in list(log.handlers):
        h.close()
        log.removeHandler(h)
    log.addHandler(
        RotatingFileHandler(home / "runtime.log", maxBytes=512_000, backupCount=4, encoding="utf-8")
    )
    log.handlers[0].setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    for name in ("aiogram", "httpx", "httpcore", "aiohttp"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    return log


async def delay(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), seconds)
    except TimeoutError:
        pass


async def child_step(cfg: Settings, run: str, timeout: float = MAX_STEP) -> str:
    # При запуске через Windows venv PID загрузчика и PID интерпретатора могут отличаться.
    # multiprocessing хранит дескриптор именно нашего дочернего интерпретатора.
    ctx = multiprocessing.get_context("spawn")
    channel, out = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=process_step, args=(cfg, run, out))
    with channel, out:
        proc.start()
        out.close()
        try:
            await asyncio.to_thread(proc.join, timeout)
            if proc.is_alive():
                raise TimeoutError("Превышено время шага")
            if proc.exitcode or not channel.poll():
                raise RuntimeError("Обработчик шага остановился")
            result = channel.recv_bytes(64).decode("ascii")
        finally:
            if proc.is_alive():
                proc.kill()
                proc.join(5)
            proc.close()
    if result not in {
        "paused",
        "idle",
        "review",
        "handoff",
        "publication",
        "recovery",
        "done",
        "failed",
        "waiting",
        "ready",
        "expired",
    }:
        raise RuntimeError("Нет статуса обработки")
    return result


def maintenance(cfg: Settings, now: int) -> None:
    day = local(now).date().isoformat()
    path = cfg.home / "maintenance.json"
    if read_json(path).get("day") == day:
        return
    folder = snapshot(cfg.home)
    with closing(connect(cfg.home)) as db:
        adjust(db, cfg, now)
    write_json(path, {"day": day, "snapshot": folder.name, "time": now})


class Host:
    def __init__(self, cfg: Settings, db: Connection, log: logging.Logger):
        self.cfg = cfg
        self.db = db
        self.log = log
        self.run = os.environ.pop("DZEN_LAUNCH_ID", "") or uuid4().hex
        if len(self.run) != 32 or any(c not in "0123456789abcdef" for c in self.run):
            self.run = uuid4().hex
        self.stop = asyncio.Event()
        self.busy: int | None = None
        self.telegram = "disabled"
        self.last = "idle"
        self.last_backup_error = 0

    def heartbeat(self, state: str) -> None:
        write_json(
            self.cfg.home / "runtime.json",
            dict(
                run=self.run,
                pid=os.getpid(),
                state=state,
                heartbeat=int(time.time()),
                busy_since=self.busy,
                last=self.last,
                telegram=self.telegram,
            ),
        )

    def issue(self, part: str, exc: Exception) -> None:
        self.db.rollback()
        self.log.warning("%s %s", part, type(exc).__name__)
        error(self.db, part, exc, int(time.time()))

    async def editor(self) -> None:
        while not self.stop.is_set():
            now = int(time.time())
            try:
                if now - self.last_backup_error >= 600:
                    try:
                        await asyncio.to_thread(maintenance, self.cfg, now)
                    except Exception as exc:
                        self.last_backup_error = now
                        self.issue("Снимок", exc)
                if self.stop.is_set():
                    break
                if control(self.db)["mode"] == "running":
                    self.busy = int(time.time())
                    self.last = await child_step(self.cfg, self.run)
                    if self.last != "idle":
                        self.log.info("Обработка %s", self.last)
                else:
                    self.last = "paused"
            except Exception as exc:
                self.last = "error"
                self.issue("Обработка", exc)
            finally:
                self.busy = None
            await delay(
                self.stop, 3 if self.last in ("review", "done", "handoff", "publication") else 15
            )

    async def telegram_loop(self, identity: Credentials) -> None:
        from aiogram import Bot

        from ..control.bot import dispatcher
        from ..control.notifications import collect, deliver

        async with Bot(identity.token) as bot:
            dp = dispatcher(self.db, self.cfg, identity.owner)
            poll = asyncio.create_task(
                dp.start_polling(
                    bot,
                    handle_as_tasks=False,
                    handle_signals=False,
                    allowed_updates=["message", "callback_query"],
                    close_bot_session=False,
                )
            )
            self.telegram = "polling"
            try:
                while not self.stop.is_set():
                    if poll.done():
                        await poll
                        raise RuntimeError("Опрос прерван")
                    try:
                        now = int(time.time())
                        collect(self.db, self.cfg, now)
                        await deliver(self.db, bot, identity.owner, now)
                    except Exception as exc:
                        self.issue("Уведомления", exc)
                    await delay(self.stop, 8)
            finally:
                if not poll.done():
                    poll.cancel()
                await asyncio.gather(poll, return_exceptions=True)
                self.telegram = "stopped"

    async def supervise_bot(self, identity: Credentials) -> None:
        while not self.stop.is_set():
            try:
                await self.telegram_loop(identity)
            except Exception as exc:
                self.telegram = "unavailable"
                self.issue("Пульт", exc)
                await delay(self.stop, 120)

    async def serve(self, identity: Credentials | None = None) -> None:
        self.log.info("Запуск %s", self.run[:8])
        # Не просим Telegram повторить уведомление с неизвестным результатом после обрыва.
        with self.db:
            unknown = self.db.execute(
                "UPDATE notifications SET state='failed' WHERE state='sending'"
            ).rowcount
        if unknown:
            self.issue("Проверьте доставку уведомлений", InterruptedError())
        self.heartbeat("running")
        editor = asyncio.create_task(self.editor())
        panel = asyncio.create_task(self.supervise_bot(identity)) if identity else None
        try:
            while not self.stop.is_set():
                if read_json(self.cfg.home / "stop.json").get("run") == self.run:
                    self.stop.set()
                    break
                if editor.done() or (panel and panel.done()):
                    raise RuntimeError("Завершилась фоновая задача")
                self.heartbeat("running")
                await delay(self.stop, 1)
        finally:
            self.stop.set()
            self.heartbeat("stopping")
            tasks = [editor] + ([panel] if panel else [])
            await asyncio.gather(*tasks, return_exceptions=True)
            self.heartbeat("stopped")
            self.log.info("Остановлено %s", self.run[:8])


async def run(cfg: Settings, *, require_bot: bool = False, no_bot: bool = False) -> None:
    with Instance(cfg.home), closing(connect(cfg.home)) as db:
        if active(cfg.home, "worker"):
            raise Blocked("Шаг обработки предыдущего запуска ещё выполняется")
        identity = None
        if (
            not cfg.demo
            and not no_bot
            and (require_bot or (cfg.telegram_enabled and SETTINGS.exists()))
        ):
            identity = credentials()
        log = logger(cfg.home)
        host = Host(cfg, db, log)
        loop = asyncio.get_running_loop()
        handlers = {}
        for sig in (signal.SIGINT, signal.SIGTERM):
            handlers[sig] = signal.signal(sig, lambda *_: loop.call_soon_threadsafe(host.stop.set))
        try:
            await host.serve(identity)
        finally:
            for sig, previous in handlers.items():
                signal.signal(sig, previous)
            for h in list(log.handlers):
                h.close()
                log.removeHandler(h)
