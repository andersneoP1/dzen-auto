"""30 дней в одной SQLite. Запрещены DNS, соединения и реальные подтверждения."""

import asyncio
import json
import socket
from collections import Counter
from contextlib import closing
from pathlib import Path
from sqlite3 import Connection
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from dzen.analytics.reporting import report
from dzen.analytics.traffic import import_rows
from dzen.automation.editions import get
from dzen.automation.releases import dispatch, local
from dzen.automation.worker import step
from dzen.config import Settings
from dzen.control.notifications import collect, deliver
from dzen.db import connect
from dzen.demo import SAMPLE_REVIEW
from dzen.editorial import article, encode
from dzen.providers import BudgetGuard
from dzen.quality import verified
from dzen.runtime.snapshots import check
from tests.month_data import copy_fixture, feed, tile
from tests.test_control import NOW, OWNER, Chat

FEED = "https://example.org/feed"


class Month:
    db: Connection
    chat: Chat
    now = NOW
    aid = 0

    def __init__(self, path: Path) -> None:
        providers = ("gemini", "openrouter", "groq", "cloudflare")
        self.cfg = Settings(
            path,
            contact_url="https://example.org/training",
            feeds=(FEED,),
            cf_rights=True,
            inspect_visuals=True,
            keys={name: "test" for name in providers} | {"account": "a" * 32},
            confirmed=frozenset(providers),
        )
        self.calls: Counter[tuple[int, str, str]] = Counter()
        self.reads: Counter[int] = Counter()

    def rss(self, url: str, client: httpx.Client) -> bytes:
        assert url == FEED and not self.db.in_transaction
        self.reads[self.aid] += 1
        return feed(copy_fixture(self.aid))

    def http(self, req: httpx.Request) -> httpx.Response:
        assert not self.db.in_transaction
        (pending,) = self.db.execute(
            "SELECT provider,task,mock FROM usage WHERE outcome='reserved'"
        ).fetchall()
        name, task, mock = pending
        assert mock == 1
        self.calls[self.aid, name, task] += 1
        if self.aid in (3, 23, 43) and name == "gemini" and task == "write":
            raise httpx.ReadTimeout("fixture")
        if self.aid in (5, 25, 45) and name == "openrouter":
            return httpx.Response(429, headers={"Retry-After": "180"})
        if self.aid in (7, 27, 47) and task == "detail" and self.calls[self.aid, name, task] == 1:
            return httpx.Response(429, headers={"Retry-After": "90"})
        if name == "cloudflare":
            code = tile(2 * self.aid + int(task == "detail"))
            return httpx.Response(200, json={"success": True, "result": {"image": code}})
        if name == "ollama":
            assert task in ("notes", "inspect")
            text = (
                "Что сверить?" if task == "notes" else encode(dict(matched=True, artifacts=False))
            )
            return httpx.Response(200, json={"message": {"content": text}})
        body = json.loads(req.content)
        draft = copy_fixture(self.aid)
        question = (
            body["contents"][0]["parts"][0]["text"]
            if name == "gemini"
            else body["messages"][0]["content"]
        )
        data = json.loads(question.split("\nДАННЫЕ\n")[1])
        assert data["topic"] == draft["title"]
        if task == "review":
            assert name in ("openrouter", "groq")
            if self.aid in (9, 29, 49) and name == "openrouter":
                text = encode({"approved": True})  # Нет обязательных полей рецензии.
            else:
                text = encode(SAMPLE_REVIEW)
        elif task == "outline":
            text = encode({"plan": [part["heading"] for part in draft["sections"]]})
        else:
            assert task == "write" and name in ("gemini", "groq")
            text = encode(draft)
        if name == "gemini":
            obj = {
                "candidates": [{"content": {"parts": [{"text": text}]}}],
                "modelVersion": "fixture-writer",
            }
        else:
            obj = {
                "choices": [{"message": {"content": text}}],
                "model": f"test/{name}-fixture:free",
            }
        return httpx.Response(200, json=obj)

    def tick(self, at: int) -> str:
        self.chat.now = self.now = at
        return step(self.db, self.cfg, at=at)

    async def slot(self, at: int) -> None:
        self.aid += 1
        db, cfg, chat, aid = self.db, self.cfg, self.chat, self.aid
        status = self.tick(at)
        if aid in (7, 27, 47):
            assert status == "waiting"
            original = verified(db, aid)["approved_hash"]
            assert not db.execute(
                "SELECT 1 FROM publications WHERE article_id=?", (aid,)
            ).fetchone()
            assert self.tick(at + 89) == "idle"
            status = self.tick(at + 90)
            assert verified(db, aid)["approved_hash"] == original
        assert status == "done", (
            aid,
            status,
            [tuple(r) for r in db.execute("SELECT id,state,error FROM jobs WHERE state!='done'")],
            [
                tuple(r)
                for r in db.execute("SELECT state,quality FROM articles ORDER BY id DESC LIMIT 1")
            ],
        )
        assert self.tick(self.now) == "idle"
        row = verified(db, aid)
        assert row["author"] == ("groq" if aid in (3, 23, 43) else "gemini")
        assert row["reviewer"] == ("groq" if aid in (5, 9, 25, 29, 45, 49) else "openrouter")
        assert get(db, aid)["state"] == "reviewed"
        collect(db, cfg, self.now)
        collect(db, cfg, self.now)
        while await deliver(db, chat.bot, OWNER, self.now):
            pass
        await chat.click(f"card:{aid}")
        await chat.click(f"ask:approve:{aid}:1")
        await chat.send("Учебное подтверждение примера, иллюстраций, источника и ссылки.")
        assert get(db, aid)["state"] == "approved", chat.panel.text
        await chat.click(f"ask:queue:{aid}:2")
        date = local(at + 3600).strftime("%Y-%m-%d %H:%M")
        await chat.send(date)
        assert get(db, aid)["state"] == "queued", chat.panel.text
        assert self.tick(at + 3599) == "idle"
        assert self.tick(at + 3600) == "handoff"
        assert self.tick(self.now) == "idle"
        handed = dispatch(db, cfg, aid, 3, at=self.now)
        assert handed["state"] == "handoff" and handed["published"] is None
        await chat.click(f"ask:published:{aid}:5")
        value = f"{date} https://dzen.ru/a/MockOnly{aid:04d}"
        await chat.send(value)
        await chat.send(value, uid=chat.uid)
        pub = get(db, aid)
        assert pub["state"] == "published" and pub["revision"] == 6, chat.panel.text
        assert article(db, aid) == row
        utm = dict(parse_qsl(urlsplit(pub["target"]).query))
        rows = [utm | {"date": date[:10], "visits": 5, "conversions": 1}]
        assert import_rows(db, cfg, rows, self.now) == 2
        assert import_rows(db, cfg, rows, self.now) == 0

    def verify_month(self) -> None:
        db = self.db
        check(db)
        assert self.reads == Counter(range(1, 61))
        for table, field, count in (
            ("jobs", "unique_key", 60),
            ("articles", "approved_hash", 60),
            ("assets", "digest", 120),
            ("visual_checks", "digest", 120),
            ("publications", "pub_key", 60),
            ("publications", "url", 60),
        ):
            assert tuple(
                db.execute(f"SELECT count(*),count(DISTINCT {field}) FROM {table}").fetchone()
            ) == (count, count)
        assert not db.execute("SELECT 1 FROM jobs WHERE state!='done'").fetchone()
        assert not db.execute("SELECT 1 FROM control_errors").fetchone()
        assert not db.execute("SELECT 1 FROM usage WHERE mock!=1").fetchone()
        outcomes = dict(db.execute("SELECT outcome,count(*) FROM usage GROUP BY outcome"))
        assert outcomes == {"429": 6, "ok": 480, "invalid_schema": 3, "invalid_response": 3}
        for state in ("sending", "handoff", "published"):
            assert (
                db.execute(
                    "SELECT count(*) FROM publication_events WHERE state=?", (state,)
                ).fetchone()[0]
                == 60
            )
        assert (
            db.execute(
                "SELECT count(*) FROM notifications WHERE event LIKE 'release:%' AND state='sent'"
            ).fetchone()[0]
            == 60
        )
        data = report(db, self.cfg, "month", self.now)
        assert data["quality"]["checks"]["approved"] == 60
        total = data["totals"]
        assert total["accepted"] == total["published"] == total["created"] == 60
        assert total["visits"] == 300 and total["conversions"] == 60
        assert total["leads"] is None and total["simulated"] == 0
        print("30 дней · 1 БД · 3 перезапуска · 60 тестовых сверок автора · HTTP mock", outcomes)

    async def run(self, patch: pytest.MonkeyPatch) -> None:
        def offline(*args: object, **kwargs: object) -> None:
            pytest.fail("Запрещена сеть в месячной проверке")

        # asyncio в Windows создаёт локальную пару сокетов до входа в сценарий.
        patch.setattr(socket, "getaddrinfo", offline)
        patch.setattr(socket.socket, "connect", offline)
        patch.setattr("dzen.providers.time.time", lambda: self.now)
        patch.setattr("dzen.research.fetch", self.rss)
        original = BudgetGuard._send
        transport = httpx.MockTransport(self.http)

        def send(
            guard: BudgetGuard,
            provider: str,
            task: str,
            url: str,
            headers: dict,
            body: dict,
            previous: object,
        ) -> tuple[int, dict]:
            assert previous is None
            return original(guard, provider, task, url, headers, body, transport)

        patch.setattr(BudgetGuard, "_send", send)
        uid = 0
        for start, end in ((0, 7), (7, 15), (15, 23), (23, 30)):
            with closing(connect(self.cfg.home)) as db:
                self.db = db
                db.create_function("unixepoch", 0, lambda: self.now)
                self.chat = Chat(db, self.cfg)
                self.chat.uid, self.chat.now = uid, self.now
                await self.chat.send("/start")
                if not start:
                    await self.chat.click("mode:1:running")
                for day in range(start, end):
                    await self.slot(NOW + day * 86400)
                    await self.slot(NOW + day * 86400 + 5 * 3600)
                uid = self.chat.uid
                if end == 30:
                    self.verify_month()
                await self.chat.bot.session.close()


def test_integrated_month(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asyncio.run(Month(tmp_path).run(monkeypatch))
