import json
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from sqlite3 import Connection

import pytest
from bs4 import BeautifulSoup

from dzen.automation import editions as ed
from dzen.automation import releases as rel
from dzen.automation.adapters import TestPublisher
from dzen.config import Settings
from dzen.db import connect, versions
from dzen.demo import SAMPLE_REVIEW, SampleWriter
from dzen.editorial import article
from dzen.pipeline import demo
from dzen.providers import Reply
from dzen.queue import Blocked
from tests.fixtures import FixtureWriter, fixture_live

NOTE = "Сверены шаги, добавлено пояснение к проверке."
NOW = rel.parse_date("2030-01-03 09:00")


@pytest.fixture
def ready(db: Connection, tmp_path: Path) -> Settings:
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    return cfg


def queue(db: Connection, cfg: Settings, aid: int = 1, due: int = NOW, at: int = NOW) -> int:
    row = ed.prepare(db, cfg, aid, at=at)
    approved = ed.decide(db, cfg, aid, row["revision"], True, NOTE, at=at)
    return rel.schedule_release(db, cfg, aid, approved["revision"], due, at=at)["revision"]


def test_preview_does_not_authorize(db: Connection, ready: Settings) -> None:
    assert versions(db)[1] >= 1
    for aid in (1, 2):
        row = ed.prepare(db, ready, aid)
        assert row == ed.prepare(db, ready, aid)
        path = rel.preview(db, ready, aid)
        html = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
        assert len(html.select("h1")) == 1
        assert html.select("h2") and html.select("blockquote a")
        assert bool(html.select("ul li")) == (aid == 2)
        assert [img["src"] for img in html.select("img")] == ["cover.webp", "detail.webp"]
        assert html.select_one('a[href*="utm_content=demo-"]')
        with pytest.raises(Blocked):
            rel.dispatch(db, ready, aid, 1)
        with pytest.raises(Blocked):
            rel.schedule_release(db, ready, aid, 1, NOW, at=NOW)
        path.write_text("owner")
        with pytest.raises(Blocked):
            rel.preview(db, ready, aid)
        assert path.read_text() == "owner"


def test_changes_need_review_and_author(db: Connection, ready: Settings) -> None:
    rev = queue(db, ready)
    original = article(db, 1)
    draft = ed.revised(
        json.loads(original["draft"]), "title", "Как проверить передачу заявки между сайтом и CRM"
    )
    row = ed.edit_draft(db, ready, 1, rev, draft)
    assert row["version"] == 2 and row["state"] == "draft"
    assert row["due"] is row["approved_hash"] is None
    with pytest.raises(Blocked):
        ed.edit_draft(db, ready, 1, rev, draft)
    with pytest.raises(Blocked):
        ed.decide(db, ready, 1, row["revision"], True, NOTE)
    for field in ("description", "cta", "1.0", "1.1", "comment"):
        assert ed.revised(draft, field, "Добавьте контрольный вопрос.") != draft
    for field in ("0.1", "6.7", "evidence", "6.6"):
        with pytest.raises(Blocked):
            ed.revised(draft, field, "Проба")
    pending = ed.request_review(db, 1, row["revision"])
    row = ed.review_copy(db, ready, 1, pending["revision"])
    assert row["state"] == "reviewed"
    declined = ed.decide(db, ready, 1, row["revision"], False, "Сверить пример")
    assert declined["state"] == "rejected"
    assert article(db, 1) == original
    assert (
        db.execute("SELECT draft FROM editions WHERE article_id=1 AND version=1").fetchone()[0]
        == original["draft"]
    )
    assert db.execute("SELECT COUNT(*) FROM edition_reviews").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM usage").fetchone()[0] == 0


