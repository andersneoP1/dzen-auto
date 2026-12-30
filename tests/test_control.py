import asyncio
import io
import json
from collections.abc import AsyncGenerator
from pathlib import Path
from sqlite3 import Connection
from typing import Any
from zipfile import ZipFile

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import TelegramMethod
from aiogram.types import Message, Update

from dzen.analytics.reporting import window
from dzen.automation import editions as ed
from dzen.automation.releases import parse_date
from dzen.automation.settings import control, effective, quota, setting
from dzen.automation.worker import step
from dzen.config import Settings, service_url
from dzen.control.actions import route
from dzen.control.bot import dispatcher
from dzen.control.notifications import collect, deliver, notify
from dzen.control.setup import Credentials, credentials, save
from dzen.control.views import MENU
from dzen.demo import seed
from dzen.pipeline import demo
from dzen.providers import BudgetGuard
from dzen.queue import Blocked, enqueue, schedule

OWNER = 712345
BOT_ID = 12345678
NOW = parse_date("2030-04-01 09:00")
USER = {"id": OWNER, "first_name": "Автор", "is_bot": False}
ROBOT = {"id": BOT_ID, "first_name": "Пульт", "is_bot": True}
CHAT = {"id": OWNER, "type": "private"}
TOKEN = str(BOT_ID) + ":" + "x" * 35


def message(mid: int = 101) -> dict:
    return {"message_id": mid, "date": NOW, "chat": CHAT, "from": ROBOT, "text": "Пульт"}


class MockTelegram(BaseSession):
    def __init__(self, db: Connection):
        super().__init__()
        self.db = db
        self.calls: list[TelegramMethod] = []
        self.fail: dict[str, str] = {}

    async def close(self) -> None:
        pass

    async def stream_content(self, *args: Any, **kwargs: Any) -> AsyncGenerator[bytes]:
        raise AssertionError("Скачивание из сети")
        yield b""

    async def make_request(
        self, bot: Bot, method: TelegramMethod, timeout: int | None = None
    ) -> Any:
        assert not self.db.in_transaction
        self.calls.append(method)
        name = method.__api_method__
        if name != "answerCallbackQuery":
            assert method.chat_id == OWNER
        failure = self.fail.pop(name, "")
        if failure == "network":
            raise TelegramNetworkError(method, "test-only")
        if failure == "429":
            raise TelegramRetryAfter(method, "test-only", retry_after=63)
        if failure:
            raise TelegramBadRequest(method, failure)
        if name in ("sendMessage", "sendPhoto", "sendDocument"):
            return Message.model_validate(message(100 + len(self.calls)))
        return True

    def methods(self, name: str) -> list:
        return [v for v in self.calls if v.__api_method__ == name]


class Chat:
    def __init__(self, db: Connection, cfg: Settings):
        self.transport = MockTelegram(db)
        self.bot = Bot(TOKEN, session=self.transport)
        self.now = NOW
        self.dp = dispatcher(db, cfg, OWNER, clock=lambda: self.now)
        self.uid = 0

    async def send(
        self,
        value: str,
        *,
        click: bool = False,
        uid: int | None = None,
        sender: int = OWNER,
        group: bool = False,
        anchor: int = 101,
    ) -> None:
        self.uid += 1
        person = USER | {"id": sender}
        chat = {"id": -111, "type": "group"} if group else CHAT
        if click:
            data = {
                "callback_query": {
                    "id": str(self.uid),
                    "from": person,
                    "chat_instance": "test",
                    "message": message(anchor) | {"chat": chat},
                    "data": value,
                }
            }
        else:
            data = {"message": message(self.uid) | {"chat": chat, "from": person, "text": value}}
        update = Update.model_validate({"update_id": uid or self.uid, **data})
        await self.dp.feed_update(self.bot, update)

    async def click(self, action: str) -> None:
        await self.send(action, click=True)
        for line in self.panel.reply_markup.inline_keyboard:
            for button in line:
                assert 1 <= len(button.callback_data.encode()) <= 64
        assert len(self.panel.text.encode("utf-16-le")) <= 8192

    @property
    def panel(self) -> TelegramMethod:
        return next(
            v
            for v in reversed(self.transport.calls)
            if v.__api_method__ in ("sendMessage", "editMessageText")
        )


