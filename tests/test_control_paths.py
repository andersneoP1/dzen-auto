"""Переходы по видимым кнопкам пульта через диспетчер aiogram без Telegram API."""

import asyncio
import json
from pathlib import Path
from sqlite3 import Connection

from dzen.automation import editions as ed
from dzen.automation.releases import local
from dzen.automation.settings import control, effective, setting
from dzen.automation.worker import recheck
from dzen.config import Settings
from dzen.control.notifications import collect, deliver
from dzen.pipeline import demo
from dzen.queue import claim, enqueue
from tests.fixtures import fixture_live
from tests.test_control import NOW, OWNER, Chat


def actions(chat: Chat) -> dict[str, str]:
    return {
        button.callback_data: button.text
        for line in chat.panel.reply_markup.inline_keyboard
        for button in line
    }


async def press(chat: Chat, key: str) -> None:
    assert key in actions(chat), (key, actions(chat), chat.panel.text)
    await chat.click(key)


def test_reports_quota_and_all_service_links(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path, keys={"groq": "fixture"}, confirmed=frozenset({"groq"}))
    chat = Chat(db, cfg)

    async def test() -> None:
        await chat.send("/start")
        await press(chat, "settings")
        await press(chat, "reports:1:0")
        await press(chat, "adaptive:2:0")
        assert not control(db)["reports"] and not control(db)["adaptive"]
        await press(chat, "reports:3:1")
        await press(chat, "adaptive:4:1")
        for rev, slug in enumerate(("crm", "booking", "integration", "process"), 5):
            await press(chat, f"ask:link:{rev}:{slug}")
            await chat.send("https://example.org/" + slug)
        assert len(effective(db, cfg).service_urls) == 4
        await press(chat, "quota")
        await press(chat, "provider:9:groq")
        assert "groq · отключён" in chat.panel.text
        await press(chat, "provider:10:groq")
        assert effective(db, cfg).confirmed == {"groq"}
        await chat.send("/status")
        await press(chat, "summary")
        await press(chat, "home")
        await press(chat, "stats")
        for unit in ("day", "week", "month"):
            await press(chat, f"stats:{unit}:0")
            await press(chat, f"stats:{unit}:1")
            for topic in ("groups", "topics", "quality", "models"):
                await press(chat, f"detail:{unit}:1:{topic}:0")
                await press(chat, f"stats:{unit}:1")
            await press(chat, f"stats:{unit}:0")
        assert not db.execute("SELECT 1 FROM control_errors").fetchone()

    asyncio.run(test())


def test_retry_old_unassigned_job_retains_identity(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path)
    chat = Chat(db, cfg)
    name = "2030-03-31-1"
    enqueue(db, "produce", name, {"slot": name}, NOW - 86400)
    with db:
        db.execute(
            "UPDATE jobs SET state='failed',attempts=1,due=?,error='Blocked'", (NOW - 80000,)
        )
    for i in range(10):
        enqueue(db, "check", f"future{i}", {}, NOW + 3600 + i)

    async def test() -> None:
        await chat.send("/menu")
        await press(chat, "errors")
        await press(chat, "jobs")
        await press(chat, "jobs:1")
        await press(chat, "jobs:2")
        await press(chat, "jobs:1")
        await press(chat, "jobs:0")
        await press(chat, "job:1:0")
        key = f"retry:1:1:{NOW - 80000}"
        await press(chat, key)
        assert "Ожидает" in chat.panel.text
        await chat.click(key)
        assert "изменилось" in chat.panel.text
        job = claim(db, NOW, cfg.interval, cfg.daily)
        assert job and job["id"] == 1 and job["unique_key"] == name
        assert json.loads(job["payload"]) == {"slot": name}
        assert not db.execute("SELECT 1 FROM control_errors").fetchone()

    asyncio.run(test())


