"""Две БД не дают второй дневной лимит. История владельца остаётся неизменной."""

import json
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from sqlite3 import Connection

import httpx
import pytest

from dzen.config import Settings
from dzen.db import connect
from dzen.providers import CATALOG, DRAFT_FORMAT, BudgetGuard, Router, Unavailable
from dzen.queue import Blocked


def test_read_only_quota_window(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("dzen.providers.time.time", lambda: 100000)
    cfg = Settings(
        tmp_path,
        confirmed=frozenset({"groq"}),
        keys={"groq": "fixture"},
        quota_history=tmp_path / "owner" / "editor.sqlite3",
    )
    guard = BudgetGuard(db, cfg)
    with pytest.raises(Blocked):
        guard.reserve("groq", "write")
    assert not cfg.quota_history.exists()
    with closing(connect(tmp_path / "owner")) as owner:
        with owner:
            owner.executemany(
                "INSERT INTO usage(provider, model, task, started) VALUES('groq','fixture','write',?)",
                [(80000,)] * (CATALOG["groq"].daily - 1),
            )
        changes = owner.total_changes
        guard.reserve("groq", "write")
        with pytest.raises(Unavailable) as exc:
            guard.reserve("groq", "review")
        window = next(q for q in guard.usage_window(100000) if q["provider"] == "groq")
        assert window["current"] == 1 and window["prior"] == window["daily"] - 1
        assert window["remaining"] == 0
        assert exc.value.retry_at(100000) == 80000 + 86400 and owner.total_changes == changes
        assert (
            owner.execute("SELECT COUNT(*) FROM usage").fetchone()[0] == CATALOG["groq"].daily - 1
        )
        with owner:
            owner.execute("UPDATE usage SET started=1, cooldown=101000")
        with pytest.raises(Unavailable):
            guard.reserve("groq", "outline")
        with owner:
            owner.execute("UPDATE usage SET cooldown=0,outcome='budget_violation'")
        with pytest.raises(Blocked, match="бюджета"):
            guard.reserve("groq", "outline")
        assert all(q["remaining"] is None for q in guard.usage_window(100000))
        assert db.execute("SELECT COUNT(*) FROM usage").fetchone()[0] == 1


def test_production_draft_schema_is_not_sent_to_benchmark(db: Connection, tmp_path: Path) -> None:
    seen = []

    def mock(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        assert not db.in_transaction
        return httpx.Response(
            200, json={"model": "vendor/mock:free", "choices": [{"message": {"content": "{}"}}]}
        )

    cfg = Settings(
        tmp_path,
        confirmed=frozenset({"groq", "openrouter"}),
        keys={"groq": "fixture", "openrouter": "fixture"},
        authors=("openrouter",),
    )
    for benchmark in (False, True):
        Router(db, cfg, httpx.MockTransport(mock), benchmark=benchmark).ask(
            "write", "JSON", validate=lambda reply: None
        )
    assert seen[0]["response_format"] == DRAFT_FORMAT
    assert seen[0]["provider"] == seen[1]["provider"]
    assert seen[0]["max_tokens"] == 8192 and seen[1]["max_tokens"] == 4096
    assert "response_format" not in seen[1]
    guard = BudgetGuard(db, replace(cfg, scope="013"))
    with pytest.raises(Blocked):
        guard.post(
            "openrouter",
            "write",
            CATALOG["openrouter"].url,
            {"Authorization": "Bearer fixture"},
            seen[0] | {"response_format": {"type": "json_object"}},
        )


def test_groq_structured_author_and_review(db: Connection, tmp_path: Path) -> None:
    from dzen.providers import REVIEW_FORMAT

    seen = []

    def mock(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["response_format"])
        return httpx.Response(
            200, json={"model": "mock", "choices": [{"message": {"content": "{}"}}]}
        )

    cfg = Settings(
        tmp_path,
        confirmed=frozenset({"groq", "openrouter"}),
        keys={"groq": "fixture", "openrouter": "fixture"},
        authors=("groq",),
        reviewers=("groq", "openrouter"),
    )
    router = Router(db, cfg, httpx.MockTransport(mock))
    router.ask("revise", "JSON", validate=lambda reply: None)
    router.ask("review", "JSON", exclude="openrouter")
    assert seen == [DRAFT_FORMAT, REVIEW_FORMAT]
