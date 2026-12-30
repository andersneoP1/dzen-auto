import json
import logging
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

MAX_TRIES = 3
LEASE = 3600
Handler = Callable[[str, dict[str, Any]], None]


class Blocked(Exception):
    """Требуется исправление условий, повтор не поможет."""


def enqueue(
    db: sqlite3.Connection, kind: str, key: str, payload: dict[str, Any], due: int = 0
) -> bool:
    with db:
        return bool(
            db.execute(
                """INSERT INTO jobs(kind,unique_key,payload,due,state)
            VALUES(?,?,?,?,'ready') ON CONFLICT(unique_key) DO NOTHING""",
                (kind, key, json.dumps(payload, ensure_ascii=False), due),
            ).rowcount
        )


def schedule(db: sqlite3.Connection, daily: int, at: datetime) -> int:
    count = 0
    for slot, hour in enumerate((9, 14, 18)[:daily], 1):
        instant = at.replace(hour=hour, minute=0, second=0, microsecond=0)
        key = f"{at.date()}-{slot}"
        count += enqueue(db, "produce", key, {"slot": key}, int(instant.timestamp()))
    return count


def claim(db: sqlite3.Connection, now: int) -> sqlite3.Row | None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """UPDATE jobs SET state=CASE WHEN attempts>=? THEN 'failed' ELSE 'ready' END,
           error='Interrupted',lease=NULL WHERE state='running' AND lease<=?""",
            (MAX_TRIES, now),
        )
        return db.execute(
            """UPDATE jobs SET state='running',attempts=attempts+1,lease=?
           WHERE id=(SELECT id FROM jobs WHERE state='ready' AND due<=? ORDER BY due,id LIMIT 1)
           RETURNING *""",
            (now + LEASE, now),
        ).fetchone()


def work(db: sqlite3.Connection, handler: Handler, now: int | None = None) -> str | None:
    job = claim(db, int(time.time()) if now is None else now)
    if job is None:
        return None
    state, error, due = "done", None, job["due"]
    try:
        handler(job["kind"], json.loads(job["payload"]))
    except Exception as exc:
        db.rollback()
        error = type(exc).__name__
        state = "failed" if job["attempts"] >= MAX_TRIES or isinstance(exc, Blocked) else "ready"
        due = (int(time.time()) if now is None else now) + 60 * 2 ** (job["attempts"] - 1)
    with db:
        changed = db.execute(
            """UPDATE jobs SET state=?,error=?,due=?,lease=NULL
          WHERE id=? AND attempts=? AND state='running'""",
            (state, error, due, job["id"], job["attempts"]),
        ).rowcount
    logging.info("job=%s state=%s error=%s", job["id"], state, error)
    return state if changed else "expired"
