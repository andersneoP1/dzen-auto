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


def test_review_format_does_not_change_experiment_or_price(db: Connection, tmp_path: Path) -> None:
    seen = []

    def mock(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    router = Router(db, configured(tmp_path), httpx.MockTransport(mock), order=("openrouter",))
    router.ask("review", "Контрольные фрагменты")
    router.ask("review", "Статья", exclude="groq")
    assert "response_format" not in seen[0]
    assert "reasoning" not in seen[0] and seen[1]["reasoning"] == {"effort": "low"}
    assert seen[0]["max_tokens"] == 4096 and seen[1]["max_tokens"] == 8192
    with pytest.raises(Blocked):
        router.guard.post(
            "openrouter", "write", CATALOG["openrouter"].url, {}, seen[0] | {"max_tokens": 8192}
        )
    assert seen[0]["provider"] == seen[1]["provider"]
    assert not seen[1]["provider"]["allow_fallbacks"]
    schema = seen[1]["response_format"]["json_schema"]
    assert schema["strict"] and schema["schema"]["required"] == [
        "unsupported",
        "issues",
        "judgments",
        "owner",
        "approved",
    ]
    schema["schema"]["required"].remove("issues")
    with pytest.raises(Blocked):
        router.guard.post("openrouter", "review", CATALOG["openrouter"].url, {}, seen[1])


def test_incomplete_answer_still_consumes_reported_tokens(db: Connection, tmp_path: Path) -> None:
    from dzen.providers import InvalidReply

    def mock(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": None}}], "usage": {"total_tokens": 123}}
        )

    router = Router(db, configured(tmp_path), httpx.MockTransport(mock), order=("openrouter",))
    with pytest.raises(InvalidReply):
        router.ask("review", "Текст", exclude="groq")
    assert tuple(db.execute("SELECT outcome,tokens FROM usage").fetchone()) == (
        "invalid_schema",
        123,
    )


def test_only_local_notes(db: Connection, tmp_path: Path) -> None:
    def mock(req: httpx.Request) -> httpx.Response:
        assert req.url.host == "127.0.0.1"
        return httpx.Response(200, json={"message": {"content": "тезисы"}})

    assert (
        Router(db, Settings(tmp_path), httpx.MockTransport(mock)).ask("notes", "тема").text
        == "тезисы"
    )


def test_groq_json_only_for_structured_prompts(db: Connection, tmp_path: Path) -> None:
    seen = []

    def mock(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    router = Router(db, configured(tmp_path), httpx.MockTransport(mock), order=("groq",))
    router.ask("write", "Только JSON")
    router.ask("probe", "Проверка JSON")
    assert seen[0]["reasoning_effort"] == "low"
    assert seen[0]["response_format"] == {"type": "json_object"}
    assert "response_format" not in seen[1]
    with pytest.raises(Blocked):
        router.guard.post(
            "groq", "write", CATALOG["groq"].url, {}, seen[0] | {"reasoning_effort": "high"}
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


def test_quota_time_and_recovery(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dzen.queue import enqueue, work

    clock = [100000]
    monkeypatch.setattr("dzen.providers.time.time", lambda: clock[0])
    cfg = Settings(tmp_path, keys={"groq": "test"}, confirmed=frozenset({"groq"}))
    calls = []

    def mock(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.host)
        if len(calls) == 1:
            return httpx.Response(503, headers={"retry-after": "7200"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "готово"}}]})

    router = Router(db, cfg, httpx.MockTransport(mock))
    enqueue(db, "service", "once", {})

    def handle(*args: object) -> None:
        router.ask("write", "запрос")

    assert work(db, handle) == "waiting"
    assert tuple(db.execute("SELECT due,attempts FROM jobs").fetchone()) == (107200, 0)
    clock[0] += 7199
    assert work(db, handle) is None
    with pytest.raises(Unavailable) as error:
        router.ask("write", "запрос")
    assert error.value.until == 107200
    clock[0] += 1
    assert work(db, handle) == "done" and len(calls) == 2


def test_daily_reset_is_not_a_minute(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 200000
    monkeypatch.setattr("dzen.providers.time.time", lambda: now)
    with db:
        db.executemany(
            "INSERT INTO usage(provider,model,task,started) VALUES('groq','x','write',?)",
            [(now - 3600 + i,) for i in range(CATALOG["groq"].daily)],
        )
    with pytest.raises(Unavailable) as error:
        BudgetGuard(db, configured(tmp_path)).reserve("groq", "write")
    assert error.value.until == now - 3600 + 86400


def test_bad_routing_and_nonzero_cost_stop(db: Connection, tmp_path: Path) -> None:
    from dzen.providers import free_route

    cfg = configured(tmp_path)
    guard = BudgetGuard(db, cfg)
    body = {
        "model": "openrouter/free",
        "max_tokens": 4096,
        "messages": [],
        "provider": free_route(),
    }
    for override in (
        {"models": ["paid"]},
        {"plugins": [{"id": "web"}]},
        {"provider": free_route() | {"allow_fallbacks": True}},
    ):
        with pytest.raises(Blocked):
            guard.post("openrouter", "write", CATALOG["openrouter"].url, {}, body | override)
    with pytest.raises(Blocked):
        guard.post("openrouter", "write", "https://example.org", {}, body)

    def mock(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"usage": {"cost": 0.001}})

    with pytest.raises(Blocked):
        Router(db, cfg, httpx.MockTransport(mock)).ask("write", "текст")
    with pytest.raises(Blocked):
        BudgetGuard(db, cfg).reserve("groq", "write")
    assert db.execute("SELECT count(*) FROM usage").fetchone()[0] == 1


def test_workers_series_uses_one_rolling_window(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from dzen.providers import SERIES_CF_ATTEMPTS

    now = [100000]
    monkeypatch.setattr("dzen.providers.time.time", lambda: now[0])
    cfg = Settings(
        tmp_path,
        keys={"cloudflare": "test", "account": "a" * 32},
        confirmed=frozenset({"cloudflare"}),
        cf_rights=True,
    )
    normal = BudgetGuard(db, cfg)
    batch = BudgetGuard(db, replace(cfg, scope="007.2"))
    assert not BudgetGuard(db, replace(cfg, scope="007.2", cf_rights=False)).enabled("cloudflare")
    for i in range(SERIES_CF_ATTEMPTS):
        if i == CATALOG["cloudflare"].daily:
            with pytest.raises(Unavailable):
                normal.reserve("cloudflare", "cover")
        (normal if i < 2 else batch).reserve("cloudflare", "discover" if i == 0 else "cover")
        if i == 3:
            with pytest.raises(Unavailable):
                batch.reserve("cloudflare", "detail")
        if (i + 1) % 4 == 0:
            now[0] += 61
    with pytest.raises(Unavailable) as err:
        batch.reserve("cloudflare", "detail")
    assert err.value.until == 100000 + 86400
    assert SERIES_CF_ATTEMPTS * (4 * 4.8 + 4 * 9.6) < 1000
