import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from ..automation.settings import control, setting
from ..config import ROOT, Settings, load
from ..db import connect
from ..queue import Blocked
from .diagnostics import health
from .host import run
from .instance import active, read_json, request_stop
from .snapshots import restore, snapshot


def start(cfg: Settings, *, no_bot: bool = False) -> int:
    if active(cfg.home) or active(cfg.home, "worker"):
        raise Blocked("Обработчик уже запущен или завершается предыдущий шаг")
    args = [sys.executable, "-m", "dzen.runtime"]
    if cfg.demo:
        args.append("--demo")
    args.append("run")
    if no_bot:
        args.append("--no-telegram")
    launch = uuid4().hex
    proc = subprocess.Popen(
        args,
        env=dict(os.environ, DZEN_LAUNCH_ID=launch),
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=os.name != "nt",
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    for _ in range(150):
        if proc.poll() is not None:
            raise Blocked("Нет запуска. Выполните python -m dzen.runtime run для диагностики")
        status = read_json(cfg.home / "runtime.json")
        if status.get("run") == launch and status.get("state") == "running" and active(cfg.home):
            return status["pid"]
        time.sleep(0.1)
    raise Blocked("Запуск не подтверждён. Проверьте status до повтора")


def stop(cfg: Settings, timeout: int = 30) -> str:
    run_id = request_stop(cfg.home)
    if run_id is None:
        return "Обработчик уже остановлен"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not active(cfg.home) or read_json(cfg.home / "runtime.json").get("run") != run_id:
            return "Обработчик остановлен"
        time.sleep(0.2)
    raise Blocked("Остановка запрошена. Идёт завершение активного шага, проверьте status")


def recovery_folder(name: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", name):
        raise Blocked("Используйте имя новой копии из букв, цифр, дефисов и подчёркиваний")
    root = (ROOT / "var").resolve()
    target = root / "recovery" / name / "live"
    if target.resolve() != target or not target.resolve().is_relative_to(root):
        raise Blocked("Проверьте расположение каталога восстановления")
    return target


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dzen.runtime")
    parser.add_argument("--demo", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "start"):
        sub.add_parser(name).add_argument("--no-telegram", action="store_true")
    for name in ("stop", "status", "diagnostics", "backup", "pause", "resume", "emergency"):
        sub.add_parser(name)
    recovery = sub.add_parser("restore")
    recovery.add_argument("source", type=Path)
    recovery.add_argument("name")
    recovery.add_argument("--media", type=Path)
    args = parser.parse_args()
    cmd = args.command
    try:
        if cmd == "restore":
            if args.demo:
                raise Blocked("Снимок демонстрации нельзя восстанавливать в рабочий режим")
            print(restore(args.source, recovery_folder(args.name), media=args.media, live=True))
            return 0
        cfg = load(args.demo)
        if cmd in ("status", "diagnostics"):
            data = health(cfg, cmd == "diagnostics")
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return int(not data["ok"])
        if cmd == "backup":
            print(snapshot(cfg.home))
        elif cmd == "start":
            print("Запущен процесс", start(cfg, no_bot=args.no_telegram))
        elif cmd == "stop":
            print(stop(cfg))
        elif cmd == "run":
            asyncio.run(run(cfg, no_bot=args.no_telegram))
        else:
            with closing(connect(cfg.home)) as db:
                state = {"pause": "paused", "resume": "running", "emergency": "emergency"}[cmd]
                print(setting(db, cfg, control(db)["revision"], "mode", state)["mode"])
        return 0
    except Blocked as exc:
        print(str(exc), file=sys.stderr)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print("Ошибка", type(exc).__name__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
