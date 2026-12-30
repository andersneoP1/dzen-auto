"""Блокировку освобождает ОС даже после сбоя. PID нужен только для диагностики."""

import json
import os
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import TracebackType
from typing import BinaryIO, Self

from ..queue import Blocked


class Instance:
    def __init__(self, home: Path, role: str = "runtime"):
        self.path = home / f"{role}.lock"
        self.handle: BinaryIO | None = None

    def __enter__(self) -> Self:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise Blocked(
                "Для этой базы уже работает обработчик или файл блокировки недоступен"
            ) from None
        self.handle = handle
        return self

    def __exit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        if self.handle:
            self.handle.close()
            self.handle = None


def active(home: Path, role: str = "runtime") -> bool:
    if not (home / f"{role}.lock").exists():
        return False
    try:
        with Instance(home, role):
            return False
    except Blocked:
        return True


def write_json(path: Path, value: dict) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
    try:
        tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        for attempt in range(5):
            try:
                tmp.replace(path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.03)
    finally:
        tmp.unlink(missing_ok=True)


def read_json(path: Path) -> dict:
    try:
        text = json.loads(path.read_text(encoding="utf-8"))
        return text if isinstance(text, dict) else {}
    except (OSError, ValueError):
        return {}


def request_stop(home: Path) -> str | None:
    if not active(home):
        return None
    status = read_json(home / "runtime.json")
    run = status.get("run")
    if not run or status.get("state") == "stopped":
        raise Blocked("Ожидайте запуска обработчика либо завершите прежний serve через Ctrl+C")
    write_json(home / "stop.json", {"run": run})
    return run