def test_local_checks_and_stale_review(db: Connection, ready: Settings) -> None:
    row = ed.prepare(db, ready, 1)
    draft = ed.revised(json.loads(row["draft"]), "title", "Шок!")
    row = ed.edit_draft(db, ready, 1, 1, draft)
    row = ed.request_review(db, 1, row["revision"])
    row = ed.review_copy(db, ready, 1, row["revision"])
    assert row["state"] == "changes"
    assert db.execute("SELECT provider FROM edition_reviews").fetchone()[0] == "local"
    row = ed.edit_draft(db, ready, 1, row["revision"], json.loads(article(db, 1)["draft"]))
    pending = ed.request_review(db, 1, row["revision"])

    class RacingWriter(SampleWriter):
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            assert not db.in_transaction
            ed.decide(db, ready, 1, pending["revision"], False, "Снято автором")
            return super().ask(task, prompt, exclude=exclude)

    with pytest.raises(Blocked):
        ed.review_copy(db, ready, 1, pending["revision"], writer=RacingWriter())
    assert ed.get(db, 1)["state"] == "rejected"
    assert db.execute("SELECT count(*) FROM edition_reviews").fetchone()[0] == 1


def test_calendar_reschedule_limits_and_carry(db: Connection, ready: Settings) -> None:
    first = queue(db, ready, 1, NOW + 10800)
    with pytest.raises(Blocked, match="интервал"):
        queue(db, ready, 2, NOW + 1)
    assert ed.get(db, 2)["state"] == "approved"
    rel.schedule_release(db, ready, 2, 2, NOW + 21600, at=NOW)
    with pytest.raises(Blocked, match="лимит"):
        queue(db, ready, 3, NOW + 32400)
    with pytest.raises(Blocked, match="интервал"):
        rel.dispatch(db, ready, 1, first, test=True, at=NOW + 21000)
    third = rel.schedule_release(db, ready, 3, 2, NOW + 15 * 3600, at=NOW)
    assert rel.local(third["due"]).hour == 0
    assert len(rel.calendar(db, NOW, NOW + 15 * 3600)) == 2
    assert rel.schedule_release(db, ready, 3, third["revision"], None, at=NOW)["due"] is None
    with pytest.raises(Blocked):
        rel.dispatch(db, ready, 1, first, test=True, at=NOW)
    assert rel.parse_date("2030-01-03T06:00:00+00:00") == NOW
    with pytest.raises(Blocked):
        rel.parse_date("завтра")


@pytest.mark.parametrize("crash", [TimeoutError, KeyboardInterrupt])
def test_failure_between_receipt_and_commit(
    db: Connection, ready: Settings, monkeypatch: pytest.MonkeyPatch, crash: type
) -> None:
    rev = queue(db, ready)
    send = TestPublisher.publish

    def lost(*args: object, **kwargs: object) -> None:
        assert not db.in_transaction
        send(*args, **kwargs)
        raise crash()

    monkeypatch.setattr(TestPublisher, "publish", lost)
    with pytest.raises(crash):
        rel.dispatch(db, ready, 1, rev, test=True, at=NOW)
    with closing(connect(ready.home)) as other:
        row = ed.get(other, 1)
        assert row["state"] == ("uncertain" if crash is TimeoutError else "sending")
        with pytest.raises(Blocked):
            rel.dispatch(other, ready, 1, row["revision"], test=True, at=NOW)
        done = rel.reconcile(other, ready, 1, row["revision"], at=NOW + 100)
        assert done["published"] == NOW and not done["url"]
        assert done == rel.dispatch(other, ready, 1, rev, test=True, at=NOW + 200)
        assert other.execute("SELECT count(*) FROM test_receipts").fetchone()[0] == 1


def test_manual_only(db: Connection, ready: Settings) -> None:
    rev = queue(db, ready)
    row = rel.dispatch(db, ready, 1, rev, at=NOW)
    assert row["state"] == "handoff" and row["external_id"].startswith("local:")
    assert not row["published"]
    assert rel.dispatch(db, ready, 1, rev, at=NOW) == row
    with pytest.raises(Blocked):
        rel.verify_studio(
            db,
            ready,
            1,
            row["revision"],
            "published",
            checked=True,
            url="https://dzen.ru/a/example",
            moment=NOW,
            at=NOW,
        )
    with pytest.raises(Blocked):
        ed.edit_draft(db, ready, 1, row["revision"], json.loads(row["draft"]))
    assert len(list((ready.home / "handoff").rglob("*.webp"))) == 2


