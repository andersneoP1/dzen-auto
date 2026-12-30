"""30 виртуальных московских дней. Сеть и биллинг заменены только в тестовом контуре.

Узкий набор примеров воспроизводится в отдельной редакционной базе на день.
Единая SQLite хранит весь календарь, закрепление слотов, резервы и паузы.
"""

import base64
import json
import socket
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection

import httpx
import pytest

from dzen.analytics.reporting import report
from dzen.automation import editions as ed
from dzen.automation import releases as rel
from dzen.automation.adapters import TestPublisher
from dzen.config import Settings
from dzen.db import connect
from dzen.demo import SampleWriter, seed
from dzen.providers import CATALOG, Router
from dzen.publishing import Receipt, export
from dzen.quality import process, verified
from dzen.queue import MOSCOW, AwaitingImages, schedule, work
from dzen.research import take
from dzen.visuals import OBJECTS, SAMPLE_DIR, attach, cloud, concepts, files

START = int(datetime(2030, 4, 1, tzinfo=MOSCOW).timestamp())
END = START + 30 * 86400


class PowerLoss(BaseException):
    """Имитируем обрыв между сохранением текста и первой иллюстрацией."""


class Month:
    def __init__(self, root: Path):
        self.root = root
        self.now = START
        self.events: Counter[str] = Counter()
        self.fired: set[tuple[int, str]] = set()
        self.day = 0
        self.daily = 2
        self.slot = 0
        self.sample = ""
        self.role = ""
        self.transport = httpx.MockTransport(self.answer)
        self.cfg = Settings(
            root / "operations",
            keys={
                "gemini": "fixture",
                "openrouter": "fixture",
                "cloudflare": "fixture",
                "account": "0" * 32,
            },
            confirmed=frozenset({"openrouter", "gemini", "cloudflare"}),
            # Порядок ветки 010.1 задан явно для сопоставимости прежней нагрузки.
            authors=("openrouter", "gemini"),
            reviewers=("openrouter", "gemini"),
            cf_rights=True,
        )
        self.db = self.open(self.cfg.home)
        self.confirmed: dict[str, int] = {}

    def open(self, home: Path) -> Connection:
        db = connect(home)
        db.create_function("unixepoch", 0, lambda: self.now)
        return db

    def once(self, kind: str) -> bool:
        key = self.day, kind
        if key in self.fired:
            return False
        self.fired.add(key)
        self.events[kind] += 1
        return True

    def answer(self, req: httpx.Request) -> httpx.Response:
        assert not self.db.in_transaction
        assert (
            self.db.execute("SELECT outcome FROM usage ORDER BY id DESC LIMIT 1").fetchone()[0]
            == "reserved"
        )
        self.events["http_mock"] += 1
        obj = json.loads(req.content)
        host = req.url.host
        first = self.slot == 1
        if host == "127.0.0.1":
            return httpx.Response(200, json={"message": {"content": "Проверить условия."}})
        if host == "generativelanguage.googleapis.com":
            if first and self.day % 10 == 6 and self.once("alt_unavailable"):
                return httpx.Response(503, headers={"retry-after": "600"})
            if first and self.day % 10 == 2 and self.once("timeout"):
                raise httpx.ReadTimeout("учебный тайм-аут")
            value = json.dumps({"approved": True, "issues": [], "unsupported": []})
            return httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": value}]}}],
                    "modelVersion": "fixture-review",
                },
            )
        if host == "openrouter.ai":
            assert obj["provider"]["allow_fallbacks"] is False
            assert set(obj["provider"]["max_price"].values()) == {0}
            if first and self.day % 10 == 6 and self.once("unavailable"):
                return httpx.Response(503, headers={"retry-after": "600"})
            text = obj["messages"][0]["content"]
            ctx = json.loads(text.split("\nДАННЫЕ\n", 1)[1])
            task = "write" if "outline" in ctx else "outline"
            reply = SampleWriter().ask(task, text)
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": reply.text}}],
                    "model": "fixture-write",
                    "usage": {"cost": 0},
                },
            )
        assert host == "api.cloudflare.com"
        if self.role == "detail":
            if first and self.day % 10 == 3 and self.once("detail_429"):
                return httpx.Response(429, headers={"retry-after": "3600"})
            if self.slot == 2 and self.day in (9, 19) and self.once("carry_429"):
                return httpx.Response(429, headers={"retry-after": str(15 * 3600)})
        raw = (SAMPLE_DIR / f"{self.sample}-{self.role}.webp").read_bytes()
        return httpx.Response(
            200, json={"success": True, "result": {"image": base64.b64encode(raw).decode()}}
        )

    def handle(self, kind: str, payload: dict) -> None:
        assert kind == "produce"
        key = payload["slot"]
        self.day, self.slot = map(int, key.rsplit("-", 2)[1:])
        assert key not in self.confirmed
        cfg = Settings(
            self.root / f"examples-{self.day:02}",
            daily=self.daily,
            publication_daily=self.daily,
            demo=True,
        )
        router = Router(self.db, self.cfg, self.transport)
        with closing(self.open(cfg.home)) as db:
            seed(db)
            topic = take(db, key)
            # У очереди в общей БД должно остаться закрепление уже начатой темы.
            with self.db:
                self.db.execute(
                    """INSERT OR IGNORE INTO topics(title,signature,category,score,state,slot)
                    VALUES(?,?,?,1,'assigned',?)""",
                    (topic["title"], key, topic["category"], key),
                )
            if self.slot == 1 and self.day % 10 == 1 and self.once("minute_limit"):
                for _ in range(CATALOG["gemini"].minute):
                    router.ask("review", "Учебная фоновая нагрузка", exclude="openrouter")
                    self.events["probes"] += 1
            aid = process(db, router, key, demo=True)
            if self.slot == 1 and self.day % 10 == 4 and self.once("restart"):
                raise PowerLoss
            row = verified(db, aid)
            self.sample = OBJECTS[row["category"]][0]
            existing = files(db, cfg, aid)
            for brief in concepts(row):
                self.role = brief.role
                if self.role in existing:
                    continue
                if (
                    self.role == "detail"
                    and self.slot == 1
                    and self.day % 10 == 8
                    and self.once("image_wait")
                ):
                    raise AwaitingImages(delay=900)
                raw = cloud(self.db, self.cfg, brief, self.transport)
                attach(db, cfg, aid, brief, raw, "sample", rights=True)
            assert export(db, cfg, aid).is_file()
            item = ed.prepare(db, cfg, aid, at=self.now)
            if self.slot == 1 and self.day % 10 == 7:
                item = ed.decide(
                    db, cfg, aid, item["revision"], False, "Учебный возврат", at=self.now
                )
                change = ed.revised(
                    json.loads(item["draft"]),
                    "comment",
                    "Сравните ответ формы с отметкой в карточке покупателя.",
                )
                item = ed.edit_draft(db, cfg, aid, item["revision"], change, at=self.now)
                item = ed.request_review(db, aid, item["revision"], at=self.now)
                item = ed.review_copy(db, cfg, aid, item["revision"], writer=router, at=self.now)
                self.events["rereview"] += 1
            item = ed.decide(
                db,
                cfg,
                aid,
                item["revision"],
                True,
                "Сверка учебной версии и источников",
                at=self.now,
            )
            queued = rel.schedule_release(db, cfg, aid, item["revision"], self.now, at=self.now)
            try:
                result = rel.dispatch(db, cfg, aid, queued["revision"], test=True, at=self.now)
            except TimeoutError:
                with closing(self.open(cfg.home)) as reopened:
                    state = ed.get(reopened, aid)
                    assert state["state"] == "uncertain"
                    result = rel.reconcile(reopened, cfg, aid, state["revision"], at=self.now)
            assert result["state"] == "simulated" and not result["url"]
            assert result == rel.dispatch(db, cfg, aid, queued["revision"], test=True, at=self.now)
            assert (
                db.execute(
                    "SELECT count(*) FROM test_receipts WHERE pub_key=?", (result["pub_key"],)
                ).fetchone()[0]
                == 1
            )
            self.confirmed[key] = result["published"]
            self.events["repeat"] += 1

    def run(self) -> None:
        for i in range(30):
            self.now = START + i * 86400
            tomorrow = self.now + 86400
            daily = 3 if (i + 1) % 10 == 0 else 2
            self.daily = daily
            assert schedule(self.db, daily, rel.local(self.now)) == daily
            assert schedule(self.db, daily, rel.local(self.now)) == 0
            for _ in range(25):
                when = self.db.execute("""SELECT min(CASE WHEN state='running' THEN lease ELSE due END)
                  FROM jobs WHERE state IN ('ready','waiting','running')""").fetchone()[0]
                if when is None or when >= tomorrow:
                    break
                self.now = max(self.now, when)
                try:
                    state = work(self.db, self.handle, self.now, daily=daily)
                except PowerLoss:
                    self.db.close()
                    self.db = self.open(self.cfg.home)
                    assert (
                        self.db.execute(
                            "SELECT count(*) FROM jobs WHERE state='running'"
                        ).fetchone()[0]
                        == 1
                    )
                    continue
                if state in ("ready", "failed"):
                    raise AssertionError(
                        dict(
                            self.db.execute(
                                "SELECT * FROM jobs WHERE error IS NOT NULL ORDER BY due DESC LIMIT 1"
                            ).fetchone()
                        )
                    )
                if state == "waiting":
                    self.events["waiting"] += 1
            else:
                raise AssertionError("Нет продвижения виртуальных часов")
            self.now = tomorrow - 1
            assert (
                sum(
                    1
                    for t in self.confirmed.values()
                    if rel.local(t).date() == rel.local(self.now).date()
                )
                <= daily
            )
            self.db.close()
            self.db = self.open(self.cfg.home)