def test_aiogram_owner_navigation_single_message(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path)
    seed(db)
    chat = Chat(db, cfg)

    async def exercise() -> None:
        await chat.send("/start", sender=OWNER + 1)
        await chat.send("/start", group=True)
        await chat.send("stop", click=True, sender=OWNER + 1)
        await chat.send("stop", click=True, group=True)
        assert not chat.transport.calls
        await chat.send("/start")
        assert "Пульт автора" in chat.panel.text
        await chat.send("stop", click=True, anchor=42)
        assert control(db)["mode"] == "paused"
        for line in MENU[:-1]:
            for label, action in line:
                await chat.click(action)
                assert chat.panel.text
                assert chat.panel.reply_markup.inline_keyboard[-1][-1].callback_data == "home", (
                    label
                )
                await chat.click("home")
        await chat.click("topic:1:0")
        await chat.click("hold:1:planned:0")
        assert "Вернуть" in chat.panel.reply_markup.inline_keyboard[0][0].text
        await chat.click("hold:1:held:0")
        await chat.click("mode:1:running")
        assert control(db)["mode"] == "running"
        chat.transport.fail["answerCallbackQuery"] = "network"
        await chat.click("stop")
        assert control(db)["mode"] == "emergency"
        await chat.click("mode:3:running")
        assert control(db)["mode"] == "emergency"
        await chat.click("mode:3:paused")
        await chat.click("daily:4:3")
        assert effective(db, cfg).daily == 3
        await chat.click("ask:link:5:crm")
        await chat.send("https://example.org/a?token=test")
        assert not effective(db, cfg).service_urls
        await chat.click("ask:link:5:crm")
        await chat.send("https://example.org/lead")
        assert service_url(effective(db, cfg), "CRM").endswith("/lead")
        await chat.click("provider:6:gemini")
        assert control(db)["revision"] == 6
        await chat.send("/stop")
        assert control(db)["mode"] == "emergency"
        assert len(chat.transport.methods("sendMessage")) == 1
        # Четыре чужих обновления, старое сообщение и первый /start не дают editMessageText.
        edits = chat.transport.methods("editMessageText")
        assert len(edits) == chat.uid - 6
        assert {operation.message_id for operation in edits} == {101}
        assert db.execute("SELECT COUNT(*) FROM control_errors").fetchone()[0] == 0

    asyncio.run(exercise())


