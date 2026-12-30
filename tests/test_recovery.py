import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import Connection

import pytest

from dzen.config import Settings
from dzen.db import connect
from dzen.demo import SampleWriter, seed
from dzen.editorial import article, prepare
from dzen.pipeline import produce
from dzen.providers import Reply, Unavailable
from dzen.quality import process, verified
from dzen.queue import MIN_INTERVAL, MOSCOW, Deferred, claim, enqueue, schedule, work
from dzen.visuals import SAMPLE_DIR, attach, concepts
from tests.fixtures import FixtureWriter


def test_moscow_skips_downtime(db: Connection) -> None:
    utc = datetime(2026, 1, 1, 22, tzinfo=UTC)
    assert schedule(db, 3, utc) == 3
    assert db.execute("SELECT unique_key FROM jobs ORDER BY due").fetchone()[0] == "2026-01-02-1"
    now = datetime(2026, 1, 2, 15, 12, tzinfo=UTC)
    assert schedule(db, 3, now) == 0
    assert claim(db, int(now.timestamp()))["unique_key"] == "2026-01-02-3"
    assert db.execute("SELECT count(*) FROM jobs WHERE state='skipped'").fetchone()[0] == 2
    assert schedule(db, 3, datetime(2026, 1, 3, 20, tzinfo=MOSCOW)) == 0


def test_unbounded_wait_does_not_consume_attempts(db: Connection) -> None:
    def unavailable(*args: object) -> None:
        raise Deferred("do not log", delay=400)

    enqueue(db, "service", "once", {})
    for i in range(5):
        assert work(db, unavailable, i * 400) == "waiting"
        assert not claim(db, i * 400 + 399)
    assert work(db, lambda *_: None, 2000) == "done"
    assert db.execute("SELECT attempts FROM jobs").fetchone()[0] == 1


def test_interval_serializes_restored_material(db: Connection) -> None:
    seed(db)
    for slot in ("a", "b"):
        process(db, SampleWriter(), slot, demo=True)
        enqueue(db, "produce", slot, {"slot": slot})

    def finish(*args: object) -> None:
        assert claim(db, 100) is None

    assert work(db, finish, 100) == "done"
    enqueue(db, "check", "check", {})
    assert work(db, lambda *_: None, 101) == "done"
    assert claim(db, 100 + MIN_INTERVAL - 1) is None
    assert claim(db, 100 + MIN_INTERVAL)["unique_key"] == "b"


def test_resume_notes(db: Connection) -> None:
    seed(db)
    calls = []

    class Interrupted(SampleWriter):
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            calls.append(task)
            if task == "outline" and calls.count("outline") == 1:
                raise Unavailable()
            return super().ask(task, prompt, exclude=exclude)

    with pytest.raises(Unavailable):
        prepare(db, Interrupted(), "same", demo=True)
    assert article(db, 1)["state"] == "noted"
    prepare(db, Interrupted(), "same", demo=True)
    assert calls == ["notes", "outline", "outline", "write", "review"]


def test_wait_for_import_after_restart(db: Connection, tmp_path: Path) -> None:
    # Тестовая редакция и фиктивное происхождение существуют только в этой временной базе.
    seed(db)
    cfg = Settings(tmp_path, contact_url="https://example.org/help")
    aid = process(db, FixtureWriter(), "old")
    enqueue(db, "produce", "old", {"slot": "old"})
    assert work(db, lambda k, p: produce(db, cfg, p["slot"]), 100) == "waiting"
    assert db.execute("SELECT error FROM jobs").fetchone()[0] == "AwaitingImages"
    assert not (tmp_path / "articles").exists()
    for brief in concepts(verified(db, aid)):
        attach(
            db,
            cfg,
            aid,
            brief,
            (SAMPLE_DIR / f"crm-{brief.role}.webp").read_bytes(),
            "codex",
            rights=True,
        )
        if brief.role == "cover":
            assert claim(db, 150) is None
    other = connect(tmp_path)
    try:
        assert work(other, lambda k, p: produce(other, cfg, p["slot"]), 200) == "done"
        assert (tmp_path / "articles" / "1.json").is_file()
        assert other.execute("SELECT count(*) FROM usage").fetchone()[0] == 0
    finally:
        other.close()


def test_upgrade_preserves_and_backs_up_v6(tmp_path: Path) -> None:
    old = sqlite3.connect(tmp_path / "editor.sqlite3")
    migrations = Path(__file__).parents[1] / "dzen" / "migrations"
    for path in sorted(migrations.glob("*.sql"))[:6]:
        old.executescript(path.read_text(encoding="utf-8"))
    old.execute("PRAGMA user_version=6")
    old.execute(
        "INSERT INTO jobs(unique_key,kind,payload,state,due) VALUES('one','produce',?,'done',2)",
        (json.dumps({"slot": "old"}),),
    )
    old.execute(
        "INSERT INTO topics(title,signature,category,score,slot) VALUES('x','x','CRM',5,'old')"
    )
    old.execute("INSERT INTO articles(topic_id,format,state,demo) VALUES(1,'x','accepted',0)")
    old.commit()
    old.close()
    new = connect(tmp_path)
    try:
        assert new.execute("SELECT state FROM jobs WHERE id=1").fetchone()[0] == "waiting"
        assert new.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        new.close()
    (snapshot,) = (tmp_path / "backups").glob("*.sqlite3")
    original = sqlite3.connect(snapshot)
    assert original.execute("PRAGMA user_version").fetchone()[0] == 6
    assert original.execute("SELECT state FROM jobs").fetchone()[0] == "done"
    original.close()


def test_quota_includes_resumed_jobs_and_crosses_midnight() -> None:
    from dzen.queue import next_release

    today = int(datetime(2026, 1, 1, 21, tzinfo=UTC).timestamp())
    now = today + 18 * 3600
    completed = [today + 100, today + 4 * 3600]
    assert next_release(now, completed, 2, MIN_INTERVAL) == today + 86400
    assert next_release(now, completed, 3, MIN_INTERVAL) == now
    assert next_release(today + 86400, [today + 23 * 3600], 2, MIN_INTERVAL) == today + 26 * 3600