def test_manual_verification_and_url_uniqueness(db: Connection, tmp_path: Path) -> None:
    cfg = fixture_live(db, tmp_path)
    now = int(time.time())
    for i in (1, 2):
        rev = queue(db, cfg, i, now, now)
        with pytest.raises(Blocked):
            rel.dispatch(db, cfg, i, rev, test=True, at=now)
        row = rel.dispatch(db, cfg, i, rev, at=now)
        check = rel.verify_studio
        for state in ("studio_draft", "scheduled", "processing"):
            row = check(db, cfg, i, row["revision"], state, checked=True, moment=now + 3600, at=now)
        for link in (
            "http://dzen.ru/a/Example",
            "https://dzen.ru",
            "https://dzen.ru.evil/a/Example",
            "https://evil@dzen.ru/a/Example",
            "https://dzen.ru/a/../../",
        ):
            with pytest.raises(Blocked):
                check(
                    db,
                    cfg,
                    i,
                    row["revision"],
                    "published",
                    checked=True,
                    url=link,
                    moment=now,
                    at=now,
                )
        link = "https://dzen.ru/a/EXAMPLE_1"
        with pytest.raises(Blocked):
            check(
                db,
                cfg,
                i,
                row["revision"],
                "published",
                checked=False,
                url=link,
                moment=now,
                at=now,
            )
        if i == 1:
            done = check(
                db,
                cfg,
                i,
                row["revision"],
                "published",
                checked=True,
                url=link + "?share=1",
                moment=now,
                at=now,
            )
            assert done["url"] == link and done["published"] == now
            assert (
                check(db, cfg, i, row["revision"], "published", checked=True, url=link, moment=now)
                == done
            )
        else:
            with pytest.raises(Blocked, match="закреплён"):
                check(
                    db,
                    cfg,
                    i,
                    row["revision"],
                    "published",
                    checked=True,
                    url=link,
                    moment=now,
                    at=now,
                )
        now += 10800


def test_reviewer_different_model_and_frozen_target(db: Connection, tmp_path: Path) -> None:
    for model in ("openrouter/free", "OPENROUTER/auto", "unknown", "vendor/mock-writer:free"):
        assert not ed.independent("groq", "mock-writer", "openrouter", model, False)
        assert not ed.independent("openrouter", model, "groq", "mock-writer", False)
    assert not ed.independent("Groq", "first", "groq", "second", False)
    assert not ed.independent("sample", "first", "gemini", "second", False)
    assert ed.independent("openrouter", "company/actual:free", "groq", "other", False)
    cfg = fixture_live(db, tmp_path)
    row = ed.prepare(db, cfg, 1)
    new = replace(cfg, contact_url="https://example.org/new")
    assert ed.package(db, new, row).blocks[-1].url == row["target"]
    edited = ed.edit_draft(db, new, 1, 1, json.loads(row["draft"]), refresh_link=True)
    assert "/new?" in edited["target"]
    pending = ed.request_review(db, 1, edited["revision"])

    class SameModel(FixtureWriter):
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            return replace(
                super().ask(task, prompt, exclude=exclude), model="some/mock-writer:free"
            )

    with pytest.raises(Blocked, match="модель"):
        ed.review_copy(db, new, 1, pending["revision"], writer=SameModel())
    assert (
        ed.review_copy(db, new, 1, pending["revision"], writer=FixtureWriter())["state"]
        == "reviewed"
    )


