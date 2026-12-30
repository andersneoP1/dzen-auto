"""Швы редакционного ядра и пульта. Проверки без сторонних сервисов."""

import json
from dataclasses import replace
from pathlib import Path
from sqlite3 import Connection

import httpx
import pytest

from dzen.automation import editions as ed
from dzen.automation import releases as rel
from dzen.automation.settings import setting
from dzen.automation.worker import step
from dzen.config import Settings
from dzen.editorial import article
from dzen.pipeline import produce
from dzen.quality import verified
from dzen.queue import Blocked, enqueue
from dzen.visuals import inspect_images, scenes_verified
from tests.fixtures import FixtureWriter, fixture_live


def test_recovery_only_picks_up_completed_work_jobs(db: Connection, tmp_path: Path) -> None:
    cfg = fixture_live(db, tmp_path)
    now = rel.parse_date("2030-04-04 08:15")
    with db:
        db.execute("UPDATE topics SET slot='task-007.2-01' WHERE slot='stub-1'")
    for key in ("task-007.2-01", "stub-2"):
        enqueue(db, "produce", key, {"slot": key}, now + 3600)
    with db:
        db.execute(
            "UPDATE jobs SET state='done',completed=? WHERE unique_key='task-007.2-01'", (now,)
        )
    setting(db, cfg, 1, "mode", "running")
    assert step(db, cfg, at=now) == "idle"
    assert not db.execute("SELECT * FROM publications").fetchone()
    with pytest.raises(Blocked, match="Серия"):
        produce(db, cfg, "task-007.2-01")
    with pytest.raises(Blocked):
        produce(db, replace(cfg, scope="007.2"), "stub-2")
    with db:
        db.execute("UPDATE jobs SET state='done',completed=? WHERE unique_key='stub-2'", (now,))
    assert step(db, cfg, at=now) == "idle"
    assert step(db, cfg, at=now + 1) == "idle"
    assert [r[0] for r in db.execute("SELECT article_id FROM publications")] == [2]
    assert db.execute("SELECT count(*) FROM editions").fetchone()[0] == 1
    # Явное решение владельца допускает подготовку серии, но не пропускает сверку кадров.
    assert ed.prepare(db, cfg, 1)["state"] == "draft"
    assert not db.execute("SELECT * FROM usage").fetchone()


@pytest.mark.parametrize("negative", [False, True])
def test_new_text_requires_two_fresh_local_verdicts(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, negative: bool
) -> None:
    cfg = replace(fixture_live(db, tmp_path), inspect_visuals=True)
    calls = []

    def mock(req: httpx.Request) -> httpx.Response:
        assert req.url.host == "127.0.0.1" and not db.in_transaction
        packet = json.loads(req.content)
        assert len(packet["messages"][0]["images"]) == 1
        calls.append(packet["messages"][0]["content"])
        value = json.dumps({"matched": True, "artifacts": negative and len(calls) == 4})
        return httpx.Response(200, json={"message": {"content": value}})

    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: client(**(kw | {"transport": httpx.MockTransport(mock)}))
    )
    original = article(db, 1)
    assert inspect_images(db, cfg, 1) and inspect_images(db, cfg, 1)
    assert len(calls) == 2
    assert ed.prepare(db, cfg, 1)["state"] == "reviewed"
    changed = ed.revised(
        json.loads(original["draft"]), "title", "Как проверить передачу заявки между сайтом и CRM"
    )
    row = ed.edit_draft(db, cfg, 1, 1, changed)
    assert not scenes_verified(db, cfg, 1, changed)
    pending = ed.request_review(db, 1, row["revision"])
    # Флаг выключили, но прежняя проверка не должна перейти к другой версии.
    cfg = replace(cfg, inspect_visuals=False)
    reviewed = ed.review_copy(db, cfg, 1, pending["revision"], writer=FixtureWriter())
    assert len(calls) == 4 and all(changed["title"] in c for c in calls[-2:])
    assert db.execute("SELECT count(*) FROM visual_checks").fetchone()[0] == 4
    assert article(db, 1) == original
    assert reviewed["state"] == ("changes" if negative else "reviewed")
    assert scenes_verified(db, cfg, 1, changed) is not negative
    assert scenes_verified(db, cfg, 1, json.loads(original["draft"]))
    if negative:
        assert db.execute("SELECT provider FROM edition_reviews").fetchone()[0] == "local"
        with pytest.raises(Blocked):
            ed.decide(db, cfg, 1, reviewed["revision"], True, "Проверил комплект")
    else:
        approved = ed.decide(db, cfg, 1, reviewed["revision"], True, "Проверил комплект")
        with db:
            db.execute(
                "DELETE FROM visual_checks WHERE article_hash!=?", (original["approved_hash"],)
            )
        with pytest.raises(Blocked, match="иллюстраций"):
            rel.schedule_release(db, cfg, 1, approved["revision"], 100, at=100)


def test_model_change_invalidates_core_approval(db: Connection, tmp_path: Path) -> None:
    fixture_live(db, tmp_path)
    with db:
        db.execute("UPDATE articles SET reviewer_model='unknown' WHERE id=1")
    with pytest.raises(Blocked, match="модель"):
        verified(db, 1)


def test_invalid_local_inspection_config(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        Settings(tmp_path, ollama=False, inspect_visuals=True)