def test_studio_and_link_refresh_require_current_version(db: Connection, tmp_path: Path) -> None:
    cfg = fixture_live(db, tmp_path)
    original = ed.prepare(db, cfg, 1, at=NOW)
    ed.prepare(db, cfg, 2, at=NOW)
    chat = Chat(db, cfg)

    async def test() -> None:
        await chat.send("/start")
        await press(chat, "settings")
        await press(chat, "ask:link:1:crm")
        await chat.send("https://example.org/new-service")
        await press(chat, "home")
        await press(chat, "pubs")
        await press(chat, "card:1:pubs:0")
        await press(chat, "fields:1:1")
        await press(chat, "refresh:1:1")
        assert ed.get(db, 1)["version"] == 2
        assert ed.get(db, 1)["target"].startswith("https://example.org/new-service?")
        assert original["target"] != ed.get(db, 1)["target"]
        await chat.click("ask:approve:1:2")
        assert "Состояние изменилось" in chat.panel.text
        await chat.click("studio:1:2")
        assert "Состояние изменилось" in chat.panel.text
        await chat.click("card:1")
        await press(chat, "fields:1:2")
        await press(chat, "ask:edit:1:2:description")
        await chat.send("/cancel")
        await chat.click("ask:edit:1:2:cta")
        chat.now += 600
        await chat.send("Этот ввод уже просрочен")
        assert ed.get(db, 1)["version"] == 2
        await chat.click("card:2")
        await press(chat, "ask:approve:2:1")
        await chat.send("Учебный пример, сверены ссылки и изображения.")
        await press(chat, "ask:queue:2:2")
        await chat.send(local(chat.now).strftime("%Y-%m-%d %H:%M"))
        # Имитируем завершение процесса перед локальной записью.
        with db:
            ed.transition(db, ed.get(db, 2), "sending", chat.now, adapter="manual")
        await chat.click("card:2")
        await press(chat, "recover:2:4")
        assert ed.get(db, 2)["state"] == "handoff"
        await press(chat, "studio:2:5")
        await press(chat, "confirm:2:5:processing")
        await press(chat, "studio:2:6")
        await press(chat, "confirm:2:6:blocked")
        assert ed.get(db, 2)["state"] == "blocked" and ed.get(db, 2)["published"] is None
        await chat.click("studio:2:5")
        assert "Состояние изменилось" in chat.panel.text
        await chat.click("card:2")
        await press(chat, "studio:2:7")
        await press(chat, "confirm:2:7:studio_draft")
        assert ed.get(db, 2)["state"] == "studio_draft"
        assert not db.execute("SELECT 1 FROM control_errors").fetchone()

    asyncio.run(test())


def test_expired_quota_notice_is_retired_and_can_recur(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path, keys={"groq": "test"}, confirmed=frozenset({"groq"}))
    setting(db, cfg, 1, "reports", "0")
    chat = Chat(db, cfg)
    with db:
        db.execute(
            """INSERT INTO usage(provider,model,task,started,outcome,cooldown)
                    VALUES('groq','mock','review',?,'429',?)""",
            (NOW - 1, NOW + 60),
        )
    collect(db, cfg, NOW)
    collect(db, cfg, NOW + 60)
    assert not asyncio.run(deliver(db, chat.bot, OWNER, NOW + 60))
    with db:
        db.execute("UPDATE usage SET cooldown=?", (NOW + 180,))
    collect(db, cfg, NOW + 61)
    assert asyncio.run(deliver(db, chat.bot, OWNER, NOW + 61))
    collect(db, cfg, NOW + 62)
    assert not asyncio.run(deliver(db, chat.bot, OWNER, NOW + 62))
    assert len(chat.transport.methods("sendMessage")) == 1
    assert "09:03" in chat.transport.calls[0].text


