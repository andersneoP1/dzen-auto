"""Пульт и очередь работают отдельно от профиля владельца и статуса выпуска."""

import asyncio
import json
import sys
from contextlib import closing
from pathlib import Path
from sqlite3 import Connection

import pytest

from dzen.automation import editions as ed
from dzen.automation import releases as rel
from dzen.automation import studio
from dzen.automation.__main__ import arguments, execute, main
from dzen.automation.settings import setting
from dzen.automation.worker import step
from dzen.config import Settings
from dzen.db import connect
from dzen.pipeline import demo
from dzen.publishing import Receipt
from dzen.queue import LEASE, Blocked, claim, enqueue
from dzen.studio import DzenPublisher, Mode
from tests.test_control import NOW, OWNER, Chat
from tests.test_control_paths import actions, press
from tests.test_releases import NOTE


@pytest.fixture
def ready(db: Connection, tmp_path: Path) -> Settings:
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    ed.prepare(db, cfg, 1, at=NOW)
    return cfg


def test_aiogram_enqueues_only_local_checks(
    db: Connection, ready: Settings, monkeypatch: pytest.MonkeyPatch
):
    chat = Chat(db, ready)
    original = ed.get(db, 1)
    calls = []

    def fake(self, article, *, media_root, scheduled_at):
        assert not db.in_transaction and scheduled_at is None
        calls.append(self.mode)
        if self.mode == Mode.DRY_RUN:
            return Receipt("dry-run:" + article.key, "dry_run")
        assert self.mode == Mode.DRAFT and self.local_editor
        return Receipt(f"mock:{article.key}:{article.fingerprint}", "local_draft")

    monkeypatch.setattr(DzenPublisher, "publish", fake)

    async def request():
        await chat.send("/start")
        await press(chat, "pubs")
        await press(chat, "card:1:pubs:0")
        await press(chat, "rehearsal:1:1")
        assert "без подключения к Студии" in chat.panel.text
        assert "PUBLISH" not in chat.panel.text
        await chat.send("localdraft:1:1", click=True, sender=OWNER + 1)
        await chat.send("localdraft:1:1", click=True, group=True)
        assert not studio.checks(db, 1, 1)
        await press(chat, "dryrun:1:1")
        await press(chat, "localdraft:1:1")
        await chat.click("localdraft:1:1")
        assert "на паузе" in chat.panel.text
        assert len(studio.checks(db, 1, 1)) == 2

    asyncio.run(request())
    assert step(db, ready, at=NOW) == "paused" and not calls
    setting(db, ready, 1, "mode", "running")
    assert step(db, ready, at=NOW) == "done"
    assert step(db, ready, at=NOW) == "done"
    assert step(db, ready, at=NOW) == "idle"
    assert calls == [Mode.DRY_RUN, Mode.DRAFT]

    async def review():
        await press(chat, "rehearsal:1:1")
        assert all("Готово" in actions(chat)[f"job:{i}:0"] for i in (1, 2))
        await press(chat, "job:2:0")
        assert "без отправки в Дзен" in chat.panel.text
        await press(chat, "card:1")
        await chat.click("pack:1:1")
        assert not chat.transport.methods("sendDocument")

    asyncio.run(review())
    assert not db.execute("SELECT 1 FROM control_errors").fetchone()
    assert ed.get(db, 1) == original
    assert not db.execute("SELECT 1 FROM usage").fetchone()


def test_job_schedule_and_recovery_only_claim_its_own_work(
    db: Connection, ready: Settings, monkeypatch: pytest.MonkeyPatch
):
    setting(db, ready, 1, "mode", "running")
    enqueue(db, "produce", "untouched", {"slot": "untouched"}, NOW - 86400)
    due = NOW + 600
    job = studio.plan(
        db,
        ready,
        1,
        1,
        Mode.DRY_RUN,
        local_editor=False,
        due=due,
        now=NOW,
        simulate_at=due + LEASE + 7200,
    )
    assert step(db, ready, at=due - 1) == "idle"
    assert claim(db, due, only_kind=studio.JOB)["id"] == job["id"]
    assert step(db, ready, at=due + LEASE - 1) == "idle"

    def fake(self, article, *, media_root, scheduled_at):
        assert self.mode == Mode.DRY_RUN
        assert int(scheduled_at.timestamp()) == due + LEASE + 7200
        assert not db.in_transaction
        return Receipt("dry-run:" + article.key, "dry_run")

    monkeypatch.setattr(DzenPublisher, "publish", fake)
    with closing(connect(ready.home)) as other:
        assert step(other, ready, at=due + LEASE) == "done"
    done = studio.checks(db, 1, 1)[0]
    assert done["id"] == job["id"] and done["state"] == "done"
    assert db.execute("SELECT state FROM jobs WHERE kind='produce'").fetchone()[0] == "ready"
    assert not rel.calendar(db, NOW, NOW + rel.YEAR)


