"""Проверки на транспортной границе. Каждая попытка остаётся в тестовой SQLite."""

import json
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from sqlite3 import Connection

import httpx
import pytest

from dzen.automation.settings import effective, setting
from dzen.config import Settings, load
from dzen.db import connect
from dzen.editorial import ask_json, encode
from dzen.providers import (
    CATALOG,
    INSPECTION_SCHEMA,
    BudgetGuard,
    InvalidReply,
    Router,
    Unavailable,
)
from dzen.queue import Blocked

AUTH = "generativelanguage.googleapis.com"
EDITOR = "openrouter.ai"
SPARE = "api.groq.com"


@pytest.fixture
def cfg(tmp_path: Path) -> Settings:
    cloud = frozenset({"openrouter", "groq", "gemini"})
    return Settings(tmp_path, keys=dict.fromkeys(cloud, "fixture-000"), confirmed=cloud)


def answer(host: str, data: str, model: str = "example/model") -> httpx.Response:
    if host == AUTH:
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": data}]}}]})
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": data}}],
            "model": model,
            "usage": {"cost": 0, "total_tokens": 23},
        },
    )


def test_role_order_is_configured_locally(
    db: Connection, cfg: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []

    def mock(req: httpx.Request) -> httpx.Response:
        assert not db.in_transaction
        seen.append(req.url.host)
        if req.url.host == EDITOR:
            assert json.loads(req.content)["response_format"]["type"] == "json_schema"
        return answer(req.url.host, "Ответ")

    router = Router(db, cfg, httpx.MockTransport(mock))
    assert router.can_pair()
    for task in ("outline", "write", "revise"):
        assert router.ask(task, "запрос").provider == "gemini"
    assert router.ask("review", "статья", exclude="gemini").provider == "openrouter"
    assert seen == [AUTH, AUTH, AUTH, EDITOR]
    assert tuple(
        db.execute(
            "SELECT model,reported_model,purpose,mock FROM usage WHERE provider='openrouter'"
        ).fetchone()
    ) == ("openrouter/free", "example/model", "editorial", 1)
    monkeypatch.setattr("dzen.config.ROOT", cfg.home)
    monkeypatch.setenv("DA_AUTHOR_ROUTES", "groq,gemini")
    monkeypatch.setenv("DA_REVIEW_ROUTES", "openrouter")
    monkeypatch.setenv("DA_OLLAMA", "0")
    prefs = load()
    assert prefs.authors == ("groq", "gemini") and prefs.reviewers == ("openrouter",)
    configured = replace(prefs, keys=cfg.keys, confirmed=cfg.confirmed, scope="007.2")
    client = Router(db, effective(db, configured), httpx.MockTransport(mock))
    assert client.guard.cfg.scope == "007.2"
    assert client.ask("write", "запрос").provider == "groq"
    with pytest.raises(Blocked):
        client.ask("notes", "тема")
    setting(db, cfg, 1, "provider", "openrouter")
    assert not client.can_pair()
    with pytest.raises(Blocked):
        client.ask("review", "статья", exclude="groq")
    assert seen[-1] == SPARE
    for invalid in ("", "groq,groq", "ollama", "cloudflare", "paid"):
        monkeypatch.setenv("DA_AUTHOR_ROUTES", invalid)
        with pytest.raises(ValueError):
            load()
        assert load(demo=True).demo


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("schema", "contract"),
        ("unknown", "contract"),
        ("same", "contract"),
        ("truncated", "truncated"),
        ("empty", "empty_content"),
        ("tokens", "tokens"),
        ("envelope", "envelope"),
        ("json", "invalid_json"),
        ("missing", "missing_model"),
        ("access", "access"),
        ("embedded", "rate_limit"),
        ("timeout", "timeout"),
    ],
)
def test_review_falls_back_without_accepting_invalid_response(
    db: Connection, cfg: Settings, fault: str, reason: str
) -> None:
    calls = []
    verdict = encode({"issues": [], "unsupported": [], "approved": True})

    def mock(req: httpx.Request) -> httpx.Response:
        assert not db.in_transaction
        calls.append(req.url.host)
        if req.url.host == SPARE:
            return answer(SPARE, verdict, "independent")
        assert req.url.host == EDITOR
        if fault == "timeout":
            raise httpx.ReadTimeout("fake")
        if fault == "json":
            return httpx.Response(200, content=b"not json")
        if fault == "missing":
            return httpx.Response(404)
        if fault == "access":
            return httpx.Response(403)
        if fault == "embedded":
            return httpx.Response(
                200, json={"error": {"code": 429}}, headers={"Retry-After": "240"}
            )
        if fault == "envelope":
            return httpx.Response(200, json={"choices": []})
        data = answer(EDITOR, verdict).json()
        if fault == "same":
            data["model"] = "vendor/Writer:free"
        if fault == "unknown":
            del data["model"]
        if fault == "schema":
            data["choices"][0]["message"]["content"] = '{"approved":true}'
        if fault == "truncated":
            data["choices"][0]["finish_reason"] = "length"
        if fault == "empty":
            data["choices"][0]["message"]["content"] = None
        if fault == "tokens":
            data["usage"]["total_tokens"] = True
        return httpx.Response(200, json=data)

    client = Router(db, cfg, httpx.MockTransport(mock))
    reply, result = ask_json(client, "review", {}, author="gemini", model="writer")
    assert result["approved"] and reply.provider == "groq"
    assert calls == [EDITOR, SPARE]
    original, reserve = db.execute("SELECT * FROM usage ORDER BY id").fetchall()
    assert original["reason"] == reason and original["outcome"] != "ok"
    assert reserve["outcome"] == "ok" and reserve["reported_model"] == "independent"
    if fault == "truncated":
        assert original["tokens"] == 23
    if fault == "embedded":
        assert original["cooldown"] >= original["started"] + 240