def test_demo_review_not_picked_up_in_live_mode(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    ed.prepare(db, cfg, 1)
    ed.request_review(db, 1, 1)
    assert not recheck(db, Settings(tmp_path), NOW)
    assert ed.get(db, 1)["state"] == "review"
    assert recheck(db, cfg, NOW)
    assert ed.get(db, 1)["state"] == "reviewed"


def test_cli_retry_preserves_assigned_slot(db: Connection, tmp_path: Path) -> None:
    from argparse import Namespace

    from dzen.__main__ import run

    cfg = fixture_live(db, tmp_path)
    old = NOW - 86400
    enqueue(db, "produce", "stub-1", {"slot": "stub-1"}, old)
    with db:
        db.execute("UPDATE jobs SET state='failed',attempts=1,error='Blocked'")
    assert run(Namespace(command="retry", id=1), cfg, db) == 0
    job = db.execute("SELECT * FROM jobs").fetchone()
    assert job["scheduled"] == old and job["state"] == "ready"
    assert claim(db, job["due"], cfg.interval, cfg.daily)["id"] == job["id"]


def test_summary_and_diagnostics_distinguish_local_health_from_readiness(
    db: Connection, tmp_path: Path
) -> None:
    from dataclasses import replace

    from dzen.automation.settings import preparation_warnings
    from dzen.runtime.diagnostics import health

    cfg = Settings(tmp_path)
    data = health(cfg, True)
    assert data["ok"] and data["network"] == "not_probed"
    warnings = data["preparation_warnings"]
    assert len(warnings) == 4
    chat = Chat(db, cfg)
    asyncio.run(chat.send("/status"))
    assert all(w in chat.panel.text for w in warnings)
    cfg = replace(
        cfg,
        contact_url="https://example.org/training",
        feeds=("https://example.org/rss",),
        confirmed=frozenset({"gemini", "groq", "cloudflare"}),
        keys={"gemini": "fixture", "groq": "fixture", "cloudflare": "fixture", "account": "a" * 32},
        cf_rights=True,
        inspect_visuals=True,
    )
    assert not preparation_warnings(db, cfg)
    setting(db, cfg, 1, "provider", "groq")
    setting(db, cfg, 2, "provider", "ollama")
    issues = preparation_warnings(db, cfg)
    assert len(issues) == 2 and "пары" in issues[0] and "Ollama" in issues[1]
    assert not db.execute("SELECT 1 FROM usage").fetchone()
    assert not preparation_warnings(db, Settings(tmp_path, demo=True))


def test_studio_draft_blocks_until_checked_and_appears_in_diagnostics(
    db: Connection, tmp_path: Path
) -> None:
    from dzen.automation import releases as rel
    from dzen.runtime.diagnostics import health

    cfg = fixture_live(db, tmp_path)
    ed.prepare(db, cfg, 1, at=NOW)
    ed.decide(db, cfg, 1, 1, True, "Проверил текст и размещение учебного примера", at=NOW)
    rel.schedule_release(db, cfg, 1, 2, NOW + 3600, at=NOW)
    rel.dispatch(db, cfg, 1, 3, at=NOW)
    rel.verify_studio(db, cfg, 1, 5, "studio_draft", checked=True, at=NOW)
    assert health(cfg, at=NOW)["unresolved"] == 0
    assert health(cfg, at=NOW + 3600)["unresolved"] == 1
    assert health(Settings(tmp_path, demo=True), at=NOW + 3600)["unresolved"] == 0
    collect(db, Settings(tmp_path, demo=True), NOW + 3600)
    assert not db.execute("SELECT 1 FROM notifications WHERE event LIKE 'release:%'").fetchone()


def test_retry_available_only_while_prompt_can_still_be_submitted(
    db: Connection, tmp_path: Path
) -> None:
    cfg = fixture_live(db, tmp_path)
    ed.prepare(db, cfg, 1, at=NOW)
    chat = Chat(db, cfg)

    async def test() -> None:
        await chat.send("/start")
        await press(chat, "pubs")
        await press(chat, "card:1:pubs:0")
        key = "ask:approve:1:1"
        await press(chat, key)
        await chat.send("мало")
        assert actions(chat)[key] == "Повторить ввод"
        await press(chat, key)
        ed.decide(db, cfg, 1, 1, False, "Нужно уточнить шаги", at=NOW)
        await chat.send("Проверены цитаты, ссылки и иллюстрации.")
        assert key not in actions(chat) and "home" in actions(chat)
        await chat.click(key)
        assert key not in actions(chat) and ed.get(db, 1)["state"] == "rejected"
        await press(chat, "home")
        await press(chat, "settings")
        await press(chat, "ask:interval:1:publication")
        setting(db, cfg, 1, "publication_daily", "1")
        await chat.send("35")
        assert "ask:interval:1:publication" not in actions(chat)
        assert effective(db, cfg).publication_interval == cfg.publication_interval
        assert not db.execute("SELECT 1 FROM control_errors").fetchone()

    asyncio.run(test())


def test_each_edit_field_from_rendered_buttons_and_full_last_section(
    db: Connection, tmp_path: Path
) -> None:
    cfg = fixture_live(db, tmp_path)
    original = ed.prepare(db, cfg, 1, at=NOW)
    chat = Chat(db, cfg)
    draft = json.loads(original["draft"])
    fields = {k: draft[k] for k in ("title", "description", "cta")}
    for i, section in enumerate(draft["sections"], 1):
        fields[f"{i}.0"] = section["heading"]
        for j, value in enumerate(section["steps"], 1):
            fields[f"{i}.{j}"] = value

    async def test() -> None:
        await chat.send("/start")
        await press(chat, "articles")
        await press(chat, "card:1:articles:0")
        for key, value in fields.items():
            await press(chat, "fields:1:1")
            page = 0
            edit = "ask:edit:1:1:" + key
            while edit not in actions(chat):
                page += 1
                await press(chat, f"fields:1:1:{page}")
            await press(chat, edit)
            assert value in chat.panel.text
            await press(chat, "card:1")
        assert ed.get(db, 1)["revision"] == 1
        rev = 1
        for number in range(len(draft["sections"][-1]["steps"]), ed.MAX_SECTION_STEPS):
            await press(chat, f"ask:edit:1:{rev}:comment")
            await chat.send(f"Учебная авторская проверка шага {number + 1}.")
            rev += 1
            assert ed.get(db, 1)["revision"] == rev
        assert "Для комментария" in chat.panel.text
        assert f"ask:edit:1:{rev}:comment" not in actions(chat)
        await chat.click(f"ask:edit:1:{rev}:comment")
        assert "нет места" in chat.panel.text
        assert (
            db.execute("SELECT draft FROM articles WHERE id=1").fetchone()[0] == original["draft"]
        )
        assert not db.execute("SELECT 1 FROM control_errors").fetchone()

    asyncio.run(test())


def test_nearest_handoff_from_chat_respects_publication_interval(
    db: Connection, tmp_path: Path
) -> None:
    cfg = fixture_live(db, tmp_path)
    for aid in (1, 2):
        ed.prepare(db, cfg, aid, at=NOW)
        ed.decide(db, cfg, aid, 1, True, "Проверены текст, источники и изображения.", at=NOW)
    chat = Chat(db, cfg)
    chat.now += 47

    async def test() -> None:
        await chat.send("/start")
        for aid in (1, 2):
            await press(chat, "pubs")
            await press(chat, f"card:{aid}:pubs:0")
            await press(chat, f"ask:queue:{aid}:2")
            assert "сейчас" in chat.panel.text
            await chat.send("Сейчас")
            if aid == 1:
                assert ed.get(db, aid)["due"] == chat.now
                await press(chat, "home")
            else:
                assert "интервал" in chat.panel.text
                assert ed.get(db, aid)["state"] == "approved"
        assert not db.execute("SELECT 1 FROM publications WHERE published IS NOT NULL").fetchone()

    asyncio.run(test())