def test_article_to_handoff_and_album(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    chat = Chat(db, cfg)

    async def exercise() -> None:
        await chat.send("/start")
        await chat.click("articles")
        await chat.click("card:1:articles:0")
        await chat.click("prepare:1")
        await chat.click("read:1:0")
        assert "CRM" in chat.panel.text
        await chat.click("read:1:1")
        assert "utm_source=dzen" in chat.panel.text
        await chat.click("media:1:0")
        await chat.click("picture:1:cover:0")
        await chat.click("picture:1:detail:0")
        assert len(chat.transport.methods("sendPhoto")) == 1
        assert len(chat.transport.methods("editMessageMedia")) == 1
        await chat.click("fields:1:1")
        await chat.click("fields:1:1:1")
        await chat.click("ask:edit:1:1:title")
        await chat.send("Как проверить передачу заявки между сайтом и CRM")
        await chat.click("ask:edit:1:2:comment")
        await chat.send("Сравните ответ формы с отметкой в карточке покупателя.")
        assert "отметкой" in ed.get(db, 1)["draft"]
        await chat.click("review:1:3")
        assert step(db, cfg, at=NOW) == "paused"
        await chat.click("mode:1:running")
        assert step(db, cfg, at=NOW) == "review"
        assert ed.get(db, 1)["state"] == "reviewed"
        await chat.click("ask:approve:1:5")
        await chat.send("Дополнен порядок проверки, сверены ссылки и изображения.")
        assert ed.get(db, 1)["state"] == "approved"
        await chat.click("ask:queue:1:6")
        await chat.send("2030-04-01 14:00")
        await chat.click("unqueue:1:7")
        await chat.click("ask:queue:1:8")
        await chat.send("2030-04-01 18:00")
        await chat.click("handoff:1:9")
        assert ed.get(db, 1)["state"] == "handoff"
        await chat.click("pack:1:11")
        assert chat.transport.methods("sendDocument")[0].protect_content is False
        document = chat.transport.methods("sendDocument")[0].document
        with ZipFile(io.BytesIO(document.data)) as archive:
            assert set(archive.namelist()) == {
                "cover.webp",
                "detail.webp",
                "blocks.json",
                "preview.html",
                "article.txt",
            }
            assert "отметкой" in archive.read("article.txt").decode()
        await chat.click("history:1:0")
        await chat.click("prepare:2")
        await chat.click("ask:reject:2:1")
        await chat.send("Уточнить шаг проверки")
        assert ed.get(db, 2)["state"] == "rejected"
        await chat.click("ask:edit:2:2:1.1")
        chat.now += 601
        await chat.send("Ввод просрочен.")
        assert ed.get(db, 2)["revision"] == 2
        assert len(chat.transport.methods("sendMessage")) == 1
        assert not db.execute("SELECT 1 FROM usage").fetchone()
        assert not db.execute("SELECT 1 FROM control_errors").fetchone()

    asyncio.run(exercise())


def test_dedup_and_transport_failure(db: Connection, tmp_path: Path) -> None:
    chat = Chat(db, Settings(tmp_path))

    async def exercise() -> None:
        await chat.send("/start")
        await chat.send("stop", click=True, uid=100)
        await chat.send("stop", click=True, uid=100)
        assert control(db)["revision"] == 2
        chat.transport.fail["editMessageText"] = "message is not modified"
        await chat.send("/menu")
        assert len(chat.transport.methods("sendMessage")) == 1
        chat.transport.fail["editMessageText"] = "message to edit not found"
        await chat.send("/menu")
        assert len(chat.transport.methods("sendMessage")) == 2
        chat.transport.fail["editMessageText"] = "network"
        await chat.send("/status")
        assert (
            db.execute("SELECT error FROM control_errors").fetchone()[0] == "TelegramNetworkError"
        )
        await chat.send("/menu")
        assert "Пульт" in chat.panel.text

    asyncio.run(exercise())


def test_reports_quota_and_retries(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path, keys={"groq": "fixture"}, confirmed=frozenset({"groq"}))
    assert window("month", NOW, True) == (parse_date("2030-03-01"), parse_date("2030-04-01"))
    with db:
        db.execute(
            """INSERT INTO usage(provider,model,task,started,outcome,cooldown)
            VALUES('groq','mock','write',?,'429',?)""",
            (NOW - 1, NOW + 3600),
        )
    collect(db, cfg, NOW)
    collect(db, cfg, NOW)
    events = [r[0] for r in db.execute("SELECT event FROM notifications")]
    assert len(events) == 4 and any(s.startswith("quota:groq") for s in events)
    notify(db, "cost", "Тест СТОП", NOW)
    chat = Chat(db, cfg)

    async def exercise() -> None:
        chat.transport.fail["sendMessage"] = "429"
        assert not await deliver(db, chat.bot, OWNER, NOW)
        assert not await deliver(db, chat.bot, OWNER, NOW + 62)
        chat.transport.fail["sendMessage"] = "network"
        assert not await deliver(db, chat.bot, OWNER, NOW + 63)
        assert await deliver(db, chat.bot, OWNER, NOW + 64)
        assert (
            db.execute("SELECT count(*) FROM notifications WHERE state='sent'").fetchone()[0] == 1
        )
        assert TOKEN not in str(chat.transport.calls)

    asyncio.run(exercise())


def test_provider_permissions_and_schedule(db: Connection, tmp_path: Path) -> None:
    from dzen.automation.releases import local

    cfg = Settings(
        tmp_path, keys={"groq": "fixture", "gemini": "old"}, confirmed=frozenset({"groq"})
    )
    guard = BudgetGuard(db, cfg)
    assert guard.enabled("groq") and not guard.enabled("gemini")
    with pytest.raises(Blocked):
        setting(db, cfg, 1, "provider", "gemini")
    setting(db, cfg, 1, "provider", "groq")
    with pytest.raises(Blocked):
        guard.reserve("groq", "write")
    setting(db, cfg, 2, "provider", "groq")
    assert guard.enabled("groq")
    setting(db, cfg, 3, "mode", "emergency")
    assert not guard.enabled("groq") and not guard.enabled("ollama")
    assert len(quota(db, cfg, NOW)) >= 5
    future = local(NOW)
    schedule(db, 3, future)
    setting(db, cfg, 4, "daily", "2")
    assert db.execute("SELECT count(*) FROM jobs WHERE state='ready'").fetchone()[0] == 2
    setting(db, cfg, 5, "daily", "3")
    assert db.execute("SELECT count(*) FROM jobs WHERE state='ready'").fetchone()[0] == 3
    for i in range(10):
        enqueue(db, "check", f"test-{i}", {}, NOW + i)
    assert "из 3" in route(db, cfg, "jobs:1", NOW).text
    with db:
        db.execute("UPDATE jobs SET state='failed',attempts=3 WHERE id=4")
    route(db, cfg, f"retry:4:3:{NOW}", NOW)
    with pytest.raises(Blocked):
        route(db, cfg, f"retry:4:3:{NOW}", NOW)


def test_config_without_wizard(tmp_path: Path) -> None:
    path = tmp_path / "local" / "telegram.json"
    with pytest.raises(Blocked):
        credentials(path)
    with pytest.raises(Blocked):
        Credentials(0, TOKEN)
    with pytest.raises(Blocked):
        Credentials(OWNER, "bad")
    original = Credentials(OWNER, TOKEN)
    save(original, path)
    assert credentials(path) == original
    assert TOKEN not in repr(original)
    assert json.loads(path.read_text())["owner"] == OWNER


def test_worker_owner_studio_and_utm_in_one_flow(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Рабочие ветви кода, но только временная БД, учебные права и ложные транспорты."""
    import base64
    import socket
    from urllib.parse import parse_qsl, urlsplit

    import httpx

    from dzen.analytics.reporting import report
    from dzen.analytics.traffic import import_rows
    from dzen.demo import SampleWriter
    from dzen.editorial import article, encode
    from dzen.visuals import SAMPLE_DIR

    def offline(*args: object, **kwargs: object) -> None:
        pytest.fail("Запрос за пределами теста")

    cfg = Settings(
        tmp_path,
        contact_url="https://example.org/contact",
        # Явная смена ролей проверяет совместимость с прежним порядком.
        authors=("openrouter",),
        reviewers=("gemini",),
        cf_rights=True,
        keys={"cloudflare": "test", "openrouter": "test", "gemini": "test", "account": "a" * 32},
        confirmed=frozenset({"cloudflare", "openrouter", "gemini"}),
    )
    seed(db)
    chat = Chat(db, cfg)
    monkeypatch.setattr("dzen.providers.time.time", lambda: chat.now)
    calls = []

    def mock(req: httpx.Request) -> httpx.Response:
        assert not db.in_transaction
        pending = db.execute("SELECT provider,task FROM usage WHERE outcome='reserved'").fetchall()
        assert len(pending) == 1
        provider, task = pending[0]
        calls.append(task)
        data = json.loads(req.content)
        if provider == "ollama":
            obj = {"message": {"content": "Проверить поля."}}
        elif provider == "cloudflare":
            raw = (SAMPLE_DIR / f"crm-{task}.webp").read_bytes()
            obj = {"success": True, "result": {"image": base64.b64encode(raw).decode()}}
        elif provider == "openrouter":
            prompt = data["messages"][0]["content"]
            if task == "revise":
                context = json.loads(prompt.split("\nДАННЫЕ\n")[1])
                assert "статус" in context["feedback"]["issues"][0]
                text = encode(
                    ed.revised(
                        context["previous"],
                        "title",
                        "Как проверить передачу заявки между сайтом и CRM",
                    )
                )
            else:
                text = SampleWriter().ask(task, prompt).text
            obj = {"choices": [{"message": {"content": text}}], "model": "example/writer:free"}
        else:
            assert provider == "gemini" and task == "review"
            if calls.count("review") == 2:
                return httpx.Response(429, headers={"retry-after": "120"})
            text = encode({"approved": True, "unsupported": [], "issues": []})
            obj = {
                "candidates": [{"content": {"parts": [{"text": text}]}}],
                "modelVersion": "review-test",
            }
        return httpx.Response(200, json=obj)

    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: client(**(kw | {"transport": httpx.MockTransport(mock)}))
    )

    async def exercise() -> None:
        # Windows создаёт внутреннюю пару сокетов при запуске asyncio.
        monkeypatch.setattr(socket, "getaddrinfo", offline)
        monkeypatch.setattr(socket.socket, "connect", offline)
        await chat.send("/start")
        await chat.click("mode:1:running")
        assert step(db, cfg, at=chat.now) == "done"
        first = article(db, 1)
        assert ed.get(db, 1)["state"] == "reviewed"
        await chat.click("card:1")
        await chat.click("ask:rewrite:1:1")
        await chat.send("Уточнить статус заявки в CRM")
        assert ed.get(db, 1)["rewrite_note"]
        assert step(db, cfg, at=chat.now) == "review"
        assert ed.get(db, 1)["version"] == 2
        assert step(db, cfg, at=chat.now) == "review"
        assert db.execute("SELECT due FROM review_wait").fetchone()[0] == NOW + 120
        chat.now += 119
        assert step(db, cfg, at=chat.now) == "idle"
        assert calls.count("review") == 2
        chat.now += 1
        assert step(db, cfg, at=chat.now) == "review"
        assert ed.get(db, 1)["state"] == "reviewed"
        assert not db.execute("SELECT * FROM review_wait").fetchone()
        assert article(db, 1) == first
        await chat.click("ask:approve:1:4")
        await chat.send("Уточнён порядок сверки, проверены изображения и переход.")
        await chat.click("ask:queue:1:5")
        await chat.send("2030-04-01 10:30")
        chat.now = parse_date("2030-04-01 10:30")
        assert step(db, cfg, at=chat.now - 1) == "idle"
        assert step(db, cfg, at=chat.now) == "handoff"
        assert step(db, cfg, at=chat.now) == "idle"
        await chat.click("pack:1:8")
        assert len(chat.transport.methods("sendDocument")) == 1
        assert report(db, cfg, "day", chat.now)["totals"]["published"] == 0
        await chat.click("studio:1:8")
        await chat.click("confirm:1:8:studio_draft")
        await chat.click("ask:scheduled:1:9")
        await chat.send("2030-04-01 12:00")
        assert ed.get(db, 1)["state"] == "scheduled"
        chat.now = parse_date("2030-04-01 12:01")
        await chat.click("ask:published:1:10")
        await chat.send("2030-04-01 12:00 https://dzen.ru/a/MockOnly01?test=1")
        pub = ed.get(db, 1)
        assert pub["state"] == "published" and pub["url"] == "https://dzen.ru/a/MockOnly01"
        utm = dict(parse_qsl(urlsplit(pub["target"]).query))
        rows = [utm | {"date": "2030-04-01", "visits": 5, "conversions": 1}]
        assert import_rows(db, cfg, rows, chat.now) == 2
        assert import_rows(db, cfg, rows, chat.now) == 0
        summary = report(db, cfg, "day", chat.now)
        assert summary["totals"]["published"] == 1 and summary["totals"]["leads"] is None
        assert summary["topics"][0]["edition"]["version"] == 2
        assert summary["topics"][0]["edition"]["reviewer"] == "gemini"
        assert summary["topics"][0]["edition"]["model"] == "example/writer:free"
        await chat.click("stats")
        assert "визиты 5" in chat.panel.text
        assert "Подтверждено в Дзене 1" in chat.panel.text
        for group, term in (
            ("groups", "CRM"),
            ("topics", "20,0%"),
            ("quality", "Версии автора"),
            ("models", "429"),
        ):
            await chat.click(f"detail:day:0:{group}:0")
            assert term in chat.panel.text
            assert chat.panel.reply_markup.inline_keyboard[-1][0].callback_data == "stats:day:0"
        await chat.click("stats:month:1")
        assert "01.03.2030" in chat.panel.text and "Подтверждено в Дзене 0" in chat.panel.text
        assert len(chat.transport.methods("sendMessage")) == 1
        assert not db.execute("SELECT * FROM control_errors").fetchone()
        assert calls == [
            "notes",
            "outline",
            "write",
            "review",
            "cover",
            "detail",
            "revise",
            "review",
            "review",
        ]

    asyncio.run(exercise())


def test_telegram_pause_survives_new_events_and_stop(db: Connection, tmp_path: Path) -> None:
    from contextlib import closing

    from dzen.db import connect

    cfg = Settings(tmp_path)
    chat = Chat(db, cfg)

    async def exercise() -> None:
        await chat.send("/start")
        chat.transport.fail["answerCallbackQuery"] = "429"
        await chat.send("mode:1:running", click=True)
        assert control(db)["mode"] == "running"
        assert control(db)["telegram_after"] == NOW + 63
        calls = len(chat.transport.calls)
        await chat.send("/stop")
        assert control(db)["mode"] == "emergency"
        assert len(chat.transport.calls) == calls
        notify(db, "extra", "Новое сообщение", NOW + 1)
        with closing(connect(tmp_path)) as reopened:
            assert not await deliver(reopened, chat.bot, OWNER, NOW + 62)
            assert len(chat.transport.calls) == calls
            assert await deliver(reopened, chat.bot, OWNER, NOW + 63)
            assert await deliver(reopened, chat.bot, OWNER, NOW + 64)
            assert not await deliver(reopened, chat.bot, OWNER, NOW + 65)
        assert len([r for r in chat.transport.methods("sendMessage") if "/menu" in r.text]) == 1

    asyncio.run(exercise())


def test_no_stale_alert_after_author_decision(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    ed.prepare(db, cfg, 1, at=NOW)
    enqueue(db, "check", "retry", {})
    with db:
        db.execute("UPDATE jobs SET state='failed',error='QueueError'")
    collect(db, cfg, NOW)
    assert db.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == 5
    with db:
        db.execute("UPDATE jobs SET state='done',error=NULL")
    ed.decide(db, cfg, 1, 1, False, "Вернуть на редактуру", at=NOW + 1)
    setting(db, cfg, 1, "reports", "0")
    chat = Chat(db, cfg)
    assert not asyncio.run(deliver(db, chat.bot, OWNER, NOW + 2))
    assert (
        db.execute("SELECT COUNT(*) FROM notifications WHERE retired IS NOT NULL").fetchone()[0]
        == 5
    )
    assert not chat.transport.calls


def test_backlog_keeps_older_alerts_reachable(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path)
    for i in range(13):
        enqueue(db, "check", f"failed-{i}", {})
    with db:
        db.execute("UPDATE jobs SET state='failed',error='Unavailable'")
    for expected in [10, 13, 13]:
        collect(db, cfg, NOW)
        assert (
            db.execute("SELECT COUNT(*) FROM notifications WHERE event LIKE 'job:%'").fetchone()[0]
            == expected
        )


def test_owner_edits_two_independent_calendars(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path)
    chat = Chat(db, cfg)

    async def exercise() -> None:
        await chat.send("/start")
        await chat.click("settings")
        await chat.click("daily:1:3")
        await chat.click("publication_daily:2:1")
        await chat.click("ask:interval:3:publication")
        await chat.send("0")
        assert "1440" in chat.panel.text and control(db)["revision"] == 3
        await chat.click("ask:interval:3:publication")
        await chat.send("240")
        await chat.click("ask:interval:4:preparation")
        await chat.send("45")
        await chat.click("publication_daily:2:3")
        assert control(db)["revision"] == 5
        now = effective(db, cfg)
        assert (now.daily, now.interval) == (3, 2700)
        assert (now.publication_daily, now.publication_interval) == (1, 14400)
        await chat.click("settings")
        assert "Выпуск до 1" in chat.panel.text and "Подготовка до 3" in chat.panel.text
        assert not db.execute("SELECT * FROM control_errors").fetchone()

    asyncio.run(exercise())