def test_rejection_does_not_trigger_search_for_approval(db: Connection, cfg: Settings) -> None:
    def mock(req: httpx.Request) -> httpx.Response:
        assert req.url.host == EDITOR
        return answer(
            EDITOR, encode({"issues": ["Проверить"], "approved": False, "unsupported": []})
        )

    client = Router(db, cfg, httpx.MockTransport(mock))
    _, result = ask_json(client, "review", {}, author="gemini", model="writer")
    assert not result["approved"] and db.execute("SELECT count(*) FROM usage").fetchone()[0] == 1


@pytest.mark.parametrize("payment", [402, 429, 500, 200])
def test_price_signal_preempts_fallback(db: Connection, cfg: Settings, payment: int) -> None:
    def mock(req: httpx.Request) -> httpx.Response:
        assert req.url.host == AUTH
        return httpx.Response(payment, json={} if payment == 402 else {"usage": {"cost": "0.001"}})

    with pytest.raises(Blocked):
        Router(db, cfg, httpx.MockTransport(mock)).ask("write", "текст")
    assert tuple(db.execute("SELECT outcome,count(*) FROM usage").fetchone()) == (
        "budget_violation",
        1,
    )
    assert db.execute("SELECT mode FROM control").fetchone()[0] == "emergency"


def test_recovery_after_restart_uses_earliest_route_and_shared_history(
    db: Connection, cfg: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [100000]
    monkeypatch.setattr("dzen.providers.time.time", lambda: clock[0])
    calls = []

    def mock(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.host)
        if len(calls) <= 2:
            return httpx.Response(
                429, headers={"Retry-After": "600" if req.url.host == AUTH else "120"}
            )
        return answer(req.url.host, "текст")

    transport = httpx.MockTransport(mock)
    with pytest.raises(Unavailable) as first:
        Router(db, cfg, transport).ask("write", "запрос")
    assert first.value.until == 100120
    clock[0] += 119
    with closing(connect(cfg.home)) as reopened:
        router = Router(reopened, cfg, transport)
        with pytest.raises(Unavailable):
            router.ask("write", "запрос")
        clock[0] += 1
        assert router.ask("write", "запрос").provider == "groq"
        clock[0] += 480
        assert router.ask("write", "запрос").provider == "gemini"
    assert calls == [AUTH, SPARE, SPARE, AUTH]


def test_catalogue_and_local_inspection_reject_overrides(db: Connection, cfg: Settings) -> None:
    guard = BudgetGuard(db, cfg)

    def denied(req: httpx.Request) -> httpx.Response:
        raise AssertionError

    transport = httpx.MockTransport(denied)
    for url, headers in (
        ("http://127.0.0.1:11434/api/tags", {"Authorization": "Bearer fake"}),
        ("https://example.org", {}),
    ):
        with pytest.raises(Blocked):
            guard._send("ollama", "discover", url, headers, None, transport)
    for images in ([], ["%%%"], [""], ["eA==", "eA=="], [{}], "test"):
        body = {
            "model": CATALOG["ollama"].model,
            "stream": False,
            "think": False,
            "messages": [{"role": "user", "content": "тема", "images": images}],
            "format": INSPECTION_SCHEMA,
            "options": {"num_ctx": 4096, "num_predict": 350},
        }
        with pytest.raises(Blocked):
            guard.post("ollama", "inspect", CATALOG["ollama"].url, {}, body, transport)
    assert not db.execute("SELECT * FROM usage").fetchone()


def test_experiment_order_does_not_leak_into_work(db: Connection, cfg: Settings) -> None:
    def mock(req: httpx.Request) -> httpx.Response:
        return answer(req.url.host, "пример")

    transport = httpx.MockTransport(mock)
    study = Router(db, cfg, transport, order=("openrouter",), benchmark=True)
    assert study.ask("write", "проверка").provider == "openrouter"
    assert Router(db, cfg, transport).ask("write", "текст").provider == "gemini"
    assert [tuple(r) for r in db.execute("SELECT scope,purpose FROM usage ORDER BY id")] == [
        ("", "benchmark"),
        ("", "editorial"),
    ]
    with pytest.raises(InvalidReply):
        ask_json(Router(db, cfg, transport), "outline", {})


def test_sample_writer_cannot_grant_a_working_approval(db: Connection) -> None:
    from dzen.demo import SampleWriter, seed
    from dzen.quality import process

    seed(db)
    with pytest.raises(Blocked):
        process(db, SampleWriter(), "work")
    assert not db.execute("SELECT id FROM articles WHERE state='accepted'").fetchone()
