"""Запуск шага по команде живого родительского процесса."""

import time
from contextlib import closing
from multiprocessing.connection import Connection as Pipe

from ..automation.settings import error
from ..automation.worker import step
from ..config import Settings
from ..db import connect
from .instance import Instance, active, read_json


def process_step(cfg: Settings, run: str, channel: Pipe) -> None:
    with channel, Instance(cfg.home, "worker"):
        status = read_json(cfg.home / "runtime.json")
        if (
            status.get("run") != run
            or status.get("state") != "running"
            or not active(cfg.home)
            or read_json(cfg.home / "stop.json").get("run") == run
        ):
            channel.send_bytes(b"paused")
            return
        with closing(connect(cfg.home)) as db:
            try:
                result = step(db, cfg)
                channel.send_bytes(result.encode("ascii"))
            except Exception as exc:
                db.rollback()
                error(db, "Редакция", exc, int(time.time()))
                channel.send_bytes(b"error")
