from pathlib import Path
from sqlite3 import Connection

import httpx
import pytest

from dzen.automation.free import cost_alarm
from dzen.automation.settings import setting
from dzen.config import Settings
from dzen.providers import CATALOG, BudgetGuard, Router, free_route
from dzen.queue import Blocked


def test_reject_foreign_project_and_nontext_before_reserving(
    db: Connection, tmp_path: Path
) -> None:
    cfg = Settings(tmp_path, keys={"openrouter": "fixture"}, confirmed=frozenset({"openrouter"}))
    guard = BudgetGuard(db, cfg)
    body = {
        "messages": [{"role": "user", "content": "пример"}],
        "max_tokens": 4096,
        "model": "openrouter/free",
        "provider": free_route(),
    }
    headers = {"Authorization": "Bearer fixture"}

    def refuse(req: httpx.Request) -> httpx.Response:
        raise AssertionError

    for head, packet in [
        ({"Authorization": "Bearer wrong"}, body),
        (headers, body | {"messages": [{"role": "user", "content": [{"type": "audio"}]}]}),
        (headers, body | {"messages": [{"role": "user", "content": "text", "tools": []}]}),
        (headers, body | {"provider": {"max_price": {"request": 1}}}),
        (headers, body | {"plugin": "paid"}),
        (headers, body | {"messages": [{"role": "user", "content": "user@example.com"}]}),
    ]:
        with pytest.raises(Blocked):
            guard.post(
                "openrouter",
                "write",
                CATALOG["openrouter"].url,
                head,
                packet,
                httpx.MockTransport(refuse),
            )
    assert not db.execute("SELECT * FROM usage").fetchone()


def test_reserved_request_cannot_be_relabelled_after_cost_signal(
    db: Connection, tmp_path: Path
) -> None:
    cfg = Settings(tmp_path, keys={"groq": "fixture"}, confirmed=frozenset({"groq"}))

    def reply(req: httpx.Request) -> httpx.Response:
        assert db.execute("SELECT outcome FROM usage").fetchone()[0] == "reserved"
        return httpx.Response(200, json={"usage": {"total_cost": "0.001"}})

    with pytest.raises(Blocked):
        Router(db, cfg, httpx.MockTransport(reply)).ask("write", "запрос")
    guard = BudgetGuard(db, cfg)
    guard.finish(1, "ok")
    assert db.execute("SELECT outcome FROM usage").fetchone()[0] == "budget_violation"
    with pytest.raises(Blocked):
        setting(db, cfg, 1, "mode", "running")
    with pytest.raises(Blocked):
        guard.reserve("groq", "write")
    assert cost_alarm({"usageMetadata": {"totalCost": "unknown"}})
    assert cost_alarm({"cost": "NaN"})
    assert not cost_alarm({"usage": {"cost": "0.00000"}})
