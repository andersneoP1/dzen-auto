import json
from pathlib import Path
from sqlite3 import Connection

import httpx
import pytest

from dzen.config import Settings
from dzen.providers import CATALOG, BudgetGuard, Router, Unavailable
from dzen.queue import Blocked


def configured(home: Path) -> Settings:
    names = {"openrouter", "groq", "gemini"}
    return Settings(home, confirmed=frozenset(names), keys=dict.fromkeys(names, "test-only"))


def test_denied_and_roles(db: Connection, tmp_path: Path) -> None:
    def unexpected(request: httpx.Request) -> httpx.Response:
        raise AssertionError

    for cfg in (Settings(tmp_path, keys={"groq": "test"}), Settings(tmp_path, demo=True)):
        router = Router(db, cfg, httpx.MockTransport(unexpected))
        for task in ("write", "paid", "review"):
            with pytest.raises(Blocked):
                router.ask(task, "test")
    assert not BudgetGuard(db, configured(tmp_path)).enabled("paid")
    assert db.execute("SELECT COUNT(*) FROM usage").fetchone()[0] == 0


def test_fallback(db: Connection, tmp_path: Path) -> None:
    seen = []

    def mock(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.host)
        body = json.loads(req.content)
        if req.url.host == "openrouter.ai":
            assert body["model"] == "openrouter/free"
            assert set(body["provider"]["max_price"].values()) == {0}
            return httpx.Response(429, headers={"retry-after": "120"})
        if req.url.host == "generativelanguage.googleapis.com":
            assert "x-goog-api-key" in req.headers and not req.url.query
            return httpx.Response(
                200, json={"candidates": [{"content": {"parts": [{"text": "текст"}]}}]}
            )
        assert req.url.host == "api.groq.com"
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "правка"}}], "usage": {"total_tokens": 12}},
        )

    router = Router(db, configured(tmp_path), httpx.MockTransport(mock))
    author = router.ask("write", "запрос")
    assert author.provider == "gemini"
    assert router.ask("review", "текст", exclude=author.provider).provider == "groq"
    assert len(seen) == 3
    assert db.execute("SELECT sum(tokens) FROM usage").fetchone()[0] == 12


def test_limits_survive_failed_response(db: Connection, tmp_path: Path) -> None:
    guard = BudgetGuard(db, configured(tmp_path))
    for _ in range(CATALOG["groq"].minute):
        guard.reserve("groq", "write")
    with pytest.raises(Unavailable):
        guard.reserve("groq", "write")


def test_only_local_notes(db: Connection, tmp_path: Path) -> None:
    def mock(req: httpx.Request) -> httpx.Response:
        assert req.url.host == "127.0.0.1"
        return httpx.Response(200, json={"message": {"content": "тезисы"}})

    assert (
        Router(db, Settings(tmp_path), httpx.MockTransport(mock)).ask("notes", "тема").text
        == "тезисы"
    )


def test_budget_blocks_price_overrides(db: Connection, tmp_path: Path) -> None:
    guard = BudgetGuard(db, configured(tmp_path))
    for provider, body in (
        ("openrouter", {"model": "openrouter/free"}),
        ("groq", {"model": "other"}),
    ):
        with pytest.raises(Blocked):
            guard.post(provider, "write", CATALOG[provider].url, {}, body)
    assert db.execute("SELECT COUNT(*) FROM usage").fetchone()[0] == 0