def test_rewrite_requires_independent_resume(db: Connection, tmp_path: Path) -> None:
    from dzen.control.actions import route, submit
    from dzen.providers import InvalidReply

    cfg = fixture_live(db, tmp_path)
    original = article(db, 1)
    first = ed.prepare(db, cfg, 1)
    note = "Уточнить порядок проверки заявки"
    with pytest.raises(Blocked):
        ed.request_rewrite(db, 1, 1, "Написать автору sample@example.org")
    card = route(db, cfg, "card:1", NOW)
    assert ("На доработку", "ask:rewrite:1:1") in sum(card.rows, [])
    pending = submit(db, cfg, "rewrite:1:1", note, NOW)
    assert "редактуру" in pending.text and "К запуску" in str(pending.rows)
    with pytest.raises(Blocked):
        ed.request_rewrite(db, 1, 1, note)
    calls = []

    class Rewrite:
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            assert not db.in_transaction and task == "revise"
            context = json.loads(prompt.split("\nДАННЫЕ\n")[1])
            assert context["feedback"]["issues"] == [note]
            calls.append(task)
            draft = ed.revised(
                context["previous"],
                "title",
                "Как проверить передачу заявки между сайтом и CRM"
                if len(calls) == 1
                else "Передача заявки в CRM и контроль статуса",
            )
            return Reply(json.dumps(draft, ensure_ascii=False), "gemini", "mock-editor")

    changed = replace(cfg, contact_url="https://example.org/changed")
    copy = ed.review_copy(db, changed, 1, 2, writer=Rewrite())
    assert copy["revision"] == 3 and copy["version"] == 2
    assert (copy["state"], copy["writer"], copy["writer_model"]) == (
        "review",
        "gemini",
        "mock-editor",
    )
    assert copy["target"] == first["target"] and copy["rewrite_note"] is None
    with pytest.raises(Blocked):
        ed.decide(db, cfg, 1, 3, True, NOTE)
    with pytest.raises(Blocked):
        ed.review_copy(db, cfg, 1, 2, writer=Rewrite())
    with pytest.raises(Blocked, match="модель"):
        ed.review_copy(db, cfg, 1, 3, writer=FixtureWriter())

    class Reviewer:
        def __init__(self, remarks: list):
            self.remarks = remarks

        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            assert task == "review" and exclude == "gemini" and not db.in_transaction
            return Reply(
                json.dumps(
                    SAMPLE_REVIEW | {"approved": not self.remarks, "unsupported": self.remarks},
                    ensure_ascii=False,
                ),
                "groq",
                "mock-independent",
            )

    with pytest.raises(InvalidReply):
        ed.review_copy(db, cfg, 1, 3, writer=Reviewer([{"reason": "Нет фрагмента"}]))
    result = ed.review_copy(
        db, cfg, 1, 3, writer=Reviewer([{"fragment": "статус", "reason": "Уточните способ сверки"}])
    )
    assert result["state"] == "changes"
    assert "Уточните способ сверки" in route(db, cfg, "card:1", NOW).text
    ed.request_rewrite(db, 1, 4, note)
    with closing(connect(tmp_path)) as other:
        ed.review_copy(other, cfg, 1, 5, writer=Rewrite())
        assert ed.review_copy(other, cfg, 1, 6, writer=Reviewer([]))["state"] == "reviewed"
    assert ed.remaining_rewrites(db, 1) == 0
    with pytest.raises(Blocked, match="Лимит"):
        ed.request_rewrite(db, 1, 7, note)
    assert ed.decide(db, cfg, 1, 7, True, NOTE)["state"] == "approved"
    assert calls == ["revise", "revise"] and article(db, 1) == original
    assert db.execute("SELECT COUNT(*) FROM editions").fetchone()[0] == 3
    assert db.execute("SELECT COUNT(*) FROM edition_reviews").fetchone()[0] == 2


def test_rewrite_cancelled_before_answer(db: Connection, tmp_path: Path) -> None:
    cfg = fixture_live(db, tmp_path)
    row = ed.prepare(db, cfg, 1)
    ed.request_rewrite(db, 1, 1, "Уточнить название")

    class LateWriter:
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            assert not db.in_transaction
            ed.decide(db, cfg, 1, 2, False, "Отменено автором")
            draft = ed.revised(
                json.loads(row["draft"]),
                "title",
                "Как проверить передачу заявки между сайтом и CRM",
            )
            return Reply(json.dumps(draft), "gemini", "mock-editor")

    with pytest.raises(Blocked):
        ed.review_copy(db, cfg, 1, 2, writer=LateWriter())
    assert ed.get(db, 1)["state"] == "rejected"
    assert ed.get(db, 1)["draft"] == row["draft"]
    assert db.execute("SELECT COUNT(*) FROM editions").fetchone()[0] == 1