def test_virtual_month(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("Внешняя сеть в симуляции")

    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    sim = Month(tmp_path)
    monkeypatch.setattr("dzen.providers.time.time", lambda: sim.now)
    publish = TestPublisher.publish

    def lost(publisher: TestPublisher, *args: object, **kwargs: object) -> Receipt:
        result = publish(publisher, *args, **kwargs)
        if sim.slot == 1 and sim.day % 10 == 5 and sim.once("lost_ack"):
            raise TimeoutError
        return result

    monkeypatch.setattr(TestPublisher, "publish", lost)
    try:
        sim.run()
        stamps = sorted(sim.confirmed.values())
        assert len(stamps) == 61
        assert all(b - a >= sim.cfg.interval for a, b in zip(stamps, stamps[1:], strict=False))
        states = dict(sim.db.execute("SELECT state,count(*) FROM jobs GROUP BY state"))
        assert states == {"done": 61, "skipped": 2}
        missed = [
            row[0]
            for row in sim.db.execute(
                "SELECT unique_key FROM jobs WHERE state='skipped' AND error='MissedSlot' ORDER BY unique_key"
            )
        ]
        assert missed == ["2030-04-10-3", "2030-04-20-3"]
        daily = Counter(rel.local(moment).day for moment in stamps)
        distribution = Counter(daily.values())
        assert distribution == {1: 2, 2: 25, 3: 3}
        assert [d for d, n in daily.items() if n == 1] == [9, 19]
        assert [d for d, n in daily.items() if n == 3] == [10, 20, 30]
        assert not sim.db.execute("PRAGMA foreign_key_check").fetchone()
        assert (
            sum(rel.local(t).date().isoformat() != key[:-2] for key, t in sim.confirmed.items())
            == 2
        )
        outcomes = dict(sim.db.execute("SELECT outcome,count(*) FROM usage GROUP BY outcome"))
        assert outcomes == {"ok": 61 * 6 + 18, "invalid_response": 3, "429": 5, "503": 6}
        assert sum(outcomes.values()) == sim.events["http_mock"]
        assert sim.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert sim.db.execute("SELECT count(*) FROM usage WHERE task='write'").fetchone()[0] == 61
        assert sim.db.execute("SELECT count(*) FROM usage WHERE task='cover'").fetchone()[0] == 61
        assert sim.events["repeat"] == 61 and sim.events["waiting"] == 17
        for key in (
            "minute_limit",
            "restart",
            "timeout",
            "detail_429",
            "lost_ack",
            "unavailable",
            "alt_unavailable",
            "rereview",
            "image_wait",
        ):
            assert sim.events[key] == 3
        total: Counter[str] = Counter()
        receipts = returns = 0
        for day in range(1, 31):
            cfg = Settings(tmp_path / f"examples-{day:02}", demo=True)
            with closing(sim.open(cfg.home)) as db:
                summary = report(db, cfg, "month", END - 1)
                total.update({k: v for k, v in summary["totals"].items() if v is not None})
                assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                assert not db.execute("PRAGMA foreign_key_check").fetchone()
                assert (
                    db.execute("SELECT count(*) FROM assets").fetchone()[0]
                    == 2 * summary["totals"]["created"]
                )
                assert all(
                    summary["totals"][k] is None
                    for k in ("visits", "clicks", "conversions", "leads")
                )
                receipts += db.execute("SELECT COUNT(*) FROM test_receipts").fetchone()[0]
                returns += sum(summary["quality"]["author_rejections"].values())
        assert receipts == 61 and returns == 3
        assert total["created"] == total["accepted"] == total["simulated"] == 61
        assert total["published"] == 0
        print(
            json.dumps(
                {
                    "jobs": states,
                    "days_by_release_count": distribution,
                    "missed": missed,
                    "receipts": receipts,
                    "author_returns": returns,
                    "test_events": sim.events,
                    "mock_transport": outcomes,
                    "totals": total,
                    "minimum_interval_sec": min(
                        b - a for a, b in zip(stamps, stamps[1:], strict=False)
                    ),
                },
                sort_keys=True,
            )
        )
    finally:
        sim.db.close()
