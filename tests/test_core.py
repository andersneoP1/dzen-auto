from datetime import datetime
from pathlib import Path
from sqlite3 import Connection
from sqlite3 import connect as raw

import pytest

from dzen.config import load
from dzen.db import backup, connect
from dzen.queue import LEASE, MOSCOW, Blocked, claim, enqueue, schedule, work


def test_backup_schedule(db: Connection, tmp_path: Path) -> None:
    day = datetime(2026, 1, 1, 8, tzinfo=MOSCOW)
    assert schedule(db, 3, day) == 3
    assert schedule(db, 3, day) == 0
    assert claim(db, int(day.timestamp())) is None
    snapshot = raw(backup(db, tmp_path))
    assert snapshot.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 3
    snapshot.close()


def test_restart_and_exhaustion(db: Connection, tmp_path: Path) -> None:
    enqueue(db, "a", "once", {})
    assert claim(db, 0)["attempts"] == 1
    other = connect(tmp_path)
    assert not claim(other, 1)
    assert claim(other, LEASE)["attempts"] == 2
    assert claim(other, 2 * LEASE)["attempts"] == 3
    assert not claim(other, 3 * LEASE)
    assert db.execute("SELECT state FROM jobs").fetchone()[0] == "failed"
    other.close()


def test_failure_redacted(db: Connection) -> None:
    def fail(*args: object) -> None:
        raise ValueError("private")

    enqueue(db, "a", "one", {})
    assert work(db, fail, 0) == "ready"
    assert work(db, fail, 10) is None
    assert work(db, fail, 60) == "ready"
    assert work(db, fail, 180) == "failed"
    assert db.execute("SELECT error FROM jobs").fetchone()[0] == "ValueError"


def test_permanent(db: Connection) -> None:
    def fail(*args: object) -> None:
        raise Blocked()

    enqueue(db, "a", "one", {})
    assert work(db, fail, 0) == "failed"


def test_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DA_HOME", "../elsewhere")
    with pytest.raises(ValueError):
        load()
    assert not load(True).keys


def test_newer_schema(db: Connection, tmp_path: Path) -> None:
    db.execute("PRAGMA user_version=999")
    with pytest.raises(RuntimeError):
        connect(tmp_path)