@pytest.mark.parametrize("recorded", [True, False])
def test_interrupted_dispatch_recovers_after_restart_once(
    db: Connection, ready: Settings, monkeypatch: pytest.MonkeyPatch, recorded: bool
) -> None:
    from dzen.automation.settings import setting
    from dzen.automation.worker import step

    rev = queue(db, ready)
    send = TestPublisher.publish

    def interrupt(*args: object, **kwargs: object) -> None:
        if recorded:
            send(*args, **kwargs)
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(TestPublisher, "publish", interrupt)
        with pytest.raises(KeyboardInterrupt):
            rel.dispatch(db, ready, 1, rev, test=True, at=NOW)
    with closing(connect(ready.home)) as other:
        setting(other, ready, 1, "mode", "running")
        assert step(other, ready, at=NOW + 119) == "idle"
        assert step(other, ready, at=NOW + 120) == "recovery"
        if not recorded:
            assert ed.get(other, 1)["state"] == "queued"
            assert step(other, ready, at=NOW + 121) == "handoff"
        assert ed.get(other, 1)["state"] == "simulated"
        assert ed.get(other, 1)["published"] == (NOW if recorded else NOW + 121)
        assert step(other, ready, at=NOW + 140) == "idle"
        assert other.execute("SELECT COUNT(*) FROM test_receipts").fetchone()[0] == 1
        assert not (ready.home / "handoff").exists()


def test_emergency_covers_cli_and_manual_handoff(db: Connection, ready: Settings) -> None:
    import argparse

    from dzen.__main__ import run
    from dzen.automation.settings import setting

    rev = queue(db, ready)
    setting(db, ready, 1, "mode", "emergency")
    for test in (False, True):
        with pytest.raises(Blocked, match="аварийную"):
            rel.dispatch(db, ready, 1, rev, test=test, at=NOW)
    assert ed.get(db, 1)["state"] == "queued"
    with pytest.raises(Blocked, match="аварийная"):
        run(argparse.Namespace(command="work"), ready, db)
    assert not db.execute("SELECT 1 FROM test_receipts").fetchone()
    assert not (ready.home / "handoff").exists()


def test_alias_route_does_not_authorize_an_old_version(db: Connection, tmp_path: Path) -> None:
    cfg = fixture_live(db, tmp_path)
    row = ed.prepare(db, cfg, 1)
    # Имитируем чтение версии, у которой сохранился только псевдоним бесплатного маршрута.
    with db:
        db.execute("""UPDATE editions SET writer='openrouter',writer_model='openrouter/free'
                 WHERE article_id=1 AND version=1""")
    with pytest.raises(Blocked, match="модели"):
        ed.decide(db, cfg, 1, row["revision"], True, NOTE)
    with pytest.raises(Blocked, match="модель"):
        ed.request_review(db, 1, row["revision"])
    assert ed.get(db, 1)["revision"] == row["revision"]
    assert not db.execute("SELECT 1 FROM usage").fetchone()


def test_calendar_is_independent_from_job_settings(db: Connection, ready: Settings) -> None:
    from dzen.automation.settings import effective, setting

    cfg = replace(ready, daily=3, interval=60, publication_daily=1, publication_interval=7200)
    queue(db, cfg)
    with pytest.raises(Blocked, match="интервал"):
        queue(db, cfg, 2, NOW + 3600)
    setting(db, cfg, 1, "daily", "2")
    with pytest.raises(Blocked, match="лимит"):
        rel.schedule_release(db, cfg, 2, 2, NOW + 10800, at=NOW)
    setting(db, cfg, 2, "publication_daily", "2")
    rel.schedule_release(db, cfg, 2, 2, NOW + 10800, at=NOW)
    setting(db, cfg, 3, "publication_interval", "240")
    with pytest.raises(Blocked, match="интервал"):
        rel.dispatch(db, cfg, 1, 3, test=True, at=NOW)
    assert ed.get(db, 1)["state"] == "queued"
    assert effective(db, cfg).interval == 60
    assert not db.execute("SELECT * FROM test_receipts").fetchone()


def test_queue_now_uses_the_same_instant_across_second_boundary(
    db: Connection, ready: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dzen.automation.__main__ import arguments, execute

    ed.prepare(db, ready, 1, at=NOW)
    ed.decide(db, ready, 1, 1, True, NOTE, at=NOW)
    args = arguments().parse_args(["--demo", "queue", "1", "2", "now"])
    instants = iter((NOW, NOW + 1))
    with monkeypatch.context() as clock:
        clock.setattr(time, "time", lambda: next(instants, NOW + 1))
        execute(args, db, ready)
    row = ed.get(db, 1)
    assert row["due"] == row["updated"] == NOW
    assert row["state"] == "queued" and row["published"] is None
    with pytest.raises(Blocked):
        rel.parse_date("сейчас")
