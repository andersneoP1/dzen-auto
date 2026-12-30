"""Локальная диагностика. Не обращается к каналам, ботам или каталогам моделей."""

import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from ..automation.settings import control, effective, preparation_warnings, quota
from ..config import SERVICES, Settings, service_url
from ..db import versions
from ..queue import Blocked
from .host import MAX_STEP
from .instance import active, read_json
from .snapshots import DB, check, file_hash, inventory, readonly


def media_errors(db: sqlite3.Connection, home: Path) -> int:
    missing = 0
    for digest in inventory(db):
        file = home / "media" / (digest + ".webp")
        if not file.is_file() or file.is_symlink() or file_hash(file) != digest:
            missing += 1
    return missing


def health(cfg: Settings, deep: bool = False, *, at: int | None = None) -> dict[str, Any]:
    now = int(time.time()) if at is None else at
    home = cfg.home
    status = read_json(home / "runtime.json")
    live = active(home)
    last = status.get("heartbeat") or 0
    state = status.get("state", "starting") if live else "stopped"
    if live and state == "running" and now - last > 60:
        state = "stale"
    busy = status.get("busy_since") if live else None
    data: dict[str, Any] = {
        "mode": "demo" if cfg.demo else "live",
        "state": state,
        "pid": status.get("pid") if live else None,
        "heartbeat_age": now - last if live and last else None,
        "step_seconds": max(0, now - busy) if busy else None,
        "worker_locked": active(home, "worker"),
        "last_step": status.get("last"),
        "telegram": status.get("telegram") if live else "stopped",
        "database": "missing",
        "python": ".".join(map(str, sys.version_info[:3])),
        "last_backup": read_json(home / "maintenance.json").get("time"),
    }
    if deep:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "check"], capture_output=True, timeout=60
        )
        data["dependencies"] = "ok" if result.returncode == 0 else "check"
    if not (home / DB).is_file():
        data["ok"] = False
        return data
    try:
        with closing(readonly(home / DB)) as db:
            if deep:
                check(db)
                data["media_errors"] = media_errors(db, home)
            data["schema"] = versions(db)
            opts = control(db)
            data["operator"] = opts["mode"]
            active_cfg = effective(db, cfg)
            data["daily"] = active_cfg.daily
            data["interval_minutes"] = active_cfg.interval // 60
            data["publication_daily"] = active_cfg.publication_daily
            data["publication_interval_minutes"] = active_cfg.publication_interval // 60
            data["authors"] = active_cfg.authors
            data["reviewers"] = active_cfg.reviewers
            data["queue"] = dict(db.execute("SELECT state,count(*) FROM jobs GROUP BY state"))
            data["expired_jobs"] = db.execute(
                "SELECT count(*) FROM jobs WHERE state='running' AND lease<=?", (now,)
            ).fetchone()[0]
            data["unresolved"] = db.execute(
                """SELECT count(*) FROM publications WHERE demo=? AND (
              state IN ('uncertain','sending') OR (state IN ('processing','scheduled','handoff','studio_draft') AND due<=?))""",
                (cfg.demo, now),
            ).fetchone()[0]
            data["delivery_errors"] = db.execute(
                "SELECT count(*) FROM notifications WHERE state='failed'"
            ).fetchone()[0]
            data["cost_stop"] = bool(
                db.execute("SELECT 1 FROM usage WHERE outcome='budget_violation'").fetchone()
            )
            if deep:
                data["preparation_warnings"] = preparation_warnings(db, cfg)
                data["quotas"] = quota(db, cfg, now)
                data["network"] = "not_probed"
                data["publication"] = "manual"
                data["feeds"] = len(cfg.feeds)
                links = {}

                for category in SERVICES:
                    try:
                        service_url(active_cfg, category)
                        links[category] = "configured"
                    except Blocked:
                        links[category] = "missing"
                data["links"] = links
                data["recent_errors"] = [
                    dict(r)
                    for r in db.execute(
                        "SELECT component,error,created,repeats FROM control_errors ORDER BY id DESC LIMIT 10"
                    )
                ]
            data["database"] = "verified" if deep else "readable"
    except (sqlite3.Error, Blocked, RuntimeError, OSError) as exc:
        data["database"] = type(exc).__name__
    data["ok"] = (
        data["database"] in ("readable", "verified")
        and not data.get("media_errors")
        and not data.get("cost_stop")
        and not data.get("expired_jobs")
        and state != "stale"
        and (not busy or now - busy <= MAX_STEP)
        and data.get("dependencies", "ok") == "ok"
    )
    return data