def test_modes_revision_and_emergency_fail_closed(db: Connection, ready: Settings):
    for mode in (Mode.PUBLISH, Mode.MANUAL, Mode.DRAFT):
        with pytest.raises(Blocked):
            studio.plan(db, ready, 1, 1, mode, local_editor=False, due=NOW, now=NOW)
    with pytest.raises(Blocked, match="часа"):
        studio.plan(
            db,
            ready,
            1,
            1,
            Mode.DRY_RUN,
            local_editor=False,
            due=NOW + 60,
            now=NOW,
            simulate_at=NOW + 3600,
        )
    job = studio.plan(db, ready, 1, 1, Mode.DRAFT, local_editor=True, due=NOW, now=NOW)
    payload = json.loads(job["payload"])
    for replacement in (
        {"mode": "PUBLISH"},
        {"mode": "MANUAL"},
        {"fingerprint": "other"},
        {"demo": False},
        {"local_editor": False},
        {"local_editor": "false"},
        {"local_editor": 1},
    ):
        with pytest.raises(Blocked):
            studio.handle(db, ready, payload | replacement, at=NOW)
    ed.decide(db, ready, 1, 1, True, NOTE, at=NOW)
    setting(db, ready, 1, "mode", "running")
    assert step(db, ready, at=NOW) == "failed"
    assert not studio.checks(db, 1, 2)
    setting(db, ready, 2, "mode", "emergency")
    with pytest.raises(Blocked, match="аварийную"):
        studio.plan(db, ready, 1, 2, Mode.DRY_RUN, local_editor=False, due=NOW, now=NOW)
    with pytest.raises(Blocked, match="аварийную"):
        studio.run(db, ready, 1, 2, Mode.DRAFT, local_editor=True, now=NOW)
    assert ed.get(db, 1)["state"] == "approved"


def test_release_conflict_and_no_fake_publication(
    db: Connection, ready: Settings, monkeypatch: pytest.MonkeyPatch
):
    ed.prepare(db, ready, 2, at=NOW)
    ed.decide(db, ready, 2, 1, True, NOTE, at=NOW)
    rel.schedule_release(db, ready, 2, 2, NOW + 7200, at=NOW)
    with pytest.raises(Blocked, match="интервал"):
        studio.run(
            db, ready, 1, 1, Mode.DRY_RUN, local_editor=False, now=NOW, simulate_at=NOW + 7210
        )
    monkeypatch.setattr(DzenPublisher, "publish", lambda *a, **kw: Receipt("external", "published"))
    with pytest.raises(Blocked, match="Неожиданный"):
        studio.run(db, ready, 1, 1, Mode.DRY_RUN, local_editor=False, now=NOW)
    assert ed.get(db, 1)["state"] == "reviewed" and ed.get(db, 1)["published"] is None


def test_revision_changes_while_checking(
    db: Connection, ready: Settings, monkeypatch: pytest.MonkeyPatch
):
    def edit(self, article, **kwargs):
        assert not db.in_transaction
        with closing(connect(ready.home)) as other:
            ed.decide(other, ready, 1, 1, False, "Доработка автором", at=NOW)
        return Receipt("dry-run:" + article.key, "dry_run")

    monkeypatch.setattr(DzenPublisher, "publish", edit)
    with pytest.raises(Blocked, match="Состояние изменилось"):
        studio.run(db, ready, 1, 1, Mode.DRY_RUN, local_editor=False, now=NOW)
    assert ed.get(db, 1)["state"] == "rejected"


def test_cli_manual_and_worker_share_calendar_and_recovery(
    db: Connection, ready: Settings, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("dzen.automation.__main__.time.time", lambda: NOW)
    parser = arguments()
    args = parser.parse_args(["--demo", "publisher", "1", "1", "--enqueue", "now"])
    assert args.mode == Mode.DRY_RUN
    first = execute(args, db, ready)
    assert execute(args, db, ready) == first
    assert (
        execute(parser.parse_args(["show", "1"]), db, ready)["local_checks"][0]["id"]
        == first["job"]
    )
    manual = parser.parse_args(["publisher", "1", "3", "--mode", "MANUAL"])
    with pytest.raises(Blocked):
        execute(manual, db, ready)
    ed.decide(db, ready, 1, 1, True, NOTE, at=NOW)
    rel.schedule_release(db, ready, 1, 2, NOW + 86400, at=NOW)
    publish = DzenPublisher.publish

    def lost(self, *args, **kwargs):
        assert self.mode == Mode.MANUAL and not db.in_transaction
        publish(self, *args, **kwargs)
        raise TimeoutError

    with monkeypatch.context() as change:
        change.setattr(DzenPublisher, "publish", lost)
        with pytest.raises(TimeoutError):
            execute(manual, db, ready)
    row = ed.get(db, 1)
    assert row["state"] == "uncertain" and row["published"] is None
    recovered = rel.reconcile(db, ready, 1, row["revision"], at=NOW)
    assert recovered["state"] == "handoff"
    assert execute(manual, db, ready)["revision"] == recovered["revision"]
    assert len(list((ready.home / "handoff").rglob("preview.html"))) == 1
    assert ed.get(db, 1)["url"] is None


def test_cli_blocks_real_actions_before_opening_db(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    monkeypatch.setattr("dzen.automation.__main__.load", lambda _: pytest.fail("Настройки"))
    for mode in ("DRAFT", "PUBLISH"):
        monkeypatch.setattr(sys, "argv", ["dzen.automation", "publisher", "1", "1", "--mode", mode])
        assert main() == 1
    error = capsys.readouterr().err
    assert "PUBLISH отключён" in error and "--local-editor" in error


def test_failed_preflight_keeps_approved_queue_entry(
    db: Connection, ready: Settings, monkeypatch: pytest.MonkeyPatch
):
    ed.decide(db, ready, 1, 1, True, NOTE, at=NOW)
    queued = rel.schedule_release(db, ready, 1, 2, NOW, at=NOW)

    def refuse(article, root):
        assert not db.in_transaction
        raise Blocked("Проверьте иллюстрации")

    monkeypatch.setattr(rel, "validate", refuse)
    with pytest.raises(Blocked, match="иллюстрации"):
        rel.dispatch(db, ready, 1, 3, at=NOW)
    assert ed.get(db, 1) == queued
    assert not (ready.home / "handoff").exists()


def test_due_handoff_precedes_rehearsal_and_rechecks_local_files(db: Connection, ready: Settings):
    setting(db, ready, 1, "mode", "running")
    ed.prepare(db, ready, 2, at=NOW)
    studio.plan(db, ready, 2, 1, Mode.DRY_RUN, local_editor=False, due=NOW, now=NOW)
    ed.decide(db, ready, 1, 1, True, NOTE, at=NOW)
    rel.schedule_release(db, ready, 1, 2, NOW, at=NOW)
    assert step(db, ready, at=NOW) == "handoff"
    assert studio.checks(db, 2, 1)[0]["state"] == "ready"
    saved = ed.get(db, 1)
    result = studio.run(db, ready, 1, 3, Mode.MANUAL, local_editor=False, now=NOW)
    assert result["state"] == "handoff"
    folder = Path(result["folder"])
    html = folder / "preview.html"
    original = html.read_bytes()
    html.write_bytes(original + b"author")
    with pytest.raises(Blocked, match="изменён"):
        studio.run(db, ready, 1, 3, Mode.MANUAL, local_editor=False, now=NOW)
    assert html.read_bytes() == original + b"author"
    assert ed.get(db, 1) == saved
    assert len(list(folder.parent.iterdir())) == 1
    html.write_bytes(original)
    setting(db, ready, 2, "mode", "emergency")
    with pytest.raises(Blocked, match="аварийную"):
        studio.run(db, ready, 1, 3, Mode.MANUAL, local_editor=False, now=NOW)
